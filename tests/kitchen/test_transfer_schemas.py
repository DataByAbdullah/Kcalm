from uuid import uuid4

from pydantic import ValidationError
import pytest

from app.schemas.kitchen_transfer import KitchenTransferRequest


def test_optional_mapping_distinguishes_omission_from_explicit_null():
    assert KitchenTransferRequest().model_fields_set == set()
    assert KitchenTransferRequest(resolved_food_id=None).model_fields_set == {"resolved_food_id"}
    food_id = uuid4()
    assert KitchenTransferRequest.model_validate({"resolved_food_id": str(food_id)}).resolved_food_id == food_id


@pytest.mark.parametrize("payload", [{"resolved_food_id": "bad"}, {"resolved_food_id": 123},
    {"user_id": str(uuid4())}, {"source_key": "manual:fake"}, {"checked": True}, {"kitchen_item_id": str(uuid4())}])
def test_ownership_and_source_identity_are_not_client_inputs(payload):
    with pytest.raises(ValidationError):
        KitchenTransferRequest.model_validate(payload)
