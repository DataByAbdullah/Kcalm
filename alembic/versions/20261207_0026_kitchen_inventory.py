"""Availability-based My Kitchen inventory and retained purchase markers.

Revision ID: 20261207_0026
Revises: 20261120_0025

No existing data is backfilled or rewritten. Item snapshot IDs are validated at
insertion rather than foreign-keyed, so item removal retains purchase history.
"""
from alembic import op
import sqlalchemy as sa


revision = "20261207_0026"
down_revision = "20261120_0025"
branch_labels = None
depends_on = None


def timestamps():
    return (
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def upgrade():
    # The existing PK already makes this pair unique. The named key permits an
    # ownership-enforcing composite FK without changing existing Grocery rows.
    op.create_unique_constraint("uq_grocery_lists_id_user", "grocery_lists", ["id", "user_id"])
    op.create_table(
        "kitchen_items",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("food_id", sa.Uuid(), sa.ForeignKey("foods.id"), nullable=True),
        sa.Column("name_snapshot", sa.String(255), nullable=False),
        sa.Column("custom_name_key", sa.String(255), nullable=True),
        sa.Column("category", sa.String(64), nullable=False, server_default="other"),
        sa.Column("available", sa.Boolean(), nullable=False, server_default=sa.true()),
        *timestamps(),
        sa.CheckConstraint(
            "length(btrim(regexp_replace(name_snapshot, '[[:space:]]+', ' ', 'g'))) > 0",
            name="ck_kitchen_items_name_not_blank",
        ),
        sa.CheckConstraint(
            "(food_id IS NOT NULL AND custom_name_key IS NULL) OR "
            "(food_id IS NULL AND custom_name_key IS NOT NULL AND "
            "custom_name_key = lower(btrim(regexp_replace(name_snapshot, '[[:space:]]+', ' ', 'g'))))",
            name="ck_kitchen_items_identity",
        ),
        sa.CheckConstraint(
            "category IN ('produce', 'meat_seafood', 'dairy', 'grains', 'pantry', 'frozen', 'other')",
            name="ck_kitchen_items_category",
        ),
    )
    op.create_index("uq_kitchen_items_user_food", "kitchen_items", ["user_id", "food_id"], unique=True,
                    postgresql_where=sa.text("food_id IS NOT NULL"))
    op.create_index("uq_kitchen_items_user_custom", "kitchen_items", ["user_id", "custom_name_key"], unique=True,
                    postgresql_where=sa.text("food_id IS NULL"))
    op.create_index("ix_kitchen_items_user_category", "kitchen_items", ["user_id", "category"])
    op.create_table(
        "kitchen_grocery_transfers",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("grocery_list_id", sa.Uuid(), nullable=False),
        sa.Column("source_key", sa.String(43), nullable=False),
        sa.Column("original_grocery_item_id", sa.Uuid(), nullable=False),
        sa.Column("resolved_food_id", sa.Uuid(), sa.ForeignKey("foods.id"), nullable=True),
        sa.Column("destination_kitchen_item_id", sa.Uuid(), nullable=False),
        sa.Column("purchased_quantity", sa.Float(), nullable=False),
        sa.Column("purchased_unit", sa.String(32), nullable=False),
        sa.Column("purchased_quantity_grams", sa.Float(), nullable=True),
        sa.Column("transferred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        *timestamps(),
        sa.ForeignKeyConstraint(
            ["grocery_list_id", "user_id"], ["grocery_lists.id", "grocery_lists.user_id"],
            name="fk_kitchen_transfers_list_owner", ondelete="CASCADE",
        ),
        sa.UniqueConstraint("user_id", "grocery_list_id", "source_key", name="uq_kitchen_transfers_source"),
        sa.CheckConstraint(
            "coalesce(source_key = 'manual:' || original_grocery_item_id::text OR "
            "(resolved_food_id IS NOT NULL AND source_key = 'food:' || resolved_food_id::text), false)",
            name="ck_kitchen_transfers_source_key",
        ),
        sa.CheckConstraint(
            "purchased_quantity > 0 AND purchased_quantity < 'Infinity'::double precision",
            name="ck_kitchen_transfers_quantity",
        ),
        sa.CheckConstraint(
            "purchased_quantity_grams IS NULL OR (purchased_quantity_grams > 0 AND "
            "purchased_quantity_grams < 'Infinity'::double precision)",
            name="ck_kitchen_transfers_grams",
        ),
        sa.CheckConstraint(
            "length(btrim(regexp_replace(purchased_unit, '[[:space:]]+', ' ', 'g'))) > 0",
            name="ck_kitchen_transfers_unit",
        ),
    )
    op.create_index("ix_kitchen_transfers_list_owner", "kitchen_grocery_transfers", ["grocery_list_id", "user_id"])
    op.create_index("ix_kitchen_transfers_user_time", "kitchen_grocery_transfers", ["user_id", "transferred_at"])
    op.create_index("ix_kitchen_transfers_food", "kitchen_grocery_transfers", ["resolved_food_id"])
    op.execute("""
        CREATE FUNCTION kcalm_kitchen_item_owner_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF (NEW.id, NEW.user_id, NEW.created_at) IS DISTINCT FROM
               (OLD.id, OLD.user_id, OLD.created_at) THEN
                RAISE EXCEPTION 'Immutable kitchen item ownership' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER kitchen_item_owner_guard BEFORE UPDATE ON kitchen_items
        FOR EACH ROW EXECUTE FUNCTION kcalm_kitchen_item_owner_guard()
    """)
    op.execute("""
        CREATE FUNCTION kcalm_kitchen_transfer_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            source_item record;
            destination_item record;
            list_owned boolean;
            expected_key text;
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                IF NEW IS DISTINCT FROM OLD THEN
                    RAISE EXCEPTION 'Immutable kitchen transfer' USING ERRCODE = '23514';
                END IF;
                RETURN NEW;
            END IF;

            -- Consistent lock order: list, source item, destination item. A
            -- future transfer service must take its per-user lock before these.
            -- Qualify with the trigger table's schema, not the caller's search
            -- path. In particular, pg_temp must never shadow ownership checks.
            EXECUTE pg_catalog.format(
                'SELECT true FROM %I.grocery_lists WHERE id = $1 AND user_id = $2 FOR KEY SHARE', TG_TABLE_SCHEMA)
                INTO list_owned USING NEW.grocery_list_id, NEW.user_id;
            IF list_owned IS DISTINCT FROM true THEN
                RAISE EXCEPTION 'Invalid transfer list ownership' USING ERRCODE = '23503';
            END IF;
            EXECUTE pg_catalog.format(
                'SELECT * FROM %I.grocery_list_items WHERE id = $1 AND grocery_list_id = $2 FOR SHARE', TG_TABLE_SCHEMA)
                INTO source_item USING NEW.original_grocery_item_id, NEW.grocery_list_id;
            IF source_item.id IS NULL THEN
                RAISE EXCEPTION 'Invalid transfer source' USING ERRCODE = '23503';
            END IF;
            EXECUTE pg_catalog.format(
                'SELECT * FROM %I.kitchen_items WHERE id = $1 AND user_id = $2 FOR SHARE', TG_TABLE_SCHEMA)
                INTO destination_item USING NEW.destination_kitchen_item_id, NEW.user_id;
            IF destination_item.id IS NULL THEN
                RAISE EXCEPTION 'Invalid transfer destination ownership' USING ERRCODE = '23503';
            END IF;
            IF source_item.manually_added THEN
                expected_key := 'manual:' || source_item.id::text;
            ELSE
                IF source_item.food_id IS NULL OR
                   source_item.food_id IS DISTINCT FROM NEW.resolved_food_id THEN
                    RAISE EXCEPTION 'Invalid transfer catalog identity' USING ERRCODE = '23514';
                END IF;
                expected_key := 'food:' || source_item.food_id::text;
            END IF;
            IF NEW.source_key IS DISTINCT FROM expected_key OR
               destination_item.food_id IS DISTINCT FROM NEW.resolved_food_id OR
               (NEW.resolved_food_id IS NULL AND destination_item.custom_name_key IS DISTINCT FROM
                pg_catalog.lower(pg_catalog.btrim(pg_catalog.regexp_replace(
                    source_item.food_name_snapshot, '[[:space:]]+', ' ', 'g')))) THEN
                RAISE EXCEPTION 'Invalid transfer ingredient identity' USING ERRCODE = '23514';
            END IF;
            IF (NEW.purchased_quantity, NEW.purchased_unit, NEW.purchased_quantity_grams)
               IS DISTINCT FROM (source_item.quantity, source_item.unit, source_item.quantity_grams) THEN
                RAISE EXCEPTION 'Invalid transfer purchase snapshot' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER kitchen_transfer_guard BEFORE INSERT OR UPDATE ON kitchen_grocery_transfers
        FOR EACH ROW EXECUTE FUNCTION kcalm_kitchen_transfer_guard()
    """)


def downgrade():
    # A deliberate feature rollback removes only Kitchen data and its guards.
    # Existing users, food catalog, grocery lists and grocery items are retained.
    op.drop_table("kitchen_grocery_transfers")
    op.execute("DROP FUNCTION kcalm_kitchen_transfer_guard()")
    op.drop_table("kitchen_items")
    op.execute("DROP FUNCTION kcalm_kitchen_item_owner_guard()")
    op.drop_constraint("uq_grocery_lists_id_user", "grocery_lists", type_="unique")
