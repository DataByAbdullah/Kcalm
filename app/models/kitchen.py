"""Availability inventory and durable Grocery purchase markers.

Snapshot IDs deliberately have no item foreign keys: deleting a grocery item or
kitchen entry must not make an old purchase eligible for another transfer. The
migration validates their ownership on insertion and makes markers immutable.
"""
from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, Float, ForeignKey,
    ForeignKeyConstraint, Index, String, UniqueConstraint, func, text, true,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import GroceryCategory
from app.models.base import TimestampedUUIDBase


class KitchenItem(TimestampedUUIDBase):
    __tablename__ = "kitchen_items"
    __table_args__ = (
        CheckConstraint(
            "length(btrim(regexp_replace(name_snapshot, '[[:space:]]+', ' ', 'g'))) > 0",
            name="ck_kitchen_items_name_not_blank",
        ),
        CheckConstraint(
            "(food_id IS NOT NULL AND custom_name_key IS NULL) OR "
            "(food_id IS NULL AND custom_name_key IS NOT NULL AND "
            "custom_name_key = lower(btrim(regexp_replace(name_snapshot, '[[:space:]]+', ' ', 'g'))))",
            name="ck_kitchen_items_identity",
        ),
        CheckConstraint(
            "category IN ('produce', 'meat_seafood', 'dairy', 'grains', 'pantry', 'frozen', 'other')",
            name="ck_kitchen_items_category",
        ),
        Index(
            "uq_kitchen_items_user_food", "user_id", "food_id", unique=True,
            postgresql_where=text("food_id IS NOT NULL"),
        ),
        Index(
            "uq_kitchen_items_user_custom", "user_id", "custom_name_key", unique=True,
            postgresql_where=text("food_id IS NULL"),
        ),
        Index("ix_kitchen_items_user_category", "user_id", "category"),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    food_id: Mapped[UUID | None] = mapped_column(ForeignKey("foods.id"), nullable=True)
    name_snapshot: Mapped[str] = mapped_column(String(255), nullable=False)
    custom_name_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    category: Mapped[str] = mapped_column(
        String(64), nullable=False, default=GroceryCategory.OTHER.value, server_default="other",
    )
    available: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=true())


class KitchenGroceryTransfer(TimestampedUUIDBase):
    __tablename__ = "kitchen_grocery_transfers"
    __table_args__ = (
        ForeignKeyConstraint(
            ["grocery_list_id", "user_id"], ["grocery_lists.id", "grocery_lists.user_id"],
            name="fk_kitchen_transfers_list_owner", ondelete="CASCADE",
        ),
        UniqueConstraint("user_id", "grocery_list_id", "source_key", name="uq_kitchen_transfers_source"),
        CheckConstraint(
            "coalesce(source_key = 'manual:' || original_grocery_item_id::text OR "
            "(resolved_food_id IS NOT NULL AND source_key = 'food:' || resolved_food_id::text), false)",
            name="ck_kitchen_transfers_source_key",
        ),
        CheckConstraint(
            "purchased_quantity > 0 AND purchased_quantity < 'Infinity'::double precision",
            name="ck_kitchen_transfers_quantity",
        ),
        CheckConstraint(
            "purchased_quantity_grams IS NULL OR (purchased_quantity_grams > 0 AND "
            "purchased_quantity_grams < 'Infinity'::double precision)",
            name="ck_kitchen_transfers_grams",
        ),
        CheckConstraint(
            "length(btrim(regexp_replace(purchased_unit, '[[:space:]]+', ' ', 'g'))) > 0",
            name="ck_kitchen_transfers_unit",
        ),
        CheckConstraint(
            "purchased_name_snapshot IS NULL OR length(btrim(regexp_replace(purchased_name_snapshot, '[[:space:]]+', ' ', 'g'))) > 0",
            name="ck_kitchen_transfers_purchase_name",
        ),
        CheckConstraint(
            "destination_name_snapshot IS NULL OR length(btrim(regexp_replace(destination_name_snapshot, '[[:space:]]+', ' ', 'g'))) > 0",
            name="ck_kitchen_transfers_destination_name",
        ),
        CheckConstraint(
            "destination_category_snapshot IS NULL OR destination_category_snapshot IN ('produce', 'meat_seafood', 'dairy', 'grains', 'pantry', 'frozen', 'other')",
            name="ck_kitchen_transfers_destination_category",
        ),
        Index("ix_kitchen_transfers_list_owner", "grocery_list_id", "user_id"),
        Index("ix_kitchen_transfers_user_time", "user_id", "transferred_at"),
        Index("ix_kitchen_transfers_food", "resolved_food_id"),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    grocery_list_id: Mapped[UUID] = mapped_column(nullable=False)
    source_key: Mapped[str] = mapped_column(String(43), nullable=False)
    original_grocery_item_id: Mapped[UUID] = mapped_column(nullable=False)
    resolved_food_id: Mapped[UUID | None] = mapped_column(ForeignKey("foods.id"), nullable=True)
    destination_kitchen_item_id: Mapped[UUID] = mapped_column(nullable=False)
    # Null only for pre-Stage-3 history. The insert trigger captures exact values
    # for every new marker without inventing names for deleted historical rows.
    purchased_name_snapshot: Mapped[str | None] = mapped_column(String(255), nullable=True)
    destination_name_snapshot: Mapped[str | None] = mapped_column(String(255), nullable=True)
    destination_category_snapshot: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # These mirror existing Grocery quantities. They are finite snapshots only,
    # never stock balances, unit conversions, or nutrition inputs.
    purchased_quantity: Mapped[float] = mapped_column(Float, nullable=False)
    purchased_unit: Mapped[str] = mapped_column(String(32), nullable=False)
    purchased_quantity_grams: Mapped[float | None] = mapped_column(Float, nullable=True)
    transferred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )
