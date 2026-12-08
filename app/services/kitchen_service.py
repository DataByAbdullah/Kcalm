"""User-owned availability inventory. Purchases and meal planning are untouched."""
from contextlib import contextmanager
from uuid import UUID

from sqlalchemy import delete, func, select, text, true
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, aliased

from app.core.enums import GroceryCategory
from app.core.exceptions import APIErrorException
from app.models.food import Food
from app.models.kitchen import KitchenItem
from app.models.user import User
from app.schemas.kitchen import (
    KitchenCatalogItemCreateRequest,
    KitchenItemCreateRequest,
)
from app.services.food_service import food_not_found_error
from app.services.inventory_transaction import inventory_write
from app.services.grocery_service import category_for_food_category


@contextmanager
def kitchen_write(db: Session, user_id: UUID):
    with inventory_write(db, user_id, resource="kitchen"):
        yield


def list_kitchen_items(
    db: Session, user: User, *, search: str | None = None,
    category: GroceryCategory | None = None, available: bool | None = None,
    limit: int = 20, offset: int = 0,
) -> tuple[list[KitchenItem], int]:
    query = select(KitchenItem).where(KitchenItem.user_id == user.id)
    if search is not None and search.strip():
        # Search is literal: '%' and '_' are ingredients' characters, not user
        # supplied SQL wildcards. Values remain bound SQL parameters.
        query = query.where(KitchenItem.name_snapshot.icontains(search.strip(), autoescape=True))
    if category is not None:
        query = query.where(KitchenItem.category == category.value)
    if available is not None:
        query = query.where(KitchenItem.available == available)

    # One statement gives the count and page the same MVCC snapshot, including
    # a correct nonzero total when the requested page is beyond the last item.
    matching = query.cte("matching_kitchen_items")
    matching_item = aliased(KitchenItem, matching)
    count = select(func.count().label("total")).select_from(matching).subquery()
    page = select(matching_item).order_by(func.lower(matching_item.name_snapshot), matching_item.id).limit(limit).offset(offset).subquery()
    page_item = aliased(KitchenItem, page)
    try:
        db.execute(select(func.set_config("statement_timeout", "5000ms", True)))
        rows = db.execute(select(page_item, count.c.total).select_from(count).outerjoin(page, true())).all()
    except SQLAlchemyError:
        db.rollback()
        raise APIErrorException(503, "KITCHEN_UNAVAILABLE", "Kitchen inventory is temporarily unavailable.") from None
    return [item for item, _ in rows if item is not None], rows[0].total


def add_kitchen_item(db: Session, user: User, payload: KitchenItemCreateRequest) -> tuple[KitchenItem, bool]:
    with kitchen_write(db, user.id):
        return ensure_kitchen_item(db, user.id, payload)


def ensure_kitchen_item(
    db: Session, user_id: UUID, payload: KitchenItemCreateRequest, *,
    reactivate: bool = False, check_custom_category: bool = True,
) -> tuple[KitchenItem, bool]:
    """Caller must hold the User lock. Does not begin, commit or retry a write."""
    if isinstance(payload, KitchenCatalogItemCreateRequest):
        # Keep catalog metadata stable until its snapshot is inserted.
        food = db.execute(select(Food.id, Food.name, Food.category).where(Food.id == payload.food_id)
                          .with_for_update(read=True)).one_or_none()
        if food is None:
            raise food_not_found_error()
        values = dict(user_id=user_id, food_id=food.id, name_snapshot=food.name,
                      custom_name_key=None, category=category_for_food_category(food.category).value)
        identity = KitchenItem.food_id == food.id
        index_columns = [KitchenItem.user_id, KitchenItem.food_id]
        index_predicate = text("food_id IS NOT NULL")
    else:
        name_expression = func.btrim(func.regexp_replace(payload.name, "[[:space:]]+", " ", "g"))
        name, key = db.execute(select(name_expression, func.lower(name_expression))).one()
        if not name or len(key) > 255:
            raise APIErrorException(422, "INVALID_KITCHEN_ITEM", "Provide a valid ingredient name of at most 255 characters.")
        values = dict(user_id=user_id, food_id=None, name_snapshot=name,
                      custom_name_key=key, category=payload.category.value)
        identity = (KitchenItem.food_id.is_(None)) & (KitchenItem.custom_name_key == key)
        index_columns = [KitchenItem.user_id, KitchenItem.custom_name_key]
        index_predicate = text("food_id IS NULL")
    item = db.scalar(insert(KitchenItem).values(**values)
                     .on_conflict_do_nothing(index_elements=index_columns, index_where=index_predicate)
                     .returning(KitchenItem))
    created = item is not None
    if item is None:
        item = db.scalar(select(KitchenItem).where(KitchenItem.user_id == user_id, identity)
                         .execution_options(populate_existing=True))
        if item is None:
            raise APIErrorException(503, "KITCHEN_BUSY", "Kitchen inventory changed. Check it before retrying.", headers={"Retry-After": "1"})
        if check_custom_category and not isinstance(payload, KitchenCatalogItemCreateRequest) and item.category != payload.category.value:
            raise APIErrorException(409, "KITCHEN_ITEM_CONFLICT", "This custom ingredient already exists with a different category.")
    if reactivate:
        item.available = True
    return item, created


def update_kitchen_item(db: Session, user: User, item_id: UUID, *, available: bool) -> KitchenItem:
    user_id = user.id
    with kitchen_write(db, user_id):
        item = db.scalar(select(KitchenItem).where(KitchenItem.id == item_id, KitchenItem.user_id == user_id)
                         .execution_options(populate_existing=True))
        if item is None:
            raise APIErrorException(404, "KITCHEN_ITEM_NOT_FOUND", "Kitchen ingredient not found.")
        item.available = available
    return item


def delete_kitchen_item(db: Session, user: User, item_id: UUID) -> None:
    user_id = user.id
    with kitchen_write(db, user_id):
        # The same 204 applies to absent and foreign IDs. No existence probe.
        db.execute(delete(KitchenItem).where(KitchenItem.id == item_id, KitchenItem.user_id == user_id))


def clear_kitchen_items(db: Session, user: User) -> None:
    user_id = user.id
    with kitchen_write(db, user_id):
        db.execute(delete(KitchenItem).where(KitchenItem.user_id == user_id))
