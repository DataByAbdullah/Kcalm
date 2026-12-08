import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier, Event
from time import monotonic, sleep
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import delete, event, func, insert, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.database import engine
from app.core.security import create_access_token
from app.main import app
from app.models.food import Food
from app.models.grocery import GroceryList, GroceryListItem
from app.models.kitchen import KitchenGroceryTransfer, KitchenItem
from app.models.meal_plan import MealPlan, MealPlanItem, MealPlanItemIngredientSnapshot
from app.models.recipe import Recipe
from app.models.user import User
from tests.kitchen.test_database import require_explicit_disposable_postgresql, seed


def api(w, method, suffix="", *, body=None, other=False, kitchen=False, token=True):
    path = ("/api/v1/kitchen/items" if kitchen else f"/api/v1/grocery-lists/{w.grocery_list}") + suffix
    async def send():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            return await client.request(method, path,
                headers={"Authorization": "Bearer " + (w.other_token if other else w.token)} if token else {},
                **({"json": body} if body is not None else {}))
    return asyncio.run(send())


def transfer(w, *, item=None, body=None, other=False, token=True):
    return api(w, "PUT", f"/items/{item or w.source}/kitchen-transfer", body=body, other=other, token=token)


def history(w, query="", *, other=False, token=True):
    return api(w, "GET", "/kitchen-transfers" + query, other=other, token=token)


def current_source(w):
    with engine.connect() as conn:
        return conn.scalar(select(GroceryListItem.id).where(
            GroceryListItem.grocery_list_id == w.grocery_list, GroceryListItem.manually_added.is_(False)))


def counts(w):
    with engine.connect() as conn:
        return (conn.scalar(select(func.count()).select_from(KitchenItem).where(KitchenItem.user_id == w.user)),
                conn.scalar(select(func.count()).select_from(KitchenGroceryTransfer).where(KitchenGroceryTransfer.user_id == w.user)))


@pytest.fixture
def purchases():
    with engine.begin() as conn:
        w = seed(conn)
        conn.execute(delete(KitchenItem).where(KitchenItem.user_id.in_([w.user, w.other_user])))
        conn.execute(update(GroceryListItem).where(GroceryListItem.id == w.source).values(food_name_snapshot="Purchased ingredient"))
        w.recipe, w.plan, w.meal = uuid4(), uuid4(), uuid4()
        conn.execute(insert(Recipe).values(id=w.recipe, name="Fixture recipe", servings=1))
        conn.execute(insert(MealPlan).values(id=w.plan, user_id=w.user, weekly_plan_id=w.week,
            plan_date=date(2040, 1, 1), solver_status="feasible", calorie_target=2000, protein_target=100,
            carbohydrate_target=200, fat_target=50, within_preferred_tolerance=True,
            solve_time_seconds=0, candidate_count=1))
        conn.execute(insert(MealPlanItem).values(id=w.meal, meal_plan_id=w.plan, recipe_id=w.recipe,
            recipe_name_snapshot="Fixture recipe", meal_type="breakfast", servings=1, position=1))
        conn.execute(insert(MealPlanItemIngredientSnapshot).values(meal_plan_item_id=w.meal, food_id=w.food,
            food_name_snapshot="Purchased ingredient", quantity_grams=250.5))
    w.token, w.other_token = create_access_token(w.user), create_access_token(w.other_user)
    try:
        yield w
    finally:
        with engine.begin() as conn:
            conn.execute(delete(User).where(User.id.in_([w.user, w.other_user])))
            conn.execute(delete(Recipe).where(Recipe.id == w.recipe))
            conn.execute(delete(Food).where(Food.id.in_([w.food, w.other_food])))


def test_generated_transfer_and_read_only_audit(purchases):
    w = purchases
    response = transfer(w)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    result = response.json()
    assert result == dict(grocery_list_id=str(w.grocery_list), source_grocery_item_id=str(w.source),
        kitchen_item_id=result["kitchen_item_id"], status="transferred", kitchen_item_created=True, checked=True)
    audit = history(w)
    assert audit.status_code == 200 and audit.headers["cache-control"] == "no-store"
    row = audit.json()["items"][0]
    assert row["source_key"] == f"food:{w.food}" and row["resolved_food_id"] == str(w.food)
    assert row["purchased_name_snapshot"] == "Purchased ingredient"
    assert row["destination_name_snapshot"] == "Catalog ingredient"
    assert row["destination_category_snapshot"] == "produce"
    assert row["purchased_quantity"] == 250.5 and row["purchased_unit"] == "g"
    assert row["transferred_at"] and row["kitchen_item_id"] == result["kitchen_item_id"]
    assert "user_id" not in row and counts(w) == (1, 1)
    assert history(w).json() == audit.json()


