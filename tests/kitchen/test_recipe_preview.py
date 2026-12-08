"""Authenticated read-only preview against explicitly verified disposable PostgreSQL."""
import asyncio
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import delete, event, select, update
from sqlalchemy.exc import OperationalError

from app.core.database import SessionLocal, engine
from app.core.security import create_access_token
from app.main import app
from app.models.food import Food
from app.models.kitchen import KitchenItem
from app.models.recipe import Recipe, RecipeEquipment, RecipeIngredient, RecipeNutrient, RecipeTag, RecipeTagLink
from app.models.user import User
from app.models.user_profile import (
    UserAllergy, UserDietaryRestriction, UserDislikedFood, UserEquipment,
    UserPreferredFood, UserProfile,
)
from app.nutrition.recipe import RECIPE_NUTRIENT_DEFINITIONS
from tests.kitchen.test_database import require_explicit_disposable_postgresql


URL = "/api/v1/kitchen/recipes/preview"
BASE = {"meal_type": "dinner", "max_total_time_minutes": 30}


def request(body=None, *, token=None, url=URL):
    async def send():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            return await client.post(url, json=BASE if body is None else body,
                                     headers={"Authorization": f"Bearer {token}"} if token else {})
    return asyncio.run(send())


@pytest.fixture
def kitchen_recipes():
    w = SimpleNamespace(user=uuid4(), other_user=uuid4(), recipes=[], foods=[], tags=[])
    with SessionLocal.begin() as db:
        for user_id in [w.user, w.other_user]:
            db.add(User(id=user_id, email=f"kitchen-preview-{user_id}@example.invalid",
                        password_hash="isolated-test-placeholder"))
        db.flush()
        for user_id in [w.user, w.other_user]:
            db.add(UserProfile(user_id=user_id, age=29, sex="male", height_cm=178, weight_kg=82,
                               activity_level="moderate", goal="fat_loss", target_rate=0.5,
                               max_cooking_minutes=60, meals_per_day=3))
            db.add(UserEquipment(user_id=user_id, equipment="stovetop"))
        for name in ["Carrot", "Rice", "Oil", "Bean", "Egg"]:
            food = Food(name=name, category="vegetable", allergen_codes=[],
                        allergen_reference="Reviewed isolated test fixture")
            db.add(food)
            db.flush()
            w.foods.append(food.id)
    w.token = create_access_token(w.user)
    w.other_token = create_access_token(w.other_user)

    def recipe(name="Dinner", ingredients=(0,), *, tags=("dinner",), minutes=20,
               equipment=(), nutrition="complete", active=True, image_url=None):
        with SessionLocal.begin() as db:
            item = Recipe(name=name, servings=2, cook_time_minutes=minutes,
                          total_time_minutes=minutes, active=active, image_url=image_url)
            db.add(item)
            db.flush()
            w.recipes.append(item.id)
            for position, index in enumerate(ingredients, start=1):
                db.add(RecipeIngredient(recipe_id=item.id, food_id=w.foods[index],
                                        quantity_grams=100, position=position))
            for tag_name in tags:
                tag = db.scalar(select(RecipeTag).where(RecipeTag.name == tag_name))
                if tag is None:
                    tag = RecipeTag(name=tag_name)
                    db.add(tag)
                    db.flush()
                    w.tags.append(tag.id)
                db.add(RecipeTagLink(recipe_id=item.id, tag_id=tag.id))
            for value in equipment:
                db.add(RecipeEquipment(recipe_id=item.id, equipment=value))
            if nutrition != "none":
                for i, definition in enumerate(RECIPE_NUTRIENT_DEFINITIONS):
                    if nutrition == "absent" and i == 0:
                        continue
                    complete = nutrition != "incomplete" or i != 0
                    db.add(RecipeNutrient(
                        recipe_id=item.id, nutrient_code=definition.code, nutrient_name=definition.name,
                        unit=definition.unit, total_amount=100 + i, per_serving_amount=(100 + i) / 2,
                        complete=complete, missing_ingredient_count=0 if complete else 1,
                    ))
            return str(item.id)

    def inventory(*indices, other=False):
        user_id = w.other_user if other else w.user
        with SessionLocal.begin() as db:
            db.execute(delete(KitchenItem).where(KitchenItem.user_id == user_id))
            for index in indices:
                db.add(KitchenItem(user_id=user_id, food_id=w.foods[index], name_snapshot=f"Ingredient {index}"))

    def profile_list(model, values, *, other=False):
        user_id = w.other_user if other else w.user
        field = "equipment" if model is UserEquipment else "name"
        with SessionLocal.begin() as db:
            db.execute(delete(model).where(model.user_id == user_id))
            db.add_all(model(user_id=user_id, **{field: name}) for name in values)

    w.recipe, w.inventory, w.profile_list = recipe, inventory, profile_list
    inventory(0)
    try:
        yield w
    finally:
        with SessionLocal.begin() as db:
            db.execute(delete(User).where(User.id.in_([w.user, w.other_user])))
            db.execute(delete(Recipe).where(Recipe.id.in_(w.recipes)))
            db.execute(delete(Food).where(Food.id.in_(w.foods)))
            if w.tags:
                db.execute(delete(RecipeTag).where(RecipeTag.id.in_(w.tags)))


