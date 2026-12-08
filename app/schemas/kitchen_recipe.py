"""Read-only catalog recommendations based on ingredient availability."""
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator

from app.schemas.recipe import RecipeCandidateResponse


class KitchenRecipePreviewRequest(BaseModel):
    meal_type: Literal["breakfast", "lunch", "snack", "dinner"]
    max_total_time_minutes: StrictInt = Field(ge=0, le=240)
    max_missing_ingredients: StrictInt = Field(default=0, json_schema_extra={"enum": [0, 2]})
    require_complete_nutrition: StrictBool = True
    limit: StrictInt = Field(default=20, ge=1, le=100)
    offset: StrictInt = Field(default=0, ge=0, le=10000)

    model_config = ConfigDict(extra="forbid")

    @field_validator("max_missing_ingredients")
    @classmethod
    def supported_missing_count(cls, value: int) -> int:
        if value not in {0, 2}:
            raise ValueError("Use zero or at most two missing ingredients.")
        return value


class KitchenMissingIngredientResponse(BaseModel):
    food_id: UUID
    name: str


class KitchenRecipeResponse(RecipeCandidateResponse):
    matched_ingredient_count: int
    missing_ingredient_count: int
    missing_ingredients: list[KitchenMissingIngredientResponse]


class KitchenRecipePreviewResponse(BaseModel):
    items: list[KitchenRecipeResponse]
    total: int
    limit: int
    offset: int
    matching_basis: Literal["ingredient_availability"] = "ingredient_availability"
    quantity_limitation: str = (
        "Matching uses ingredient availability only; sufficient ingredient quantities are not assessed."
    )
    allergy_filtering_supported: bool
    unsupported_allergies: list[str]
    allergy_filtering_scope: str = "reviewed_ingredient_metadata_only"
    allergy_limitation: str = "Cross-contact and medical safety are not assessed."