@pytest.mark.parametrize("resolved", [False, True])
def test_manual_transfer_with_optional_explicit_catalog_mapping(purchases, resolved):
    w = purchases
    response = transfer(w, item=w.manual_source, body={"resolved_food_id": str(w.food)} if resolved else {})
    assert response.status_code == 200
    row = history(w).json()["items"][0]
    assert row["source_key"] == f"manual:{w.manual_source}"
    assert row["resolved_food_id"] == (str(w.food) if resolved else None)
    assert row["purchased_name_snapshot"] == "Custom Ingredient" and row["purchased_quantity"] == 2
    assert row["purchased_unit"] == "bottle" and row["purchased_quantity_grams"] is None
    with engine.connect() as conn:
        assert conn.scalar(select(KitchenItem.food_id).where(KitchenItem.id == response.json()["kitchen_item_id"])) == (w.food if resolved else None)


def test_first_purchase_reactivates_existing_inventory_but_duplicate_does_not(purchases):
    w = purchases
    item = api(w, "POST", body={"food_id": str(w.food)}, kitchen=True).json()
    api(w, "PATCH", "/" + item["id"], body={"available": False}, kitchen=True)
    first = transfer(w)
    assert first.status_code == 200 and first.json()["kitchen_item_created"] is False
    assert api(w, "GET", kitchen=True).json()["items"][0]["available"] is True
    api(w, "PATCH", "/" + item["id"], body={"available": False}, kitchen=True)
    repeat = transfer(w)
    assert repeat.status_code == 200 and repeat.json()["status"] == "already_transferred"
    assert api(w, "GET", kitchen=True).json()["items"][0]["available"] is False
    assert counts(w) == (1, 1)


def test_repeated_check_uncheck_and_quantity_edit_preserve_marker(purchases):
    w = purchases
    assert transfer(w).status_code == 200
    before = history(w).json()
    response = api(w, "PATCH", f"/items/{w.source}", body={"checked": False, "quantity": 500})
    assert response.status_code == 200 and counts(w) == (1, 1)
    repeat = transfer(w)
    assert repeat.status_code == 200 and repeat.json()["status"] == "already_transferred" and repeat.json()["checked"] is True
    assert history(w).json() == before
    assert api(w, "PATCH", f"/items/{w.source}", body={"checked": True}).status_code == 200
    assert counts(w) == (1, 1)


@pytest.mark.parametrize("remove", ["clear", "delete"])
def test_clear_or_delete_never_resets_purchase_history(purchases, remove):
    w = purchases
    first = transfer(w).json()
    before = history(w).json()
    assert api(w, "DELETE", "/" + first["kitchen_item_id"] if remove == "delete" else "", kitchen=True).status_code == 204
    assert transfer(w).json()["status"] == "already_transferred"
    assert counts(w) == (0, 1) and history(w).json() == before


def test_regeneration_retains_identity_and_old_item_id_is_safe(purchases):
    w = purchases
    first = transfer(w).json()
    before = history(w).json()
    assert api(w, "POST", "/regenerate").status_code == 200
    replacement = current_source(w)
    assert replacement and replacement != w.source
    assert transfer(w).status_code == 404
    repeat = transfer(w, item=replacement)
    assert repeat.status_code == 200 and repeat.json()["status"] == "already_transferred"
    assert repeat.json()["kitchen_item_id"] == first["kitchen_item_id"]
    assert history(w).json() == before and counts(w) == (1, 1)


def test_removed_source_stays_auditable_and_archived_lists_are_readable(purchases):
    w = purchases
    transfer(w)
    before = history(w).json()
    assert api(w, "DELETE", f"/items/{w.source}").status_code == 204
    assert transfer(w).status_code == 404 and history(w).json() == before
    assert api(w, "DELETE").status_code == 204
    assert history(w).json() == before
    archived = transfer(w, item=w.manual_source)
    assert archived.status_code == 409 and archived.json()["error"]["code"] == "GROCERY_LIST_ARCHIVED"


