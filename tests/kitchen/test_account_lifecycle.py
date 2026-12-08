"""Real account APIs: owned Kitchen exports, retained history and deletion cascades."""
import asyncio
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import delete, event, func, insert, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.database import Base, engine
from app.core.security import create_access_token, create_refresh_token
from app.main import app
from app.models.food import Food
from app.models.grocery import GroceryListItem
from app.models.kitchen import KitchenGroceryTransfer, KitchenItem
from app.models.recipe import Recipe
from app.models.user import User
from tests.kitchen.test_database import require_explicit_disposable_postgresql, seed


def api(w, method, path, *, other=False, authenticated=True, body=None):
    async def send():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            return await client.request(method, "/api/v1" + path,
                headers={"Authorization": "Bearer " + (w.other_token if other else w.token)} if authenticated else {},
                **({"json": body} if body is not None else {}))
    return asyncio.run(send())


@pytest.fixture
def household():
    with engine.begin() as conn:
        w = seed(conn)
        # The low-level schema fixture deliberately uses .invalid addresses.
        # Account API responses validate EmailStr, just like registered users.
        for user_id in [w.user, w.other_user]:
            conn.execute(update(User).where(User.id == user_id).values(email=f"kitchen-lifecycle-{user_id}@example.com"))
        w.recipe = uuid4()
        conn.execute(insert(Recipe).values(id=w.recipe, name="Shared lifecycle catalog fixture", servings=1))
    w.token, w.other_token = create_access_token(w.user), create_access_token(w.other_user)
    try:
        for other, list_id, item_ids in [(False, w.grocery_list, [w.source, w.manual_source]),
                                          (True, w.other_list, [w.other_source])]:
            for item_id in item_ids:
                response = api(w, "PUT", f"/grocery-lists/{list_id}/items/{item_id}/kitchen-transfer", other=other)
                assert response.status_code == 200, response.text
        yield w
    finally:
        with engine.begin() as conn:
            conn.execute(delete(User).where(User.id.in_([w.user, w.other_user])))
            conn.execute(delete(Recipe).where(Recipe.id == w.recipe))
            conn.execute(delete(Food).where(Food.id.in_([w.food, w.other_food])))


def exported(w, *, other=False, suffix=""):
    response = api(w, "GET", "/users/me/export" + suffix, other=other)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert 'attachment; filename="kcalm-data.json"' == response.headers["content-disposition"]
    return response.json()


def test_export_includes_full_owned_inventory_and_purchase_snapshots(household):
    w = household
    assert api(w, "PATCH", f"/kitchen/items/{w.destination}", body={"available": False}).status_code == 200
    result = exported(w)
    assert set(result) == {"schema_version", "exported_at", "user", "records"}
    assert result["schema_version"] == "1.0" and result["user"]["id"] == str(w.user)
    items = result["records"]["kitchen_items"]
    markers = result["records"]["kitchen_grocery_transfers"]
    assert len(items) == 2 and len(markers) == 2
    assert all(set(row) == set(KitchenItem.__table__.c.keys()) for row in items)
    assert all(set(row) == set(KitchenGroceryTransfer.__table__.c.keys()) for row in markers)
    assert all(row["user_id"] == str(w.user) for row in items + markers)
    catalog = next(row for row in items if row["food_id"] is not None)
    custom = next(row for row in items if row["food_id"] is None)
    assert catalog["available"] is False and catalog["name_snapshot"] == "Catalog ingredient"
    assert custom["custom_name_key"] == "custom ingredient" and custom["category"] == "other"
    manual = next(row for row in markers if row["source_key"].startswith("manual:"))
    assert manual["original_grocery_item_id"] == str(w.manual_source)
    assert manual["resolved_food_id"] is None and manual["destination_kitchen_item_id"] == str(w.custom_destination)
    assert manual["purchased_name_snapshot"] == manual["destination_name_snapshot"] == "Custom Ingredient"
    assert manual["destination_category_snapshot"] == "other"
    assert manual["purchased_quantity"] == 2 and manual["purchased_unit"] == "bottle"
    assert manual["purchased_quantity_grams"] is None and manual["transferred_at"]
    for row in items + markers:
        assert row["id"] and row["created_at"] and row["updated_at"]
    for secret in ["password_hash", "token_version", "access_token", "refresh_token", "password_reset_jobs"]:
        assert secret not in str(result)
    for foreign_id in [w.other_user, w.other_list, w.other_destination, w.other_source]:
        assert str(foreign_id) not in str(result)