def preview(w, **overrides):
    response = request(BASE | overrides, token=w.token)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def ids(result):
    return [item["recipe_id"] for item in result["items"]]


def test_only_available_and_two_extra_modes(kitchen_recipes):
    w = kitchen_recipes
    own = w.recipe("A have", (0,))
    one = w.recipe("B one extra", (0, 1))
    two = w.recipe("C two extras", (0, 1, 2))
    w.recipe("D three extras", (0, 1, 2, 3))
    assert ids(preview(w)) == [own]
    result = preview(w, max_missing_ingredients=2)
    assert ids(result) == [own, one, two] and result["total"] == 3
    item = result["items"][2]
    assert item["matched_ingredient_count"] == 1 and item["missing_ingredient_count"] == 2
    assert item["missing_ingredients"] == [
        {"food_id": str(w.foods[2]), "name": "Oil"}, {"food_id": str(w.foods[1]), "name": "Rice"},
    ]
    assert result["matching_basis"] == "ingredient_availability"
    assert "quantities" in result["quantity_limitation"]
    assert "medical safety" in result["allergy_limitation"]


def test_duplicate_food_ids_and_staples_are_counted_once_without_exemptions(kitchen_recipes):
    w = kitchen_recipes
    recipe_id = w.recipe(ingredients=(0, 0, 1, 1, 2, 2))
    assert preview(w)["total"] == 0
    item = preview(w, max_missing_ingredients=2)["items"][0]
    assert item["recipe_id"] == recipe_id
    assert (item["matched_ingredient_count"], item["missing_ingredient_count"]) == (1, 2)
    w.inventory(0, 1, 2)
    item = preview(w)["items"][0]
    assert item["matched_ingredient_count"] == 3 and item["missing_ingredients"] == []


def test_unavailable_and_custom_names_do_not_match(kitchen_recipes):
    w = kitchen_recipes
    w.recipe(ingredients=(0,))
    with SessionLocal.begin() as db:
        db.execute(update(KitchenItem).where(KitchenItem.user_id == w.user).values(available=False))
        db.add(KitchenItem(user_id=w.user, name_snapshot="Carrot", custom_name_key="carrot"))
    assert preview(w)["total"] == 0
    item = preview(w, max_missing_ingredients=2)["items"][0]
    assert item["matched_ingredient_count"] == 0 and item["missing_ingredient_count"] == 1


def test_empty_inventory_and_zero_ingredient_catalog_records(kitchen_recipes):
    w = kitchen_recipes
    w.inventory()
    one = w.recipe("A one", (0,))
    two = w.recipe("B two", (0, 1))
    w.recipe("C three", (0, 1, 2))
    w.recipe("D zero", ())
    w.recipe("E no metadata", (), nutrition="none")
    assert preview(w)["items"] == []
    result = preview(w, max_missing_ingredients=2, require_complete_nutrition=False)
    assert ids(result) == [one, two]
    assert all(i["matched_ingredient_count"] == 0 for i in result["items"])


def test_inventory_and_profile_ownership(kitchen_recipes):
    w = kitchen_recipes
    carrot = w.recipe("A carrot", (0,))
    rice = w.recipe("B rice", (1,))
    w.inventory(1, other=True)
    assert ids(preview(w)) == [carrot]
    other = request(token=w.other_token).json()
    assert ids(other) == [rice]
    # Other user's unsupported profile cannot affect the current user's results.
    w.profile_list(UserDietaryRestriction, ["unsupported-diet"], other=True)
    assert ids(preview(w)) == [carrot]
    assert request(token=w.other_token).status_code == 422
    assert "user_id" not in str(preview(w))


@pytest.mark.parametrize("meal", ["breakfast", "lunch", "snack", "dinner"])
def test_meal_active_and_time_filters(kitchen_recipes, meal):
    w = kitchen_recipes
    included = w.recipe("A exact", tags=(meal,), minutes=30)
    w.recipe("B slow", tags=(meal,), minutes=31)
    w.recipe("C wrong slot", tags=("lunch" if meal != "lunch" else "dinner",))
    w.recipe("D inactive", tags=(meal,), active=False)
    assert ids(preview(w, meal_type=meal)) == [included]
    instant = w.recipe("E zero minutes", tags=(meal,), minutes=0)
    assert ids(preview(w, meal_type=meal, max_total_time_minutes=0)) == [instant]


