from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.enums import GroceryCategory
from app.core.security import get_current_user
from app.models.kitchen import KitchenItem
from app.models.user import User
from app.schemas.kitchen import (
    KitchenItemCreateRequest, KitchenItemListResponse,
    KitchenItemResponse, KitchenItemUpdateRequest,
)
from app.schemas.kitchen_recipe import KitchenRecipePreviewRequest, KitchenRecipePreviewResponse
from app.services.kitchen_recipe_service import preview_kitchen_recipes
from app.services.kitchen_service import (
    add_kitchen_item, clear_kitchen_items, delete_kitchen_item,
    list_kitchen_items, update_kitchen_item,
)


router = APIRouter()


@router.post("/recipes/preview", response_model=KitchenRecipePreviewResponse)
def preview_recipes_from_kitchen(
    payload: KitchenRecipePreviewRequest, response: Response,
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db),
) -> KitchenRecipePreviewResponse:
    response.headers["Cache-Control"] = "no-store"
    return preview_kitchen_recipes(db, current_user, payload)


def kitchen_item_to_response(item: KitchenItem) -> KitchenItemResponse:
    return KitchenItemResponse(
        id=item.id, food_id=item.food_id, name=item.name_snapshot,
        category=GroceryCategory(item.category), available=item.available,
        created_at=item.created_at, updated_at=item.updated_at,
    )


@router.get("/items", response_model=KitchenItemListResponse)
def read_kitchen_items(
    response: Response,
    search: str | None = Query(default=None, min_length=1, max_length=128),
    category: GroceryCategory | None = Query(default=None),
    available: bool | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10000),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> KitchenItemListResponse:
    items, total = list_kitchen_items(db, current_user, search=search, category=category,
                                      available=available, limit=limit, offset=offset)
    response.headers["Cache-Control"] = "no-store"
    return KitchenItemListResponse(items=[kitchen_item_to_response(item) for item in items],
                                   total=total, limit=limit, offset=offset)


@router.post("/items", response_model=KitchenItemResponse, status_code=201,
             responses={200: {"model": KitchenItemResponse, "description": "Ingredient already exists; unchanged."}})
def create_kitchen_item(
    payload: KitchenItemCreateRequest, response: Response,
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db),
) -> KitchenItemResponse:
    item, created = add_kitchen_item(db, current_user, payload)
    response.status_code = 201 if created else 200
    response.headers["Cache-Control"] = "no-store"
    return kitchen_item_to_response(item)


@router.patch("/items/{item_id}", response_model=KitchenItemResponse)
def patch_kitchen_item(
    item_id: UUID, payload: KitchenItemUpdateRequest, response: Response,
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db),
) -> KitchenItemResponse:
    item = update_kitchen_item(db, current_user, item_id, available=payload.available)
    response.headers["Cache-Control"] = "no-store"
    return kitchen_item_to_response(item)


@router.delete("/items/{item_id}", status_code=204)
def remove_kitchen_item(
    item_id: UUID, current_user: User = Depends(get_current_user), db: Session = Depends(get_db),
) -> Response:
    delete_kitchen_item(db, current_user, item_id)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.delete("/items", status_code=204)
def clear_kitchen(
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db),
) -> Response:
    clear_kitchen_items(db, current_user)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
