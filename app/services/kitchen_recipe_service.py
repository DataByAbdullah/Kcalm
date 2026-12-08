"""Availability matching layered on the existing candidate safety predicates.

No recipe generation, ingredient substitution, inventory deduction, or writes.
The catalog is streamed in eager-loaded batches; only the requested response page
is retained. All matches are evaluated before calculating the total/pagination.
"""
from dataclasses import asdict

from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import APIErrorException
from app.models.kitchen import KitchenItem
from app.models.recipe import Recipe, RecipeIngredient, RecipeTag, RecipeTagLink
from app.models.user import User
from app.nutrition.recipe import RECIPE_NUTRIENT_DEFINITION_BY_CODE
from app.schemas.kitchen_recipe import (
    KitchenMissingIngredientResponse,
    KitchenRecipePreviewRequest,
    KitchenRecipePreviewResponse,
    KitchenRecipeResponse,
)
from app.services.recipe_candidate_service import (
    DIETARY_RESTRICTION_TAGS,
    build_candidate_context,
    profile_not_found_error,
    recipe_to_candidate,
    rejection_reasons_for_recipe,
)
from app.services.recipe_service import normalize_key
from app.services.user_profile_service import load_user_with_profile_data


CATALOG_BATCH_SIZE = 100


def preview_kitchen_recipes(
    db: Session, user: User, payload: KitchenRecipePreviewRequest,
) -> KitchenRecipePreviewResponse:
    try:
        # Transaction-local bounds; never change connection/process defaults.
        db.execute(text("SET LOCAL lock_timeout = '2000ms'"))
        db.execute(text("SET LOCAL statement_timeout = '5000ms'"))
        return _preview(db, user, payload)
    except SQLAlchemyError:
        db.rollback()
        raise APIErrorException(
            status_code=503, code="KITCHEN_RECIPE_PREVIEW_UNAVAILABLE",
            message="Kitchen recipe recommendations are temporarily unavailable.",
            headers={"Retry-After": "1", "Cache-Control": "no-store"},
        ) from None


def _preview(
    db: Session, user: User, payload: KitchenRecipePreviewRequest,
) -> KitchenRecipePreviewResponse:
    loaded_user = load_user_with_profile_data(db, user.id)
    if loaded_user.profile is None:
        raise profile_not_found_error()
    context = build_candidate_context(
        loaded_user=loaded_user, meal_type=payload.meal_type,
        max_total_time_minutes=payload.max_total_time_minutes,
        require_complete_nutrition=payload.require_complete_nutrition,
        required_nutrient_codes=[], excluded_recipe_ids=[], required_tags=[], excluded_tags=[],
    )
    # Legacy candidates report unsupported restrictions. Kitchen must fail closed,
    # including malformed blank restrictions in old/imported profile records.
    if context.unsupported_dietary_restrictions or any(
        not normalize_key(item.name) for item in loaded_user.dietary_restrictions
    ):
        raise APIErrorException(
            status_code=422, code="UNSUPPORTED_KITCHEN_DIETARY_RESTRICTIONS",
            message="Kitchen recommendations cannot interpret all saved dietary restrictions.",
            details={"supported_dietary_restrictions": sorted(DIETARY_RESTRICTION_TAGS)},
            headers={"Cache-Control": "no-store"},
        )

    available_food_ids = set(db.scalars(select(KitchenItem.food_id).where(
        KitchenItem.user_id == user.id, KitchenItem.available.is_(True),
        KitchenItem.food_id.is_not(None),
    )))
    # SQL prefilters only repeat cheap, exact candidate checks. The shared safety
    # predicate below remains authoritative. No ingredient matching/pagination is
    # pushed before those checks. Select-in loads avoid per-recipe SQL queries.
    statement = (
        select(Recipe)
        .where(
            Recipe.active.is_(True),
            Recipe.total_time_minutes <= payload.max_total_time_minutes,
            Recipe.tag_links.any(RecipeTagLink.tag.has(RecipeTag.name == payload.meal_type)),
        )
        .options(
            selectinload(Recipe.ingredients).selectinload(RecipeIngredient.food),
            selectinload(Recipe.tag_links).selectinload(RecipeTagLink.tag),
            selectinload(Recipe.equipment), selectinload(Recipe.nutrients),
        )
        .order_by(func.lower(Recipe.name), Recipe.id)
        .execution_options(yield_per=CATALOG_BATCH_SIZE)
    )
    total = 0
    items: list[KitchenRecipeResponse] = []
    with db.scalars(statement) as recipes:
        for recipe in recipes:
            if rejection_reasons_for_recipe(recipe, context):
                continue
            # A zero-ingredient catalog record is never evidence of availability,
            # even when incomplete nutrition is explicitly allowed.
            foods = {ingredient.food_id: ingredient.food for ingredient in recipe.ingredients}
            if not foods:
                continue
            missing_ids = foods.keys() - available_food_ids
            if len(missing_ids) > payload.max_missing_ingredients:
                continue
            total += 1
            if not payload.offset < total <= payload.offset + payload.limit:
                continue
            candidate = asdict(recipe_to_candidate(recipe, context))
            # Preserve stored amounts/units/completeness, without inventing zeros
            # for absent nutrient rows. Unlike the legacy summary flag, absence
            # must not be described as complete when completeness is opted out.
            absent_codes = RECIPE_NUTRIENT_DEFINITION_BY_CODE.keys() - {
                nutrient["code"] for nutrient in candidate["total_nutrition"]
            }
            candidate["missing_nutrient_codes"] = sorted(
                absent_codes | set(candidate["missing_nutrient_codes"])
            )
            candidate["nutrition_complete"] = not candidate["missing_nutrient_codes"]
            missing = sorted(
                (foods[food_id] for food_id in missing_ids),
                key=lambda food: (food.name.lower(), str(food.id)),
            )
            items.append(KitchenRecipeResponse(
                **candidate, matched_ingredient_count=len(foods) - len(missing_ids),
                missing_ingredient_count=len(missing_ids),
                missing_ingredients=[KitchenMissingIngredientResponse(food_id=f.id, name=f.name) for f in missing],
            ))
    return KitchenRecipePreviewResponse(
        items=items, total=total, limit=payload.limit, offset=payload.offset,
        allergy_filtering_supported=not bool(context.unsupported_allergies),
        unsupported_allergies=sorted(context.unsupported_allergies),
    )
