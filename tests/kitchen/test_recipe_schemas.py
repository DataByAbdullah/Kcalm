"""Database-independent validation for the new Kitchen preview contract."""
import pytest
from pydantic import ValidationError

from app.schemas.kitchen_recipe import KitchenRecipePreviewRequest


BASE = {"meal_type": "dinner", "max_total_time_minutes": 30}


def test_preview_defaults_are_conservative():
    request = KitchenRecipePreviewRequest(**BASE)
    assert request.require_complete_nutrition is True
    assert request.max_missing_ingredients == 0
    assert (request.limit, request.offset) == (20, 0)


@pytest.mark.parametrize("field,value", [
    ("meal_type", "pre_workout"), ("meal_type", "DINNER"), ("meal_type", None),
    ("max_total_time_minutes", -1), ("max_total_time_minutes", 241),
    ("max_total_time_minutes", "30"), ("max_total_time_minutes", 30.0),
    ("max_total_time_minutes", True), ("max_total_time_minutes", None),
    ("max_missing_ingredients", 1), ("max_missing_ingredients", 3),
    ("max_missing_ingredients", -1), ("max_missing_ingredients", True),
    ("max_missing_ingredients", "2"), ("max_missing_ingredients", 2.0),
    ("max_missing_ingredients", None), ("require_complete_nutrition", "false"),
    ("require_complete_nutrition", 0), ("require_complete_nutrition", None),
    ("limit", 0), ("limit", 101), ("limit", True), ("limit", "20"),
    ("offset", -1), ("offset", 10001), ("offset", False), ("offset", 1.0),
    ("user_id", "ignored-owner"), ("required_nutrient_codes", []),
])
def test_preview_rejects_invalid_or_extra_fields(field, value):
    with pytest.raises(ValidationError):
        KitchenRecipePreviewRequest.model_validate(BASE | {field: value})


@pytest.mark.parametrize("field", ["meal_type", "max_total_time_minutes"])
def test_preview_requires_meal_and_time(field):
    with pytest.raises(ValidationError):
        KitchenRecipePreviewRequest.model_validate({k: v for k, v in BASE.items() if k != field})


@pytest.mark.parametrize("meal", ["breakfast", "lunch", "snack", "dinner"])
@pytest.mark.parametrize("missing", [0, 2])
def test_supported_modes_and_boundary_values(meal, missing):
    request = KitchenRecipePreviewRequest(
        meal_type=meal, max_total_time_minutes=0, max_missing_ingredients=missing,
        require_complete_nutrition=False, limit=100, offset=10000,
    )
    assert request.meal_type == meal and request.max_missing_ingredients == missing
    assert KitchenRecipePreviewRequest(**(BASE | {"max_total_time_minutes": 240})).max_total_time_minutes == 240
