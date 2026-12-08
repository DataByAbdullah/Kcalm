"""Atomic purchased-item transfer; repeat purchases never replay inventory effects."""
from math import isfinite
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import func, select, true
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, aliased

from app.core.enums import GroceryCategory
from app.core.exceptions import APIErrorException
from app.models.grocery import GroceryList
from app.models.kitchen import KitchenGroceryTransfer
from app.models.user import User
from app.schemas.kitchen import KitchenCatalogItemCreateRequest, KitchenCustomItemCreateRequest
from app.schemas.kitchen_transfer import (
    KitchenTransferListResponse, KitchenTransferRecordResponse,
    KitchenTransferRequest, KitchenTransferResponse,
)
from app.services.grocery_service import (
    ensure_grocery_list_modifiable, get_grocery_list_for_update,
    grocery_list_item_for_update, grocery_list_not_found_error,
)
from app.services.inventory_transaction import inventory_write
from app.services.kitchen_service import ensure_kitchen_item


def transfer_grocery_item(
    db: Session, user: User, grocery_list_id: UUID, item_id: UUID, payload: KitchenTransferRequest,
) -> KitchenTransferResponse:
    user_id = user.id
    with inventory_write(db, user_id, resource="grocery"):
        grocery_list = get_grocery_list_for_update(db, user_id, grocery_list_id)
        ensure_grocery_list_modifiable(grocery_list)
        item = grocery_list_item_for_update(db, grocery_list, item_id)
        source_key = f"manual:{item.id}" if item.manually_added else f"food:{item.food_id}"
        if not item.manually_added and (item.food_id is None or payload.resolved_food_id not in {None, item.food_id}):
            raise APIErrorException(422, "INVALID_KITCHEN_TRANSFER", "Generated grocery items must use their catalog ingredient.")
        marker = db.scalar(select(KitchenGroceryTransfer).where(
            KitchenGroceryTransfer.user_id == user_id,
            KitchenGroceryTransfer.grocery_list_id == grocery_list_id,
            KitchenGroceryTransfer.source_key == source_key,
        ).with_for_update().execution_options(populate_existing=True))
        if marker is not None:
            if item.manually_added and "resolved_food_id" in payload.model_fields_set and payload.resolved_food_id != marker.resolved_food_id:
                raise APIErrorException(409, "KITCHEN_TRANSFER_MAPPING_CONFLICT", "This purchase was already transferred with a different ingredient mapping.")
            # An explicit purchase request can check the row again, but it never
            # recreates/reactivates Kitchen inventory or changes its old marker.
            item.checked = True
            result = KitchenTransferResponse(
                grocery_list_id=grocery_list_id, source_grocery_item_id=item.id,
                kitchen_item_id=marker.destination_kitchen_item_id, status="already_transferred",
                kitchen_item_created=False, checked=True,
            )
        else:
            if (not isfinite(item.quantity) or item.quantity <= 0 or
                    (item.quantity_grams is not None and (not isfinite(item.quantity_grams) or item.quantity_grams <= 0))
                    or not item.food_name_snapshot.strip() or not item.unit.strip()):
                raise APIErrorException(422, "INVALID_KITCHEN_TRANSFER", "This grocery item has invalid purchase data.")
            resolved_food_id = payload.resolved_food_id if item.manually_added else item.food_id
            try:
                inventory_payload = (KitchenCatalogItemCreateRequest(food_id=resolved_food_id)
                                     if resolved_food_id is not None else KitchenCustomItemCreateRequest(
                                         name=item.food_name_snapshot, category=GroceryCategory(item.category)))
            except (ValidationError, ValueError):
                raise APIErrorException(422, "INVALID_KITCHEN_TRANSFER", "This grocery item has invalid ingredient data.") from None
            kitchen_item, created = ensure_kitchen_item(
                db, user_id, inventory_payload, reactivate=True, check_custom_category=False,
            )
            item.checked = True
            db.flush()
            db.add(KitchenGroceryTransfer(
                user_id=user_id, grocery_list_id=grocery_list_id, source_key=source_key,
                original_grocery_item_id=item.id, resolved_food_id=resolved_food_id,
                destination_kitchen_item_id=kitchen_item.id, purchased_quantity=item.quantity,
                purchased_unit=item.unit, purchased_quantity_grams=item.quantity_grams,
                transferred_at=func.clock_timestamp(),
                # PostgreSQL captures/verifies purchase and destination display
                # snapshots in the same transaction; no live joins on readback.
            ))
            db.flush()
            result = KitchenTransferResponse(
                grocery_list_id=grocery_list_id, source_grocery_item_id=item.id,
                kitchen_item_id=kitchen_item.id, status="transferred",
                kitchen_item_created=created, checked=True,
            )
    return result


def list_kitchen_transfers(
    db: Session, user: User, grocery_list_id: UUID, *, limit: int = 20, offset: int = 0,
) -> KitchenTransferListResponse:
    try:
        db.execute(select(func.set_config("statement_timeout", "5000ms", True)))
        db.execute(select(func.set_config("lock_timeout", "2000ms", True)))
        if db.scalar(select(GroceryList.id).where(GroceryList.id == grocery_list_id, GroceryList.user_id == user.id)) is None:
            raise grocery_list_not_found_error()
        matching = select(KitchenGroceryTransfer).where(
            KitchenGroceryTransfer.user_id == user.id,
            KitchenGroceryTransfer.grocery_list_id == grocery_list_id,
        ).cte("matching_transfers")
        matching_record = aliased(KitchenGroceryTransfer, matching)
        count = select(func.count().label("total")).select_from(matching).subquery()
        page = select(matching_record).order_by(matching_record.transferred_at, matching_record.id).limit(limit).offset(offset).subquery()
        record = aliased(KitchenGroceryTransfer, page)
        rows = db.execute(select(record, count.c.total).select_from(count).outerjoin(page, true())).all()
    except SQLAlchemyError:
        db.rollback()
        raise APIErrorException(503, "GROCERY_LIST_UNAVAILABLE", "Transfer history is temporarily unavailable.") from None
    return KitchenTransferListResponse(items=[KitchenTransferRecordResponse(
        id=row.id, grocery_list_id=row.grocery_list_id, source_key=row.source_key,
        source_grocery_item_id=row.original_grocery_item_id,
        kitchen_item_id=row.destination_kitchen_item_id, resolved_food_id=row.resolved_food_id,
        purchased_name_snapshot=row.purchased_name_snapshot,
        destination_name_snapshot=row.destination_name_snapshot,
        destination_category_snapshot=row.destination_category_snapshot,
        purchased_quantity=row.purchased_quantity, purchased_unit=row.purchased_unit,
        purchased_quantity_grams=row.purchased_quantity_grams, transferred_at=row.transferred_at,
    ) for row, _ in rows if row is not None], total=rows[0].total, limit=limit, offset=offset)
