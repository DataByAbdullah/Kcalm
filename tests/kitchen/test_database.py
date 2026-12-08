"""Real PostgreSQL constraints, retention, concurrency and migration checks."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import os
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import delete, insert, inspect, select, text, update
from sqlalchemy.exc import IntegrityError

from app.core.database import Base, engine
from app.models.food import Food
from app.models.grocery import GroceryList, GroceryListItem
from app.models.kitchen import KitchenGroceryTransfer, KitchenItem
from app.models.meal_plan import WeeklyMealPlan
from app.models.user import User


ROOT = Path(__file__).resolve().parents[2]
ITEM = KitchenItem.__table__
TRANSFER = KitchenGroceryTransfer.__table__


@pytest.fixture(scope="module", autouse=True)
def require_explicit_disposable_postgresql():
    # The runner verifies this *before* pytest loads the repository's existing
    # mutating conftest fixtures. Never run this suite against implicit settings.
    nonce = os.environ.get("KCALM_KITCHEN_TEST_NONCE")
    if not nonce:
        pytest.skip("Use the guarded Kitchen runner with an explicit disposable PostgreSQL manifest.")
    assert engine.url.host == "127.0.0.1"
    assert engine.url.database == os.environ["KCALM_KITCHEN_TEST_DATABASE"]
    assert engine.url.username == os.environ["KCALM_KITCHEN_TEST_USERNAME"]
    with engine.connect() as conn:
        assert conn.execute(text("SELECT nonce FROM public.kitchen_test_guard")).all() == [(nonce,)]


def seed(conn):
    ids = {name: uuid4() for name in (
        "user", "other_user", "food", "other_food", "week", "other_week",
        "grocery_list", "other_list", "source", "other_source", "manual_source",
        "destination", "other_destination", "custom_destination",
    )}
    for key in ("user", "other_user"):
        conn.execute(insert(User).values(id=ids[key], email=f"kitchen-{ids[key]}@example.invalid",
                                         password_hash="isolated-test-placeholder"))
    for key in ("food", "other_food"):
        conn.execute(insert(Food).values(id=ids[key], name="Catalog ingredient", category="vegetable"))
    for week, user in (("week", "user"), ("other_week", "other_user")):
        conn.execute(insert(WeeklyMealPlan).values(id=ids[week], user_id=ids[user],
                                                  start_date=date(2040, 1, 1), end_date=date(2040, 1, 7)))
    for grocery_list, user, week in (("grocery_list", "user", "week"), ("other_list", "other_user", "other_week")):
        conn.execute(insert(GroceryList).values(id=ids[grocery_list], user_id=ids[user], weekly_plan_id=ids[week]))
    for source, grocery_list in (("source", "grocery_list"), ("other_source", "other_list")):
        conn.execute(insert(GroceryListItem).values(
            id=ids[source], grocery_list_id=ids[grocery_list], food_id=ids["food"],
            food_name_snapshot="Catalog ingredient", quantity=250.5, unit="g", quantity_grams=250.5,
        ))
    conn.execute(insert(GroceryListItem).values(
        id=ids["manual_source"], grocery_list_id=ids["grocery_list"], food_name_snapshot="Custom Ingredient",
        quantity=2, unit="bottle", manually_added=True,
    ))
    for destination, user in (("destination", "user"), ("other_destination", "other_user")):
        conn.execute(insert(ITEM).values(id=ids[destination], user_id=ids[user], food_id=ids["food"],
                                         name_snapshot="Catalog ingredient"))
    conn.execute(insert(ITEM).values(id=ids["custom_destination"], user_id=ids["user"],
                                     name_snapshot="Custom Ingredient", custom_name_key="custom ingredient"))
    return SimpleNamespace(**ids)


@pytest.fixture
def world():
    with engine.connect() as conn:
        with conn.begin():
            state = seed(conn)
            yield conn, state
            conn.rollback()


def transfer_values(w, *, manual=False, **changes):
    values = dict(
        id=uuid4(), user_id=w.user, grocery_list_id=w.grocery_list,
        source_key=f"manual:{w.manual_source}" if manual else f"food:{w.food}",
        original_grocery_item_id=w.manual_source if manual else w.source,
        resolved_food_id=None if manual else w.food,
        destination_kitchen_item_id=w.custom_destination if manual else w.destination,
        purchased_quantity=2.0 if manual else 250.5, purchased_unit="bottle" if manual else "g",
        purchased_quantity_grams=None if manual else 250.5,
    )
    return values | changes


def rejected(conn, statement, sqlstate="23514", constraint=None):
    with pytest.raises(IntegrityError) as failure:
        with conn.begin_nested():
            conn.execute(statement)
    assert failure.value.orig.sqlstate == sqlstate
    if constraint:
        assert failure.value.orig.diag.constraint_name == constraint


def test_inventory_defaults_and_per_user_uniqueness(world):
    conn, w = world
    row = conn.execute(select(ITEM).where(ITEM.c.id == w.destination)).mappings().one()
    assert row["available"] is True and row["category"] == "other"
    assert row["created_at"] is not None and row["updated_at"] is not None
    rejected(conn, insert(ITEM).values(user_id=w.user, food_id=w.food, name_snapshot="Duplicate"),
             "23505", "uq_kitchen_items_user_food")
    rejected(conn, insert(ITEM).values(user_id=w.user, name_snapshot="  Custom   Ingredient  ",
                                      custom_name_key="custom ingredient"), "23505", "uq_kitchen_items_user_custom")
    conn.execute(insert(ITEM).values(user_id=w.other_user, name_snapshot="Custom Ingredient",
                                    custom_name_key="custom ingredient"))
    conn.execute(update(ITEM).where(ITEM.c.id == w.destination).values(available=False))
    assert conn.scalar(select(ITEM.c.available).where(ITEM.c.id == w.destination)) is False


@pytest.mark.parametrize("changes", [
    {"food_id": None, "custom_name_key": None},
    {"custom_name_key": "catalog ingredient"},
    {"food_id": None, "custom_name_key": "WRONG"},
    {"name_snapshot": " \t\n "},
    {"food_id": None, "name_snapshot": "\t", "custom_name_key": ""},
    {"category": "not_a_category"},
])
def test_invalid_inventory_identity_and_category(world, changes):
    conn, w = world
    rejected(conn, insert(ITEM).values(dict(user_id=w.user, food_id=w.other_food,
                                           name_snapshot="Catalog ingredient") | changes))


def test_custom_normalization_and_foreign_keys(world):
    conn, w = world
    conn.execute(insert(ITEM).values(user_id=w.user, name_snapshot=" \tDRIED\n Herbs  ", custom_name_key="dried herbs"))
    rejected(conn, insert(ITEM).values(user_id=uuid4(), food_id=w.food, name_snapshot="Missing owner"), "23503")
    rejected(conn, insert(ITEM).values(user_id=w.user, food_id=uuid4(), name_snapshot="Missing catalog"), "23503")
    rejected(conn, update(ITEM).where(ITEM.c.id == w.destination).values(user_id=w.other_user))


def test_generated_and_manual_transfer_snapshots(world):
    conn, w = world
    for manual in (False, True):
        values = transfer_values(w, manual=manual)
        conn.execute(insert(TRANSFER).values(values))
        row = conn.execute(select(TRANSFER).where(TRANSFER.c.id == values["id"])).mappings().one()
        assert all(row[k] == v for k, v in values.items())
        assert row["transferred_at"] is not None
    assert conn.scalar(select(GroceryListItem.checked).where(GroceryListItem.id == w.source)) is False


def test_manual_catalog_resolution(world):
    conn, w = world
    conn.execute(insert(TRANSFER).values(transfer_values(
        w, manual=True, resolved_food_id=w.food, destination_kitchen_item_id=w.destination,
    )))


def test_transfer_guard_does_not_trust_temporary_shadow_tables(world):
    conn, w = world
    # A database connection may have a temporary table with the same name. The
    # guard must validate the actual destination table belonging to its trigger.
    conn.execute(text("CREATE TEMP TABLE kitchen_items AS SELECT * FROM public.kitchen_items WHERE id = :id"),
                 {"id": w.other_destination})
    conn.execute(text("UPDATE pg_temp.kitchen_items SET user_id = :owner"), {"owner": w.user})
    conn.execute(text("SET LOCAL search_path TO pg_temp, public"))
    rejected(conn, insert(TRANSFER).values(transfer_values(w, destination_kitchen_item_id=w.other_destination)), "23503")


@pytest.mark.parametrize("field", ["list_owner", "source", "destination", "missing_source", "missing_destination"])
def test_cross_user_and_missing_snapshot_ownership_rejected(world, field):
    conn, w = world
    changes = {
        "list_owner": {"grocery_list_id": w.other_list},
        "source": {"original_grocery_item_id": w.other_source},
        "destination": {"destination_kitchen_item_id": w.other_destination},
        "missing_source": {"original_grocery_item_id": uuid4()},
        "missing_destination": {"destination_kitchen_item_id": uuid4()},
    }[field]
    rejected(conn, insert(TRANSFER).values(transfer_values(w, **changes)), "23503")


@pytest.mark.parametrize("changes", [
    {"source_key": "bad"}, {"source_key": "food:not-a-uuid"},
    {"purchased_quantity": 251}, {"purchased_unit": "kg"}, {"purchased_quantity_grams": None},
    {"resolved_food_id": None},
])
def test_transfer_rejects_inconsistent_identity_and_snapshot(world, changes):
    conn, w = world
    rejected(conn, insert(TRANSFER).values(transfer_values(w, **changes)))


@pytest.mark.parametrize("value", [0, -1, float("inf"), float("-inf"), float("nan")])
def test_transfer_quantities_must_be_positive_and_finite(world, value):
    conn, w = world
    # Corrupt a source only in this rolled-back fixture, so the table CHECK,
    # rather than the source-comparison trigger, must reject non-finite values.
    if value > 0 or str(value) == "nan":
        conn.execute(update(GroceryListItem).where(GroceryListItem.id == w.source)
                     .values(quantity=value, quantity_grams=value))
    rejected(conn, insert(TRANSFER).values(transfer_values(w, purchased_quantity=value, purchased_quantity_grams=value)))


def test_transfers_are_immutable_and_survive_item_deletion_and_regeneration(world):
    conn, w = world
    values = transfer_values(w)
    conn.execute(insert(TRANSFER).values(values))
    rejected(conn, update(TRANSFER).where(TRANSFER.c.id == values["id"]).values(user_id=w.other_user))
    rejected(conn, update(TRANSFER).where(TRANSFER.c.id == values["id"]).values(source_key=f"manual:{w.source}"))
    rejected(conn, update(TRANSFER).where(TRANSFER.c.id == values["id"]).values(purchased_quantity=500))
    conn.execute(delete(GroceryListItem).where(GroceryListItem.id == w.source))
    replacement = uuid4()
    conn.execute(insert(GroceryListItem).values(id=replacement, grocery_list_id=w.grocery_list,
                 food_id=w.food, food_name_snapshot="Catalog ingredient", quantity=250.5, unit="g", quantity_grams=250.5))
    rejected(conn, insert(TRANSFER).values(transfer_values(w, original_grocery_item_id=replacement)),
             "23505", "uq_kitchen_transfers_source")
    conn.execute(delete(ITEM).where(ITEM.c.user_id == w.user))
    row = conn.execute(select(TRANSFER).where(TRANSFER.c.id == values["id"])).mappings().one()
    assert row["destination_kitchen_item_id"] == w.destination
    assert row["original_grocery_item_id"] == w.source
    assert row["source_key"] == f"food:{w.food}"


def test_uncheck_and_quantity_edits_do_not_mutate_transfer_history(world):
    conn, w = world
    values = transfer_values(w, manual=True)
    conn.execute(insert(TRANSFER).values(values))
    conn.execute(update(GroceryListItem).where(GroceryListItem.id == w.manual_source).values(checked=False, quantity=9))
    assert conn.scalar(select(TRANSFER.c.purchased_quantity).where(TRANSFER.c.id == values["id"])) == 2
    assert conn.scalar(select(ITEM.c.available).where(ITEM.c.id == w.custom_destination)) is True


def test_account_delete_cascades_only_owned_inventory_and_transfers(world):
    conn, w = world
    conn.execute(insert(TRANSFER).values(transfer_values(w)))
    conn.execute(delete(User).where(User.id == w.user))
    assert not conn.execute(select(ITEM).where(ITEM.c.user_id == w.user)).all()
    assert not conn.execute(select(TRANSFER).where(TRANSFER.c.user_id == w.user)).all()
    assert conn.scalar(select(ITEM.c.id).where(ITEM.c.user_id == w.other_user)) == w.other_destination


def test_same_food_in_a_different_list_has_a_distinct_purchase_identity(world):
    conn, w = world
    conn.execute(insert(TRANSFER).values(transfer_values(w)))
    other_list = uuid4()
    conn.execute(insert(GroceryList).values(id=other_list, user_id=w.user, weekly_plan_id=w.week, status="archived"))
    source = uuid4()
    conn.execute(insert(GroceryListItem).values(id=source, grocery_list_id=other_list, food_id=w.food,
                 food_name_snapshot="Catalog ingredient", quantity=250.5, unit="g", quantity_grams=250.5))
    conn.execute(insert(TRANSFER).values(transfer_values(w, grocery_list_id=other_list, original_grocery_item_id=source)))


def test_schema_matches_model_metadata():
    with engine.connect() as conn:
        context = MigrationContext.configure(conn, opts={
            "include_object": lambda obj, name, kind, reflected, compare_to:
                name in {"kitchen_items", "kitchen_grocery_transfers", "grocery_lists"} if kind == "table" else True,
        })
        assert compare_metadata(context, Base.metadata) == []
        for table in ("kitchen_items", "kitchen_grocery_transfers"):
            actual = {c["name"] for c in inspect(conn).get_check_constraints(table)}
            expected = {c.name for c in Base.metadata.tables[table].constraints if c.__class__.__name__ == "CheckConstraint"}
            assert actual == expected


def test_concurrent_duplicate_transfers_from_independent_connections():
    with engine.begin() as conn:
        w = seed(conn)
    first_inserted, release_first, second_started = Event(), Event(), Event()

    def first():
        with engine.begin() as conn:
            conn.execute(insert(TRANSFER).values(transfer_values(w)))
            first_inserted.set()
            assert release_first.wait(5)

    def second():
        assert first_inserted.wait(5)
        try:
            with engine.begin() as conn:
                conn.execute(text("SET LOCAL lock_timeout = '3s'"))
                second_started.set()
                conn.execute(insert(TRANSFER).values(transfer_values(w)))
        except IntegrityError as exc:
            return exc.orig.sqlstate, exc.orig.diag.constraint_name
        return "unexpected success"

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            one, two = pool.submit(first), pool.submit(second)
            assert second_started.wait(5)
            # The second connection must wait for the first transaction's unique
            # key decision, not independently accept a second purchase marker.
            assert not two.done()
            release_first.set()
            one.result(timeout=5)
            assert two.result(timeout=5) == ("23505", "uq_kitchen_transfers_source")
        with engine.connect() as conn:
            assert len(conn.execute(select(TRANSFER).where(TRANSFER.c.user_id == w.user)).all()) == 1
    finally:
        release_first.set()
        with engine.begin() as conn:
            conn.execute(delete(User).where(User.id.in_([w.user, w.other_user])))
            conn.execute(delete(Food).where(Food.id.in_([w.food, w.other_food])))


def test_full_baseline_upgrade_downgrade_preserves_existing_rows(monkeypatch):
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))
    scripts = ScriptDirectory.from_config(config)
    schema = "kitchen_migration_" + uuid4().hex
    with engine.connect() as conn, conn.begin():
        conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        conn.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
        operations = Operations(MigrationContext.configure(conn))
        for script in reversed(list(scripts.iterate_revisions("20261120_0025", "base"))):
            # The first historical revision is a no-op and has no op import.
            monkeypatch.setattr(script.module, "op", operations, raising=False)
            script.module.upgrade()
        w = seed_baseline(conn)
        before = {name: conn.execute(text(f'SELECT * FROM "{name}" ORDER BY id')).all()
                  for name in ("users", "foods", "weekly_meal_plans", "grocery_lists", "grocery_list_items", "recipes")}
        migration = scripts.get_revision("20261207_0026").module
        monkeypatch.setattr(migration, "op", operations)
        for _ in range(2):
            migration.upgrade()
            assert conn.scalar(text("SELECT count(*) FROM kitchen_items")) == 0
            for name, rows in before.items():
                assert conn.execute(text(f'SELECT * FROM "{name}" ORDER BY id')).all() == rows
            conn.execute(insert(ITEM).values(id=w.destination, user_id=w.user, food_id=w.food, name_snapshot="Ingredient"))
            conn.execute(insert(TRANSFER).values(transfer_values(w)))
            migration.downgrade()
            assert not inspect(conn).has_table("kitchen_items", schema=schema)
            assert not inspect(conn).has_table("kitchen_grocery_transfers", schema=schema)
            assert not any(c["name"] == "uq_grocery_lists_id_user" for c in inspect(conn).get_unique_constraints("grocery_lists", schema=schema))
            for name, rows in before.items():
                assert conn.execute(text(f'SELECT * FROM "{name}" ORDER BY id')).all() == rows
        conn.rollback()


def seed_baseline(conn):
    """Seed only pre-Kitchen tables, including a recipe URL preservation sentinel."""
    from app.models.recipe import Recipe
    w = SimpleNamespace(**{key: uuid4() for key in ("user", "food", "week", "grocery_list", "source", "destination")})
    conn.execute(insert(User).values(id=w.user, email=f"baseline-{w.user}@example.invalid", password_hash="test-placeholder"))
    conn.execute(insert(Food).values(id=w.food, name="Ingredient", category="vegetable"))
    conn.execute(insert(WeeklyMealPlan).values(id=w.week, user_id=w.user, start_date=date(2041, 1, 1), end_date=date(2041, 1, 7)))
    conn.execute(insert(GroceryList).values(id=w.grocery_list, user_id=w.user, weekly_plan_id=w.week))
    conn.execute(insert(GroceryListItem).values(id=w.source, grocery_list_id=w.grocery_list, food_id=w.food,
                 food_name_snapshot="Ingredient", quantity=250.5, unit="g", quantity_grams=250.5, checked=True))
    conn.execute(insert(Recipe).values(name="Existing recipe", servings=1, image_url="https://images.example.invalid/unchanged.png"))
    return w