def test_equipment_and_disliked_foods_preserved(kitchen_recipes):
    w = kitchen_recipes
    allowed = w.recipe("A stove", equipment=("stove",))
    w.recipe("B oven", equipment=("oven",))
    assert ids(preview(w)) == [allowed]
    w.profile_list(UserDislikedFood, [" CARROT "])
    assert preview(w)["total"] == 0


@pytest.mark.parametrize("restriction,tags", [
    ("vegan", ("vegan",)), ("vegetarian", ("vegetarian",)),
    ("dairy-free", ("dairy_free",)), ("glutenfree", ("gluten_free",)),
    ("pescatarian", ("pescatarian",)), ("halal", ("halal",)),
])
def test_supported_dietary_restrictions(kitchen_recipes, restriction, tags):
    w = kitchen_recipes
    allowed = w.recipe("A tagged", tags=("dinner", *tags))
    w.recipe("B untagged")
    w.profile_list(UserDietaryRestriction, [restriction])
    assert ids(preview(w)) == [allowed]


@pytest.mark.parametrize("restriction", ["keto", "unrecognized", " ", "-"])
def test_unsupported_diet_fails_closed_only_for_kitchen(kitchen_recipes, restriction):
    w = kitchen_recipes
    recipe_id = w.recipe()
    w.profile_list(UserDietaryRestriction, [restriction])
    response = request(token=w.token)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "UNSUPPORTED_KITCHEN_DIETARY_RESTRICTIONS"
    legacy = request({"meal_type": "dinner", "require_complete_nutrition": True}, token=w.token,
                     url="/api/v1/recipes/candidates/preview")
    assert legacy.status_code == 200
    assert recipe_id in [c["recipe_id"] for c in legacy.json()["candidates"]]


@pytest.mark.parametrize("codes,reference,expected", [
    (["peanut"], "reviewed", False), ([], "reviewed", True),
    (None, "reviewed", False), ([], None, False), ([], " ", False),
    (["unreviewed-code"], "reviewed", False), ({"peanut": False}, "reviewed", False),
])
def test_allergy_conflicts_and_metadata_fail_closed(kitchen_recipes, codes, reference, expected):
    w = kitchen_recipes
    recipe_id = w.recipe()
    w.profile_list(UserAllergy, ["peanuts"])
    with SessionLocal.begin() as db:
        db.execute(update(Food).where(Food.id == w.foods[0]).values(allergen_codes=codes, allergen_reference=reference))
    assert ids(preview(w)) == ([recipe_id] if expected else [])


def test_unsupported_allergy_returns_no_recommendations(kitchen_recipes):
    w = kitchen_recipes
    w.recipe()
    w.profile_list(UserAllergy, ["unrecognized-allergy"])
    result = preview(w)
    assert result["items"] == [] and result["total"] == 0
    assert result["allergy_filtering_supported"] is False
    assert result["unsupported_allergies"] == ["unrecognized-allergy"]


def test_missing_ingredients_still_undergo_allergy_filtering(kitchen_recipes):
    w = kitchen_recipes
    w.recipe(ingredients=(0, 4))
    w.profile_list(UserAllergy, ["egg"])
    with SessionLocal.begin() as db:
        db.execute(update(Food).where(Food.id == w.foods[4]).values(allergen_codes=["egg"]))
    assert preview(w, max_missing_ingredients=2)["total"] == 0


@pytest.mark.parametrize("nutrition", ["incomplete", "absent", "none"])
def test_complete_nutrition_default_and_explicit_opt_out(kitchen_recipes, nutrition):
    w = kitchen_recipes
    recipe_id = w.recipe(nutrition=nutrition)
    assert preview(w)["total"] == 0
    item = preview(w, require_complete_nutrition=False)["items"][0]
    assert item["recipe_id"] == recipe_id and item["nutrition_complete"] is False
    assert "calories" in item["missing_nutrient_codes"]
    if nutrition == "none":
        assert item["total_nutrition"] == [] and item["per_serving_nutrition"] == []
    if nutrition == "absent":
        assert "calories" not in {n["code"] for n in item["total_nutrition"]}
    if nutrition == "incomplete":
        nutrient = next(n for n in item["total_nutrition"] if n["code"] == "calories")
        assert nutrient["complete"] is False and nutrient["missing_ingredient_count"] == 1


