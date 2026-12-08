"""Database-independent schema checks; run via tests/run_kitchen_stage1.py."""
import ast
import hashlib
import json
from pathlib import Path

from sqlalchemy import CheckConstraint, ForeignKeyConstraint, UniqueConstraint
from sqlalchemy.dialects.postgresql import dialect
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CreateIndex, CreateTable

import app.models
from app.core.database import Base
from app.models.kitchen import KitchenGroceryTransfer, KitchenItem


ROOT = Path(__file__).resolve().parents[2]


def test_metadata_registers_models_without_session_or_planning_dependencies():
    configure_mappers()
    assert app.models.KitchenItem is KitchenItem
    assert app.models.KitchenGroceryTransfer is KitchenGroceryTransfer
    assert not {"browser_sessions", "planning_operations"} & Base.metadata.tables.keys()
    assert "planning_revision" not in Base.metadata.tables["users"].c
    assert len(Base.metadata.sorted_tables) == len(Base.metadata.tables)


def test_postgresql_metadata_compiles_and_identifiers_fit():
    for name in ("kitchen_items", "kitchen_grocery_transfers", "grocery_lists"):
        table = Base.metadata.tables[name]
        assert str(CreateTable(table).compile(dialect=dialect()))
        for index in table.indexes:
            assert len(index.name.encode()) <= 63
            assert str(CreateIndex(index).compile(dialect=dialect()))
        for constraint in table.constraints:
            assert constraint.name is None or len(constraint.name.encode()) <= 63


def test_inventory_has_availability_and_catalog_custom_uniqueness():
    table = KitchenItem.__table__
    assert table.c.available.nullable is False
    assert table.c.available.server_default is not None
    assert not any("quantity" in c.name for c in table.c)
    indexes = {i.name: i for i in table.indexes}
    assert indexes["uq_kitchen_items_user_food"].unique
    assert indexes["uq_kitchen_items_user_custom"].unique
    assert {c.name for c in table.constraints if isinstance(c, CheckConstraint)} == {
        "ck_kitchen_items_identity", "ck_kitchen_items_name_not_blank", "ck_kitchen_items_category",
    }


def test_transfer_snapshot_ids_have_no_item_foreign_keys():
    table = KitchenGroceryTransfer.__table__
    assert not table.c.original_grocery_item_id.foreign_keys
    assert not table.c.destination_kitchen_item_id.foreign_keys
    owner_fk = next(c for c in table.constraints if c.name == "fk_kitchen_transfers_list_owner")
    assert isinstance(owner_fk, ForeignKeyConstraint)
    assert [e.target_fullname for e in owner_fk.elements] == ["grocery_lists.id", "grocery_lists.user_id"]
    assert owner_fk.ondelete == "CASCADE"
    unique = next(c for c in table.constraints if c.name == "uq_kitchen_transfers_source")
    assert isinstance(unique, UniqueConstraint)
    assert list(unique.columns.keys()) == ["user_id", "grocery_list_id", "source_key"]


def test_new_revision_has_stable_parent_and_history_is_unchanged():
    path = ROOT / "alembic/versions/20261207_0026_kitchen_inventory.py"
    fields = {}
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in {"revision", "down_revision"}:
                    fields[target.id] = ast.literal_eval(node.value)
    assert fields == {"revision": "20261207_0026", "down_revision": "20261120_0025"}
    for relative, digest in json.loads((ROOT / "tests/migration_checksums.json").read_text()).items():
        assert hashlib.sha256((ROOT / relative).read_bytes()).hexdigest() == digest, relative
