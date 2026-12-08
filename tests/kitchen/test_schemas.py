from uuid import uuid4

from pydantic import TypeAdapter, ValidationError
import pytest

from app.schemas.kitchen import (
    KitchenCatalogItemCreateRequest, KitchenCustomItemCreateRequest,
    KitchenItemCreateRequest, KitchenItemUpdateRequest,
)


CREATE = TypeAdapter(KitchenItemCreateRequest)


def test_create_accepts_exactly_catalog_or_custom_identity():
    food_id = uuid4()
    assert CREATE.validate_python({"food_id": str(food_id)}) == KitchenCatalogItemCreateRequest(food_id=food_id)
    custom = CREATE.validate_python({"name": "Custom food"})
    assert isinstance(custom, KitchenCustomItemCreateRequest) and custom.category.value == "other"


@pytest.mark.parametrize("body", [
    {}, {"food_id": None}, {"food_id": "invalid"}, {"name": None}, {"name": 12},
    {"name": ""}, {"name": " \t\n"}, {"name": "x" * 256},
    {"name": "Food", "category": "unsupported"}, {"name": "Food", "category": None},
    {"name": "Food", "available": False}, {"name": "Food", "user_id": str(uuid4())},
    {"food_id": str(uuid4()), "name": "Spoofed name"},
    {"food_id": str(uuid4()), "category": "other"},
    {"food_id": str(uuid4()), "name": None},
])
def test_create_rejects_invalid_or_ambiguous_requests(body):
    with pytest.raises(ValidationError):
        CREATE.validate_python(body)


@pytest.mark.parametrize("body", [{}, {"available": None}, {"available": "false"}, {"available": 0},
                                  {"available": True, "name": "Cannot edit"}, {"user_id": str(uuid4())}])
def test_patch_requires_only_a_real_boolean(body):
    with pytest.raises(ValidationError):
        KitchenItemUpdateRequest.model_validate(body)


@pytest.mark.parametrize("available", [True, False])
def test_patch_accepts_both_boolean_values(available):
    assert KitchenItemUpdateRequest(available=available).available is available
