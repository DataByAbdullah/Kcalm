"""Offline algorithm/API checks; not a substitute for PostgreSQL integration tests."""
import asyncio
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
import pytest

from app.main import app
from app.models.food import Food
from app.models.recipe import Recipe, RecipeEquipment, RecipeIngredient, RecipeNutrient, RecipeTag, RecipeTagLink
from app.nutrition.recipe import RECIPE_NUTRIENT_DEFINITIONS
from app.schemas.kitchen_recipe import KitchenRecipePreviewRequest
from app.services import kitchen_recipe_service as service
from app.services.recipe_candidate_service import CandidateFilterContext


@pytest.fixture
def algorithm(monkeypatch):
    """Exercise real candidate predicates/serialization with transient catalog data."""
    user = SimpleNamespace(id=uuid4(), profile=object(), dietary_restrictions=[])
    foods = [Food(id=uuid4(), name=name, category="vegetable", allergen_codes=[],
                  allergen_reference="Reviewed isolated fixture") for name in ["Carrot", "Rice", "Oil", "Bean"]]
    w = SimpleNamespace(user=user, foods=foods, available={foods[0].id}, recipes=[],
                        context=CandidateFilterContext(user_id=user.id, meal_type="dinner",
                                                       require_complete_nutrition=True))
    monkeypatch.setattr(service, "load_user_with_profile_data", lambda db, uid: user)
    monkeypatch.setattr(service, "build_candidate_context", lambda **kwargs: replace(
        w.context, require_complete_nutrition=kwargs["require_complete_nutrition"],
        max_total_time_minutes=kwargs["max_total_time_minutes"], meal_type=kwargs["meal_type"],
    ))

    class ReadSession:
        def scalars(self, statement):
            if statement.column_descriptions[0]["entity"] is Recipe:
                return nullcontext(iter(w.recipes))
            return iter(w.available)

    def recipe(name, indices, *, complete=True, absent=False):
        item = Recipe(id=uuid4(), name=name, servings=2, total_time_minutes=20,
                      prep_time_minutes=0, cook_time_minutes=20, active=True)
        item.tag_links = [RecipeTagLink(tag=RecipeTag(name="dinner"))]
        item.ingredients = [RecipeIngredient(food_id=foods[i].id, food=foods[i], quantity_grams=100,
                                            position=pos) for pos, i in enumerate(indices, start=1)]
        item.nutrients = [RecipeNutrient(
            nutrient_code=d.code, nutrient_name=d.name, unit=d.unit,
            total_amount=100 + i, per_serving_amount=(100 + i) / 2,
            complete=complete or i != 0, missing_ingredient_count=0 if complete or i != 0 else 1,
        ) for i, d in enumerate(RECIPE_NUTRIENT_DEFINITIONS) if not absent or i != 0]
        w.recipes.append(item)
        return item

    def preview(**overrides):
        return service._preview(ReadSession(), user, KitchenRecipePreviewRequest.model_validate(
            {"meal_type": "dinner", "max_total_time_minutes": 30} | overrides,
        ))
    w.recipe, w.preview = recipe, preview
    return w


def test_distinct_ingredient_matching_and_post_match_pagination(algorithm):
    w = algorithm
    w.recipe("A unmatched", [0, 1, 2, 3])
    first = w.recipe("B first", [0, 0, 1, 1, 2])
    second = w.recipe("C second", [0])
    assert [i.recipe_id for i in w.preview().items] == [second.id]
    result = w.preview(max_missing_ingredients=2, limit=1)
    assert result.total == 2 and result.items[0].recipe_id == first.id
    assert (result.items[0].matched_ingredient_count, result.items[0].missing_ingredient_count) == (1, 2)
    assert [i.food_id for i in result.items[0].missing_ingredients] == [w.foods[2].id, w.foods[1].id]
    page = w.preview(max_missing_ingredients=2, limit=1, offset=1)
    assert page.total == 2 and page.items[0].recipe_id == second.id
    page = w.preview(max_missing_ingredients=2, offset=10000)
    assert page.items == [] and page.total == 2


def test_empty_inventory_and_empty_recipe_are_never_false_all_available(algorithm):
    w = algorithm
    w.available.clear()
    w.recipe("Empty recipe", [])
    known = w.recipe("Known ingredient", [0])
    assert w.preview().total == 0
    result = w.preview(max_missing_ingredients=2, require_complete_nutrition=False)
    assert result.total == 1 and result.items[0].recipe_id == known.id
    assert result.items[0].matched_ingredient_count == 0


@pytest.mark.parametrize("context_changes", [
    {"allergies": {"peanut"}}, {"disliked_foods": {"carrot"}},
    {"dietary_restrictions": {"vegan"}}, {"unsupported_allergies": {"unrecognized-allergy"}},
])
def test_real_shared_candidate_safety_predicates_are_enforced(algorithm, context_changes):
    w = algorithm
    w.recipe("Dinner", [0])
    w.foods[0].allergen_codes = ["peanut"]
    w.context = replace(w.context, **context_changes)
    assert w.preview().total == 0