def test_export_owner_cannot_be_overridden_and_is_read_only(household):
    w = household
    statements = []
    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.lstrip().split()[0].upper())
    event.listen(engine, "before_cursor_execute", capture)
    try:
        result = exported(w, other=True, suffix="?user_id=" + str(w.user))
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert not {"INSERT", "UPDATE", "DELETE"}.intersection(statements)
    assert result["user"]["id"] == str(w.other_user)
    assert all(row["user_id"] == str(w.other_user) for table in ["kitchen_items", "kitchen_grocery_transfers"]
               for row in result["records"][table])
    assert len(result["records"]["kitchen_items"]) == 1
    assert len(result["records"]["kitchen_grocery_transfers"]) == 1
    assert str(w.grocery_list) not in str(result)


def test_export_retains_history_after_inventory_source_removal_and_list_archive(household):
    w = household
    before = exported(w)["records"]["kitchen_grocery_transfers"]
    assert api(w, "DELETE", "/kitchen/items").status_code == 204
    for item_id in [w.source, w.manual_source]:
        assert api(w, "DELETE", f"/grocery-lists/{w.grocery_list}/items/{item_id}").status_code == 204
    assert api(w, "DELETE", f"/grocery-lists/{w.grocery_list}").status_code == 204
    result = exported(w)
    assert result["records"]["kitchen_items"] == []
    assert result["records"]["grocery_list_items"] == []
    assert result["records"]["grocery_lists"][0]["status"] == "archived"
    assert result["records"]["kitchen_grocery_transfers"] == before


def test_new_account_has_empty_kitchen_export(household):
    w = household
    user_id = uuid4()
    with engine.begin() as conn:
        conn.execute(insert(User).values(id=user_id, email=f"empty-kitchen-{user_id}@example.com",
                                         password_hash="isolated-test-placeholder"))
    old_token = w.token
    w.token = create_access_token(user_id)
    try:
        records = exported(w)["records"]
        assert records["kitchen_items"] == [] and records["kitchen_grocery_transfers"] == []
    finally:
        w.token = old_token
        with engine.begin() as conn:
            conn.execute(delete(User).where(User.id == user_id))


def test_delete_account_cascades_owned_kitchen_and_history_only(household):
    w = household
    other_before = exported(w, other=True)
    refresh = create_refresh_token(w.user)
    assert api(w, "DELETE", "/users/me").status_code == 204
    assert api(w, "GET", "/auth/me").status_code == 401
    assert api(w, "POST", "/auth/refresh", body={"refresh_token": refresh}).status_code == 401
    assert api(w, "GET", "/users/me/export").status_code == 401
    assert api(w, "GET", "/kitchen/items").status_code == 401
    with engine.connect() as conn:
        assert conn.scalar(select(User.id).where(User.id == w.user)) is None
        for table in Base.metadata.tables.values():
            if "user_id" in table.c:
                assert conn.scalar(select(func.count()).select_from(table).where(table.c.user_id == w.user)) == 0
        assert conn.scalar(select(GroceryListItem.id).where(GroceryListItem.id == w.source)) is None
        assert conn.scalar(select(Recipe.id).where(Recipe.id == w.recipe)) == w.recipe
        assert conn.scalar(select(Food.id).where(Food.id == w.food)) == w.food
    other_after = exported(w, other=True)
    assert other_after["user"] == other_before["user"]
    assert other_after["records"] == other_before["records"]


def test_deletion_does_not_accept_target_owner_from_request(household):
    w = household
    before = exported(w)["records"]
    assert api(w, "DELETE", "/users/me?user_id=" + str(w.user), other=True).status_code == 204
    assert exported(w)["records"] == before


def test_account_delete_failure_rolls_back_kitchen_and_history(household):
    w = household
    before = exported(w)["records"]
    def fail_commit(session):
        raise SQLAlchemyError("private database failure")
    event.listen(Session, "before_commit", fail_commit)
    try:
        response = api(w, "DELETE", "/users/me")
    finally:
        event.remove(Session, "before_commit", fail_commit)
    assert response.status_code == 500 and response.json()["error"]["code"] == "ACCOUNT_DELETE_FAILED"
    assert "private database" not in response.text
    assert exported(w)["records"] == before


@pytest.mark.parametrize("method,path", [("GET", "/users/me/export"), ("DELETE", "/users/me")])
def test_lifecycle_endpoints_require_authentication(household, method, path):
    before = exported(household)["records"]
    assert api(household, method, path, authenticated=False).status_code == 401
    assert exported(household)["records"] == before