def test_mapping_conflict_and_omitted_retry_mapping(purchases):
    w = purchases
    assert transfer(w, item=w.manual_source, body={"resolved_food_id": str(w.food)}).status_code == 200
    assert transfer(w, item=w.manual_source).json()["status"] == "already_transferred"
    for mapping in (None, str(w.other_food), str(uuid4())):
        response = transfer(w, item=w.manual_source, body={"resolved_food_id": mapping})
        assert response.status_code == 409 and response.json()["error"]["code"] == "KITCHEN_TRANSFER_MAPPING_CONFLICT"
    assert counts(w) == (1, 1)


def test_unresolved_manual_entry_is_never_matched_to_catalog_by_name(purchases):
    w = purchases
    with engine.begin() as conn:
        conn.execute(update(GroceryListItem).where(GroceryListItem.id == w.manual_source).values(food_name_snapshot="Catalog ingredient"))
    assert transfer(w, item=w.manual_source).status_code == 200
    assert history(w).json()["items"][0]["resolved_food_id"] is None


def test_invalid_catalog_mapping_and_missing_food_leave_no_effect(purchases):
    w = purchases
    assert transfer(w, body={"resolved_food_id": str(w.other_food)}).status_code == 422
    assert transfer(w, item=w.manual_source, body={"resolved_food_id": str(uuid4())}).status_code == 404
    assert counts(w) == (0, 0)
    with engine.connect() as conn:
        assert conn.scalar(select(GroceryListItem.checked).where(GroceryListItem.id == w.manual_source)) is False


@pytest.mark.parametrize("body", [{"resolved_food_id": "bad"}, {"user_id": str(uuid4())},
                                   {"resolved_food_id": str(uuid4()), "checked": True}, {"available": True}])
def test_request_validation_is_sanitized(purchases, body):
    response = transfer(purchases, body=body)
    assert response.status_code == 422 and response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert counts(purchases) == (0, 0)


def test_cross_user_and_missing_ownership_are_non_leaking(purchases):
    w = purchases
    assert transfer(w, other=True).status_code == 404
    assert history(w, other=True).json()["error"]["code"] == "GROCERY_LIST_NOT_FOUND"
    assert transfer(w, item=w.other_source).json()["error"]["code"] == "GROCERY_LIST_ITEM_NOT_FOUND"
    assert transfer(w, item=uuid4()).json()["error"]["code"] == "GROCERY_LIST_ITEM_NOT_FOUND"
    assert transfer(w, token=False).status_code == 401 and history(w, token=False).status_code == 401
    assert counts(w) == (0, 0)


def test_reconciliation_pagination_and_filters(purchases):
    w = purchases
    transfer(w)
    transfer(w, item=w.manual_source)
    page = history(w, "?limit=1&offset=1").json()
    assert page["total"] == 2 and len(page["items"]) == 1
    assert history(w, "?offset=100").json()["items"] == []
    for query in ("?limit=101", "?offset=-1", "?offset=10001"):
        assert history(w, query).status_code == 422


def test_simultaneous_duplicate_http_transfers(purchases):
    w = purchases
    barrier = Barrier(3)
    def send():
        barrier.wait(timeout=5)
        return transfer(w)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(send) for _ in range(2)]
        barrier.wait(timeout=5)
        replies = [future.result(timeout=10) for future in futures]
    assert all(reply.status_code == 200 for reply in replies)
    assert sorted(reply.json()["status"] for reply in replies) == ["already_transferred", "transferred"]
    assert len({reply.json()["kitchen_item_id"] for reply in replies}) == 1
    assert counts(w) == (1, 1)