@pytest.mark.parametrize("changes", [
    {"active": False}, {"total_time_minutes": 31},
])
def test_real_active_and_time_checks_are_enforced(algorithm, changes):
    w = algorithm
    recipe = w.recipe("Dinner", [0])
    for key, value in changes.items():
        setattr(recipe, key, value)
    assert w.preview().items == []


def test_equipment_aliases_and_meal_tags_use_existing_filters(algorithm):
    w = algorithm
    recipe = w.recipe("Dinner", [0])
    recipe.equipment = [RecipeEquipment(equipment="stove")]
    assert w.preview().total == 0
    w.context = replace(w.context, available_equipment={"stovetop"})
    assert w.preview().total == 1
    assert w.preview(meal_type="breakfast").total == 0


@pytest.mark.parametrize("codes,reference,eligible", [
    ([], "reviewed", True), (None, "reviewed", False), ([], None, False),
    (["unrecognized-allergen"], "reviewed", False),
])
def test_known_allergy_requires_reviewed_metadata(algorithm, codes, reference, eligible):
    w = algorithm
    w.recipe("Dinner", [0])
    w.context = replace(w.context, allergies={"peanut"})
    w.foods[0].allergen_codes, w.foods[0].allergen_reference = codes, reference
    assert w.preview().total == int(eligible)


@pytest.mark.parametrize("absent", [True, False])
def test_nutrition_policy_preserves_amounts_and_marks_missing_data(algorithm, absent):
    w = algorithm
    w.recipe("Dinner", [0], complete=False, absent=absent)
    assert w.preview().total == 0
    item = w.preview(require_complete_nutrition=False).items[0]
    assert item.nutrition_complete is False and item.missing_nutrient_codes == ["calories"]
    assert item.total_nutrition[-1].amount == 115
    assert item.per_serving_nutrition[-1].amount == 57.5


def test_original_image_url_and_candidate_fields_are_preserved(algorithm):
    w = algorithm
    recipe = w.recipe("Dinner", [0])
    recipe.image_url = "https://images.example.invalid/original.webp?variant=full"
    item = w.preview().items[0]
    assert item.image_url == recipe.image_url
    assert item.servings == 2 and item.meal_tags == ["dinner"]
    assert item.nutrition_complete is True and len(item.total_nutrition) == 16


def test_absent_nutrition_does_not_become_fake_zero_or_complete(algorithm):
    w = algorithm
    recipe = w.recipe("Dinner", [0])
    recipe.nutrients = []
    assert w.preview().items == []
    item = w.preview(require_complete_nutrition=False).items[0]
    assert item.total_nutrition == [] and item.per_serving_nutrition == []
    assert item.nutrition_complete is False and len(item.missing_nutrient_codes) == 16


def test_database_failure_rolls_back_without_leaking_details():
    from app.core.exceptions import APIErrorException
    from sqlalchemy.exc import OperationalError
    class BrokenRead:
        rolled_back = False
        def execute(self, statement):
            raise OperationalError("sensitive SQL", {}, RuntimeError("private connection detail"))
        def rollback(self):
            self.rolled_back = True
    db = BrokenRead()
    with pytest.raises(APIErrorException) as error:
        service.preview_kitchen_recipes(db, SimpleNamespace(id=uuid4()), KitchenRecipePreviewRequest(
            meal_type="dinner", max_total_time_minutes=30,
        ))
    assert db.rolled_back and error.value.status_code == 503
    assert error.value.headers["Retry-After"] == "1"
    assert "sensitive" not in error.value.message and "private" not in error.value.message
    assert error.value.__suppress_context__


def test_unsupported_profile_diet_fails_closed_before_catalog_reads(algorithm):
    from app.core.exceptions import APIErrorException
    algorithm.context = replace(algorithm.context, unsupported_dietary_restrictions={"keto"})
    with pytest.raises(APIErrorException) as error:
        algorithm.preview()
    assert error.value.status_code == 422
    assert error.value.code == "UNSUPPORTED_KITCHEN_DIETARY_RESTRICTIONS"


def test_real_unauthenticated_route_and_openapi_contract():
    async def send():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            return await client.post("/api/v1/kitchen/recipes/preview", json={
                "meal_type": "dinner", "max_total_time_minutes": 30,
            })
    response = asyncio.run(send())
    assert response.status_code == 401 and "error" in response.json()
    schema = app.openapi()["components"]["schemas"]["KitchenRecipePreviewRequest"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["require_complete_nutrition"]["default"] is True
    assert schema["properties"]["max_missing_ingredients"]["enum"] == [0, 2]
