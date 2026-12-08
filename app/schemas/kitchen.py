"""Public availability inventory contracts; no ownership or transfer fields."""
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, field_validator

from app.core.enums import GroceryCategory


class KitchenCatalogItemCreateRequest(BaseModel):
    food_id: UUID

    model_config = ConfigDict(extra="forbid")


class KitchenCustomItemCreateRequest(BaseModel):
    name: StrictStr = Field(min_length=1, max_length=255)
    category: GroceryCategory = GroceryCategory.OTHER

    model_config = ConfigDict(extra="forbid")

    @field_validator("name")
    @classmethod
    def name_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Ingredient name cannot be blank.")
        # The service uses PostgreSQL normalization, exactly as Stage 1 does.
        return value


KitchenItemCreateRequest = KitchenCatalogItemCreateRequest | KitchenCustomItemCreateRequest


class KitchenItemUpdateRequest(BaseModel):
    available: StrictBool

    model_config = ConfigDict(extra="forbid")


class KitchenItemResponse(BaseModel):
    id: UUID
    food_id: UUID | None
    name: str
    category: GroceryCategory
    available: bool
    created_at: datetime
    updated_at: datetime


class KitchenItemListResponse(BaseModel):
    items: list[KitchenItemResponse]
    total: int
    limit: int
    offset: int
