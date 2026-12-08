from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.core.enums import GroceryCategory


class KitchenTransferRequest(BaseModel):
    resolved_food_id: UUID | None = None

    model_config = ConfigDict(extra="forbid", frozen=True)


class KitchenTransferResponse(BaseModel):
    grocery_list_id: UUID
    source_grocery_item_id: UUID
    kitchen_item_id: UUID
    status: Literal["transferred", "already_transferred"]
    kitchen_item_created: bool
    checked: bool


class KitchenTransferRecordResponse(BaseModel):
    id: UUID
    grocery_list_id: UUID
    source_key: str
    source_grocery_item_id: UUID
    kitchen_item_id: UUID
    resolved_food_id: UUID | None
    purchased_name_snapshot: str | None
    destination_name_snapshot: str | None
    destination_category_snapshot: GroceryCategory | None
    purchased_quantity: float
    purchased_unit: str
    purchased_quantity_grams: float | None
    transferred_at: datetime


class KitchenTransferListResponse(BaseModel):
    items: list[KitchenTransferRecordResponse]
    total: int
    limit: int
    offset: int
