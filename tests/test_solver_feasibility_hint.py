from uuid import UUID

import pytest
from ortools.sat.python import cp_model

from app.meal_planning import solver
from app.models.meal_plan import MealPlanItem
from app.models.user import User
from app.services.recipe_candidate_service import get_recipe_candidates
from tests.test_meal_solver import candidate, nutrient_amounts
from tests.test_meal_plan_persistence import (
    create_profile, meal_plan_db, register_and_login, unique_email,
)
from tests.test_scheduled_meal_plans import seeded_schedule_catalog
from tests.test_weight_logs import request


def limit_search_work(monkeypatch):
    """Bound CP-SAT work deterministically without wall-clock assertions."""
    real_solve = cp_model.CpSolver.Solve
    stages = []

    def limited_solve(self, model, *args, **kwargs):
        self.parameters.max_deterministic_time = 0.00001
        status = real_solve(self, model, *args, **kwargs)
        stages.append((model.HasObjective(), status, self.NumBranches()))
        return status

    monkeypatch.setattr(cp_model.CpSolver, "Solve", limited_solve)
    return stages


@pytest.mark.parametrize("count", [2, 3, 4, 5])
def test_verified_hint_survives_search_budget_exhaustion(monkeypatch, count):
    stages = limit_search_work(monkeypatch)
    slots = solver.default_meal_slots(count)
    recipes = [candidate(f"{slot.meal_type}-{index}", [slot.meal_type], nutrient_amounts(
        calories=400 + index, protein=30, carbohydrates=50, fat=10,
    )) for slot in slots for index in range(10)]
    result = solver.solve_daily_plan(solver.DailyPlanSolverInput(
        recipes, solver.SolverNutritionTargets(2400, 180, 300, 60, []), slots,
    ))

    assert result.status is solver.SolverStatus.FEASIBLE
    assert result.infeasibility_reasons == []
    assert stages[0][1] == cp_model.OPTIMAL and stages[0][2] == 0
    assert stages[-1][0] and stages[-1][1] == cp_model.UNKNOWN
    assert [meal.meal_type for meal in result.meals] == [slot.meal_type for slot in slots]
    assert len({meal.recipe_id for meal in result.meals}) == count
    assert 0.95 * 2400 <= result.daily_totals['calories'] <= 1.05 * 2400
    for code, amount in result.daily_totals.items():
        assert amount == pytest.approx(sum(meal.nutrition[code] for meal in result.meals))


def test_greedy_hint_failure_does_not_remove_valid_assignments(monkeypatch):
    real_solve = cp_model.CpSolver.Solve
    unhinted_stages = []

    def check_unhinted_solve(self, model, *args, **kwargs):
        if not model.HasObjective():
            assert not len(model.Proto().solution_hint.vars)
            assert self.parameters.cp_model_presolve
            unhinted_stages.append(True)
        return real_solve(self, model, *args, **kwargs)

    monkeypatch.setattr(cp_model.CpSolver, 'Solve', check_unhinted_solve)
    shared = candidate('Shared', ['breakfast', 'lunch'], nutrient_amounts(calories=400))
    breakfast = candidate('Breakfast only', ['breakfast'], nutrient_amounts(calories=401))
    result = solver.solve_daily_plan(solver.DailyPlanSolverInput(
        [shared, breakfast], solver.SolverNutritionTargets(800, 60, 100, 20, []),
        [solver.MealSlot('breakfast'), solver.MealSlot('lunch')],
    ))
    assert result.status in {solver.SolverStatus.OPTIMAL, solver.SolverStatus.FEASIBLE}
    assert [meal.recipe_id for meal in result.meals] == [breakfast.recipe_id, shared.recipe_id]
    assert 720 <= result.daily_totals['calories'] <= 880
    assert unhinted_stages


def test_invalid_hint_cannot_bypass_calorie_constraint():
    recipe = candidate('Insufficient calories', ['dinner'], nutrient_amounts(calories=10))
    result = solver.solve_daily_plan(solver.DailyPlanSolverInput(
        [recipe], solver.SolverNutritionTargets(2400, 180, 300, 60, []), [solver.MealSlot('dinner')],
    ))
    assert result.status is solver.SolverStatus.INFEASIBLE
    assert result.meals == []
    assert result.infeasibility_reasons == ['calorie_target_outside_allowed_tolerance']


def test_inaccurate_greedy_hint_is_repaired_by_the_full_constraint_model(monkeypatch):
    real_solve = cp_model.CpSolver.Solve

    def feasibility_only(self, model, *args, **kwargs):
        return cp_model.UNKNOWN if model.HasObjective() else real_solve(self, model, *args, **kwargs)

    monkeypatch.setattr(cp_model.CpSolver, 'Solve', feasibility_only)
    # The equal-share hint picks 637.5 + 80 kcal, below the 900 kcal hard
    # minimum. A different portion combination is feasible and must be found.
    recipes = [
        candidate('Large breakfast', ['breakfast'], nutrient_amounts(calories=850)),
        candidate('Small dinner', ['dinner'], nutrient_amounts(calories=10)),
    ]
    result = solver.solve_daily_plan(solver.DailyPlanSolverInput(
        recipes, solver.SolverNutritionTargets(1000, 60, 100, 20, []),
        [solver.MealSlot('breakfast'), solver.MealSlot('dinner')],
    ))
    assert result.status is solver.SolverStatus.FEASIBLE
    assert len(result.meals) == 2
    assert 900 <= result.daily_totals['calories'] <= 1100


def test_seeded_daily_generation_persists_verified_fallback_under_cpu_limit(
    meal_plan_db, seeded_schedule_catalog, monkeypatch,
):
    db, track_email, _ = meal_plan_db
    token = register_and_login(track_email(unique_email('solver-hint')))
    create_profile(token, meals_per_day=3, equipment=['air_fryer', 'blender', 'oven', 'stovetop'])
    user = db.get(User, UUID(request('GET', '/auth/me', token).json()['id']))
    candidates = get_recipe_candidates(db, user, require_complete_nutrition=False).candidates
    assert len(candidates) == 41
    for meal_type in ('breakfast', 'lunch', 'dinner'):
        assert sum(meal_type in recipe.meal_tags for recipe in candidates) == 10
    stages = limit_search_work(monkeypatch)
    payload = {'plan_date': '2026-11-23', 'require_complete_nutrition': False}

    preview = request('POST', '/meal-plans/solve/preview', token, payload)
    assert preview.status_code == 200, preview.text
    created = request('POST', '/meal-plans', token, payload)
    assert created.status_code == 201, created.text
    assert preview.json()['status'] == 'feasible'
    plan = created.json()
    assert plan['solver_status'] == 'feasible'
    assert len(plan['meals']) == 3
    assert [meal['meal_type'] for meal in plan['meals']] == ['breakfast', 'lunch', 'dinner']
    assert 0.95 * plan['targets']['calories'] <= plan['daily_totals']['calories'] <= 1.05 * plan['targets']['calories']
    assert any(objective and status == cp_model.UNKNOWN for objective, status, _ in stages)
    for meal in plan['meals']:
        stored = db.get(MealPlanItem, UUID(meal['id']))
        assert stored.servings == meal['servings']
        assert {row.nutrient_code: float(row.amount) for row in stored.nutrients} == meal['nutrition']
    assert request('GET', f"/meal-plans/{plan['meal_plan_id']}", token).json() == plan
