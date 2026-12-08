"""Purchase/destination display snapshots for newly recorded Kitchen transfers.

Revision ID: 20261207_0027
Revises: 20261207_0026

Existing immutable markers are not rewritten: historical names may be unknown.
"""
from alembic import op
import sqlalchemy as sa

revision = "20261207_0027"
down_revision = "20261207_0026"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("kitchen_grocery_transfers", sa.Column("purchased_name_snapshot", sa.String(255), nullable=True))
    op.add_column("kitchen_grocery_transfers", sa.Column("destination_name_snapshot", sa.String(255), nullable=True))
    op.add_column("kitchen_grocery_transfers", sa.Column("destination_category_snapshot", sa.String(64), nullable=True))
    op.create_check_constraint("ck_kitchen_transfers_purchase_name", "kitchen_grocery_transfers",
        "purchased_name_snapshot IS NULL OR length(btrim(regexp_replace(purchased_name_snapshot, '[[:space:]]+', ' ', 'g'))) > 0")
    op.create_check_constraint("ck_kitchen_transfers_destination_name", "kitchen_grocery_transfers",
        "destination_name_snapshot IS NULL OR length(btrim(regexp_replace(destination_name_snapshot, '[[:space:]]+', ' ', 'g'))) > 0")
    op.create_check_constraint("ck_kitchen_transfers_destination_category", "kitchen_grocery_transfers",
        "destination_category_snapshot IS NULL OR destination_category_snapshot IN ('produce', 'meat_seafood', 'dairy', 'grains', 'pantry', 'frozen', 'other')")
    op.execute("""
        CREATE FUNCTION kcalm_kitchen_transfer_snapshot_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE source_name text; destination_name text; destination_category text;
        BEGIN
            EXECUTE pg_catalog.format(
                'SELECT food_name_snapshot FROM %I.grocery_list_items WHERE id = $1 AND grocery_list_id = $2 FOR SHARE', TG_TABLE_SCHEMA)
                INTO source_name USING NEW.original_grocery_item_id, NEW.grocery_list_id;
            EXECUTE pg_catalog.format(
                'SELECT name_snapshot, category FROM %I.kitchen_items WHERE id = $1 AND user_id = $2 FOR SHARE', TG_TABLE_SCHEMA)
                INTO destination_name, destination_category USING NEW.destination_kitchen_item_id, NEW.user_id;
            IF source_name IS NULL OR destination_name IS NULL THEN
                RAISE EXCEPTION 'Invalid transfer snapshot source' USING ERRCODE = '23503';
            END IF;
            IF (NEW.purchased_name_snapshot IS NOT NULL AND NEW.purchased_name_snapshot IS DISTINCT FROM source_name)
                OR (NEW.destination_name_snapshot IS NOT NULL AND NEW.destination_name_snapshot IS DISTINCT FROM destination_name)
                OR (NEW.destination_category_snapshot IS NOT NULL AND NEW.destination_category_snapshot IS DISTINCT FROM destination_category) THEN
                RAISE EXCEPTION 'Invalid transfer display snapshot' USING ERRCODE = '23514';
            END IF;
            NEW.purchased_name_snapshot := source_name;
            NEW.destination_name_snapshot := destination_name;
            NEW.destination_category_snapshot := destination_category;
            RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER kitchen_transfer_snapshot_guard BEFORE INSERT ON kitchen_grocery_transfers
        FOR EACH ROW EXECUTE FUNCTION kcalm_kitchen_transfer_snapshot_guard()
    """)


def downgrade():
    op.execute("DROP TRIGGER kitchen_transfer_snapshot_guard ON kitchen_grocery_transfers")
    op.execute("DROP FUNCTION kcalm_kitchen_transfer_snapshot_guard()")
    for name in ("ck_kitchen_transfers_purchase_name", "ck_kitchen_transfers_destination_name", "ck_kitchen_transfers_destination_category"):
        op.drop_constraint(name, "kitchen_grocery_transfers", type_="check")
    for name in ("destination_category_snapshot", "destination_name_snapshot", "purchased_name_snapshot"):
        op.drop_column("kitchen_grocery_transfers", name)