@pytest.mark.parametrize("point", ["after_inventory", "after_marker", "commit"])
def test_partial_failure_rolls_back_all_purchase_effects(purchases, point):
    def fail_sql(conn, cursor, statement, parameters, context, executemany):
        if ((point == "after_inventory" and statement.startswith("INSERT INTO kitchen_items")) or
                (point == "after_marker" and statement.startswith("INSERT INTO kitchen_grocery_transfers"))):
            raise OperationalError("private SQL", {}, RuntimeError("hidden database diagnostic"))
    def fail_commit(session):
        raise OperationalError("private SQL", {}, RuntimeError("hidden database diagnostic"))
    target, name, hook = (Session, "before_commit", fail_commit) if point == "commit" else (engine, "after_cursor_execute", fail_sql)
    event.listen(target, name, hook)
    try:
        response = transfer(purchases)
    finally:
        event.remove(target, name, hook)
    assert response.status_code == 500 and response.json()["error"]["code"] == "GROCERY_LIST_SAVE_FAILED"
    assert "private SQL" not in response.text and "hidden database" not in response.text
    assert counts(purchases) == (0, 0)
    with engine.connect() as conn:
        assert conn.scalar(select(GroceryListItem.checked).where(GroceryListItem.id == purchases.source)) is False


def competing_action(w, action):
    if action == "regenerate": return api(w, "POST", "/regenerate")
    if action == "uncheck": return api(w, "PATCH", f"/items/{w.source}", body={"checked": False})
    if action == "delete_source": return api(w, "DELETE", f"/items/{w.source}")
    if action == "archive": return api(w, "DELETE")
    if action == "clear": return api(w, "DELETE", kitchen=True)
    if action == "delete_kitchen":
        return api(w, "DELETE", "/" + str(w.race_destination), kitchen=True)
    raise AssertionError(action)


@pytest.mark.parametrize("action", ["regenerate", "uncheck", "delete_source", "archive", "clear", "delete_kitchen"])
@pytest.mark.parametrize("first", ["transfer", "competitor"])
def test_actual_postgresql_races_serialize_before_any_side_effect(purchases, action, first):
    """Pause a real committed-intent transaction while another worker waits.

    Observe the second backend in pg_stat_activity waiting on a PostgreSQL lock;
    no mocked response, in-memory synchronization primitive or preflight check
    substitutes for the actual database lock/commit path.
    """
    w = purchases
    if action == "delete_kitchen":
        w.race_destination = api(w, "POST", body={"food_id": str(w.food)}, kitchen=True).json()["id"]
    held, release = Event(), Event()
    state = {"paused": False}
    def pause_owner(conn, cursor, statement, parameters, context, executemany):
        if "FOR UPDATE" in statement and "users.id" in statement and not state["paused"]:
            state["paused"] = True
            held.set()
            assert release.wait(5)
    event.listen(engine, "after_cursor_execute", pause_owner)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            one = pool.submit(transfer, w) if first == "transfer" else pool.submit(competing_action, w, action)
            assert held.wait(5)
            two = pool.submit(competing_action, w, action) if first == "transfer" else pool.submit(transfer, w)
            deadline, waiting = monotonic() + 1.5, False
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
                while monotonic() < deadline:
                    waiting = bool(observer.scalar(text("SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid() AND wait_event_type = 'Lock' AND query LIKE '%users.id%FOR UPDATE%')")))
                    if waiting: break
                    sleep(0.01)
            assert waiting, "Second independent backend did not reach the User lock"
            release.set()
            first_reply, second_reply = one.result(timeout=10), two.result(timeout=10)
    finally:
        release.set()
        event.remove(engine, "after_cursor_execute", pause_owner)
    purchase_reply = first_reply if first == "transfer" else second_reply
    competitor_reply = second_reply if first == "transfer" else first_reply
    assert competitor_reply.status_code in {200, 204}
    if first == "competitor" and action in {"regenerate", "delete_source", "archive"}:
        assert purchase_reply.status_code == (409 if action == "archive" else 404)
        assert counts(w)[1] == 0
        if action == "regenerate":
            assert transfer(w, item=current_source(w)).json()["status"] == "transferred"
    else:
        assert purchase_reply.status_code == 200 and counts(w)[1] == 1
        expected_inventory = 0 if first == "transfer" and action in {"clear", "delete_kitchen"} else 1
        assert counts(w)[0] == expected_inventory
    if first == "transfer" and action == "uncheck":
        with engine.connect() as conn:
            assert conn.scalar(select(GroceryListItem.checked).where(GroceryListItem.id == w.source)) is False
    if first == "transfer" and action in {"clear", "delete_kitchen", "regenerate"}:
        assert transfer(w, item=current_source(w)).json()["status"] == "already_transferred"
        if action in {"clear", "delete_kitchen"}: assert counts(w) == (0, 1)
