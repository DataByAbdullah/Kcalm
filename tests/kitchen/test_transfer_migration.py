from pathlib import Path
from uuid import uuid4

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import delete, insert, inspect, select, text
from sqlalchemy.exc import IntegrityError

from app.core.database import engine
from app.models.grocery import GroceryListItem
from app.models.kitchen import KitchenGroceryTransfer, KitchenItem
from tests.kitchen.test_database import require_explicit_disposable_postgresql, seed, transfer_values


def test_additive_snapshot_migration_preserves_unknown_history_and_round_trips(monkeypatch):
    root = Path(__file__).resolve().parents[2]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "alembic"))
    scripts = ScriptDirectory.from_config(config)
    schema = "transfer_migration_" + uuid4().hex
    with engine.connect() as conn, conn.begin():
        conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        conn.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
        operations = Operations(MigrationContext.configure(conn))
        for script in reversed(list(scripts.iterate_revisions("20261207_0026", "base"))):
            monkeypatch.setattr(script.module, "op", operations, raising=False)
            script.module.upgrade()
        w = seed(conn)
        old = transfer_values(w)
        conn.execute(insert(KitchenGroceryTransfer).values(old))
        conn.execute(delete(GroceryListItem).where(GroceryListItem.id == w.source))
        conn.execute(delete(KitchenItem).where(KitchenItem.id == w.destination))
        before = conn.execute(text("SELECT * FROM kitchen_grocery_transfers WHERE id = :id"), {"id": old["id"]}).mappings().one()
        existing = {name: conn.execute(text(f'SELECT * FROM "{name}" ORDER BY id')).all()
                    for name in ("users", "foods", "grocery_lists", "grocery_list_items", "kitchen_items")}
        migration = scripts.get_revision("20261207_0027").module
        monkeypatch.setattr(migration, "op", operations)
        migration.upgrade()
        row = conn.execute(select(KitchenGroceryTransfer).where(KitchenGroceryTransfer.id == old["id"])).mappings().one()
        assert all(row[name] == value for name, value in before.items())
        for name in ("purchased_name_snapshot", "destination_name_snapshot", "destination_category_snapshot"):
            assert row[name] is None
        for name, rows in existing.items():
            assert conn.execute(text(f'SELECT * FROM "{name}" ORDER BY id')).all() == rows
        new = transfer_values(w, manual=True)
        conn.execute(insert(KitchenGroceryTransfer).values(new))
        row = conn.execute(select(KitchenGroceryTransfer).where(KitchenGroceryTransfer.id == new["id"])).mappings().one()
        assert row["purchased_name_snapshot"] == "Custom Ingredient"
        assert row["destination_name_snapshot"] == "Custom Ingredient"
        assert row["destination_category_snapshot"] == "other"
        with pytest.raises(IntegrityError) as failure:
            with conn.begin_nested():
                conn.execute(insert(KitchenGroceryTransfer).values(transfer_values(w, manual=True) | {"purchased_name_snapshot": "Forged"}))
        assert failure.value.orig.sqlstate == "23514"
        migration.downgrade()
        columns = {c["name"] for c in inspect(conn).get_columns("kitchen_grocery_transfers", schema=schema)}
        assert "purchased_name_snapshot" not in columns
        assert conn.scalar(text("SELECT count(*) FROM kitchen_grocery_transfers")) == 2
        migration.upgrade()
        assert conn.scalar(text("SELECT count(*) FROM kitchen_grocery_transfers WHERE purchased_name_snapshot IS NULL")) == 2
        conn.rollback()
