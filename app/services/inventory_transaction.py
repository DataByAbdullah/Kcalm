"""One lock/commit protocol shared by Grocery and My Kitchen writers."""
from contextlib import contextmanager
from typing import Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import APIErrorException, unauthorized_error
from app.models.user import User


@contextmanager
def inventory_write(db: Session, user_id: UUID, *, resource: Literal["kitchen", "grocery"]):
    """Lock User before any list, source item, catalog or Kitchen item lock.

    Authentication reads may already have opened a transaction. No pending
    caller writes, nested service commits, network calls or retries are allowed.
    All database locks remain held until the single commit or rollback.
    """
    if db.new or db.dirty or db.deleted:
        raise RuntimeError("Inventory writes require a clean database session.")
    try:
        db.execute(select(func.set_config("lock_timeout", "2000ms", True)))
        db.execute(select(func.set_config("statement_timeout", "5000ms", True)))
        if db.scalar(select(User.id).where(User.id == user_id).with_for_update()) is None:
            raise unauthorized_error("INVALID_TOKEN", "Invalid or missing authentication token.")
        yield
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        prefix = "KITCHEN" if resource == "kitchen" else "GROCERY_LIST"
        if getattr(getattr(exc, "orig", None), "sqlstate", None) in {"55P03", "40P01", "40001", "57014"}:
            raise APIErrorException(
                503, prefix + "_BUSY",
                ("Kitchen update could not complete. Check your inventory before retrying." if resource == "kitchen"
                 else "Another inventory update is in progress. Check current data before retrying."),
                headers={"Retry-After": "1"},
            ) from None
        if resource == "grocery":
            # Preserve the existing Grocery generic database-error contract.
            raise APIErrorException(500, "GROCERY_LIST_SAVE_FAILED", "Grocery list could not be saved.") from None
        raise APIErrorException(503, "KITCHEN_UNAVAILABLE", "Kitchen update could not be confirmed. Check your inventory before retrying.") from None
    except Exception:
        db.rollback()
        raise