def test_candidate_fields_nutrition_preferences_and_image_preserved(kitchen_recipes):
    w = kitchen_recipes
    image = "https://images.example.invalid/catalog/dinner.webp?size=original"
    recipe_id = w.recipe(image_url=image)
    w.profile_list(UserPreferredFood, ["carrot"])
    item = preview(w)["items"][0]
    legacy = request({"meal_type": "dinner", "require_complete_nutrition": True}, token=w.token,
                     url="/api/v1/recipes/candidates/preview").json()
    legacy_item = next(c for c in legacy["candidates"] if c["recipe_id"] == recipe_id)
    assert {key: item[key] for key in legacy_item} == legacy_item
    assert item["image_url"] == image and item["nutrition_complete"] is True
    assert item["total_nutrition"][0]["amount"] != item["per_serving_nutrition"][0]["amount"]
    assert item["matched_preference_food_names"] == ["Carrot"]


def test_new_complete_default_does_not_change_legacy_relaxed_default(kitchen_recipes):
    w = kitchen_recipes
    recipe_id = w.recipe(nutrition="incomplete")
    assert preview(w)["total"] == 0
    legacy = request({"meal_type": "dinner"}, token=w.token, url="/api/v1/recipes/candidates/preview")
    assert legacy.status_code == 200
    assert recipe_id in [c["recipe_id"] for c in legacy.json()["candidates"]]


def test_matching_precedes_pagination_with_stable_name_and_id_order(kitchen_recipes):
    w = kitchen_recipes
    w.recipe("000 unmatched", (0, 1, 2, 3))
    b = w.recipe("banana")
    a2 = w.recipe("Apple")
    a1 = w.recipe("apple")
    expected = sorted([a1, a2]) + [b]
    assert ids(preview(w, limit=1)) == expected[:1]
    page = preview(w, limit=1, offset=1)
    assert ids(page) == expected[1:2] and page["total"] == 3
    assert preview(w, limit=1, offset=10000)["total"] == 3
    assert preview(w, limit=1, offset=10000)["items"] == []
    assert ids(preview(w)) == ids(preview(w)) == expected


def test_authentication_and_missing_profile(kitchen_recipes):
    w = kitchen_recipes
    assert request().status_code == 401
    assert request(token="invalid-authentication").status_code == 401
    with SessionLocal.begin() as db:
        db.execute(delete(UserProfile).where(UserProfile.user_id == w.user))
    response = request(token=w.token)
    assert response.status_code == 404 and response.json()["error"]["code"] == "PROFILE_NOT_FOUND"


@pytest.mark.parametrize("change", [
    {"meal_type": "invalid"}, {"max_missing_ingredients": 1}, {"max_missing_ingredients": True},
    {"max_total_time_minutes": -1}, {"max_total_time_minutes": 241},
    {"require_complete_nutrition": "false"}, {"user_id": "untrusted-owner"},
    {"limit": 101}, {"offset": 10001},
])
def test_invalid_http_request_uses_existing_error_format(kitchen_recipes, change):
    response = request(BASE | change, token=kitchen_recipes.token)
    assert response.status_code == 422 and response.json()["error"]["code"] == "VALIDATION_ERROR"


@contextmanager
def capture_statements():
    statements = []
    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)
    event.listen(engine, "before_cursor_execute", capture)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", capture)


def test_no_writes_or_n_plus_one_queries_and_batch_boundaries(kitchen_recipes):
    w = kitchen_recipes
    w.recipe("000 first")
    with capture_statements() as small:
        assert preview(w)["total"] == 1
    for i in range(102):
        w.recipe(f"Recipe {i:03d}")
    with capture_statements() as large:
        result = preview(w, limit=1, offset=100)
    assert result["total"] == 103 and len(result["items"]) == 1
    # One additional batch of select-in relations, not one query per recipe.
    assert len(large) <= len(small) + 6
    assert len(large) < 30
    assert not any(s.lstrip().split()[0].upper() in {"INSERT", "UPDATE", "DELETE"} for s in large)


def test_preview_db_failure_is_sanitized(kitchen_recipes, monkeypatch):
    from app.services import kitchen_recipe_service
    def unavailable(*args, **kwargs):
        raise OperationalError("private SQL text", {}, RuntimeError("private database detail"))
    monkeypatch.setattr(kitchen_recipe_service, "load_user_with_profile_data", unavailable)
    response = request(token=kitchen_recipes.token)
    assert response.status_code == 503 and response.headers["retry-after"] == "1"
    assert response.json()["error"]["code"] == "KITCHEN_RECIPE_PREVIEW_UNAVAILABLE"
    assert "private SQL" not in response.text and "private database" not in response.text
