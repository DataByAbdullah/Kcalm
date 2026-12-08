import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import delete, event, insert, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.database import engine
from app.core.security import create_access_token
from app.main import app
from app.models.food import Food
from app.models.grocery import GroceryList, GroceryListItem
from app.models.kitchen import KitchenGroceryTransfer, KitchenItem
from app.models.user import User
from tests.kitchen.test_database import require_explicit_disposable_postgresql, seed, transfer_values


def request(method, path="", *, token=None, body=None):
    async def send():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            return await client.request(method, "/api/v1/kitchen/items" + path,
                                        headers={"Authorization": f"Bearer {token}"} if token else {},
                                        **({"json": body} if body is not None else {}))
    return asyncio.run(send())


@pytest.fixture
def inventory():
    with engine.begin() as conn:
        w = seed(conn)
        conn.execute(delete(KitchenItem).where(KitchenItem.user_id.in_([w.user, w.other_user])))
        conn.execute(update(Food).where(Food.id == w.food).values(name="Garden carrot", category="vegetable"))
        conn.execute(update(Food).where(Food.id == w.other_food).values(name="Other ingredient", category="fat"))
    w.token = create_access_token(w.user)
    w.other_token = create_access_token(w.other_user)
    try:
        yield w
    finally:
        with engine.begin() as conn:
            conn.execute(delete(User).where(User.id.in_([w.user, w.other_user])))
            conn.execute(delete(Food).where(Food.id.in_([w.food, w.other_food])))


def add(w, body, *, other=False):
    response = request("POST", token=w.other_token if other else w.token, body=body)
    assert response.status_code in {200, 201}, response.text
    return response


def test_catalog_creation_uses_authoritative_metadata(inventory):
    w = inventory
    response = add(w, {"food_id": str(w.food)})
    assert response.status_code == 201
    item = response.json()
    assert item["name"] == "Garden carrot" and item["category"] == "produce" and item["available"] is True
    assert item["food_id"] == str(w.food) and item["created_at"] and item["updated_at"]
    assert set(item) == {"id", "food_id", "name", "category", "available", "created_at", "updated_at"}
    assert response.headers["cache-control"] == "no-store"
    for body in ({"food_id": str(w.food), "name": "Wrong"}, {"food_id": str(w.food), "category": "dairy"}):
        assert request("POST", token=w.token, body=body).status_code == 422


@pytest.mark.parametrize(("category", "expected"), [
    ("vegetable", "produce"), ("fruit", "produce"), ("starchy_vegetable", "produce"),
    ("grain", "grains"), ("grains", "grains"), ("protein", "meat_seafood"), ("dairy", "dairy"),
    ("fat", "pantry"), ("pantry", "pantry"), ("frozen", "frozen"), ("unknown", "other"),
])
def test_catalog_category_mapping(inventory, category, expected):
    w = inventory
    with engine.begin() as conn:
        conn.execute(update(Food).where(Food.id == w.food).values(category=category))
    assert add(w, {"food_id": str(w.food)}).json()["category"] == expected


def test_custom_creation_normalization_and_no_inferred_catalog_identity(inventory):
    w = inventory
    item = add(w, {"name": " \tGARDEN\n carrot ", "category": "produce"}).json()
    assert item["name"] == "GARDEN carrot" and item["food_id"] is None
    duplicate = add(w, {"name": "garden   CARROT", "category": "produce"})
    assert duplicate.status_code == 200 and duplicate.json() == item
    with engine.connect() as conn:
        assert conn.scalar(select(KitchenItem.custom_name_key).where(KitchenItem.id == item["id"])) == "garden carrot"
    catalog = add(w, {"food_id": str(w.food)}).json()
    assert item["id"] != catalog["id"]


def test_duplicate_does_not_reactivate_or_edit_existing_item(inventory):
    w = inventory
    for body in ({"food_id": str(w.food)}, {"name": "Custom", "category": "other"}):
        item = add(w, body).json()
        response = request("PATCH", "/" + item["id"], token=w.token, body={"available": False})
        assert response.status_code == 200 and response.json()["available"] is False
        duplicate = add(w, body)
        assert duplicate.status_code == 200 and duplicate.json() == response.json()
    conflict = request("POST", token=w.token, body={"name": "custom", "category": "produce"})
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "KITCHEN_ITEM_CONFLICT"


@pytest.mark.parametrize("body", [{"food_id": "not-a-uuid"}, {"name": ""}, {"name": "\t\n "},
                                   {"name": "x" * 256}, {"name": "Custom", "category": "invalid"},
                                   {"name": "Custom", "user_id": str(uuid4())}, {}])
def test_invalid_create_returns_structured_validation_error(inventory, body):
    response = request("POST", token=inventory.token, body=body)
    assert response.status_code == 422 and response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert request("GET", token=inventory.token).json()["total"] == 0


def test_missing_catalog_food_returns_existing_food_error(inventory):
    response = request("POST", token=inventory.token, body={"food_id": str(uuid4())})
    assert response.status_code == 404 and response.json()["error"]["code"] == "FOOD_NOT_FOUND"


def test_search_category_availability_and_pagination(inventory):
    w = inventory
    carrot = add(w, {"food_id": str(w.food)}).json()
    rice = add(w, {"name": "Rice", "category": "grains"}).json()
    add(w, {"name": "Apple", "category": "produce"})
    add(w, {"name": "Other user's food"}, other=True)
    request("PATCH", "/" + rice["id"], token=w.token, body={"available": False})
    body = request("GET", token=w.token).json()
    assert [i["name"] for i in body["items"]] == ["Apple", "Garden carrot", "Rice"]
    assert body["total"] == 3 and body["limit"] == 20 and body["offset"] == 0
    assert request("GET", "?search=CARr", token=w.token).json()["items"][0]["id"] == carrot["id"]
    assert request("GET", "?category=produce", token=w.token).json()["total"] == 2
    assert request("GET", "?available=false", token=w.token).json()["items"][0]["id"] == rice["id"]
    assert request("GET", "?available=true", token=w.token).json()["total"] == 2
    page = request("GET", "?limit=1&offset=1", token=w.token).json()
    assert page["total"] == 3 and page["items"][0]["id"] == carrot["id"] and len(page["items"]) == 1
    empty_page = request("GET", "?limit=1&offset=100", token=w.token).json()
    assert empty_page["items"] == [] and empty_page["total"] == 3
    assert request("GET", "?search=unmatched", token=w.token).json()["total"] == 0


def test_search_treats_wildcards_literally_and_order_ties_are_stable(inventory):
    w = inventory
    literal = add(w, {"name": "100%_food"}).json()
    add(w, {"name": "100XXfood"})
    assert request("GET", "?search=%25_", token=w.token).json()["items"] == [literal]
    add(w, {"name": "Garden carrot", "category": "produce"})
    add(w, {"food_id": str(w.food)})
    results = [request("GET", "?search=Garden", token=w.token).json() for _ in range(2)]
    ids = [i["id"] for i in results[0]["items"]]
    assert len(ids) == 2 and ids == sorted(ids) and results[0] == results[1]


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "offset=-1", "offset=10001", "category=vegetable",
                                    "available=unknown", "search=" + "x" * 129])
def test_invalid_filters_are_rejected(inventory, query):
    response = request("GET", "?" + query, token=inventory.token)
    assert response.status_code == 422 and response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_toggle_and_idempotent_delete(inventory):
    w = inventory
    item = add(w, {"name": "Ingredient"}).json()
    for available in (False, True):
        changed = request("PATCH", "/" + item["id"], token=w.token, body={"available": available})
        assert changed.status_code == 200 and changed.json()["available"] is available
        assert request("GET", token=w.token).json()["total"] == 1
    for _ in range(2):
        deleted = request("DELETE", "/" + item["id"], token=w.token)
        assert deleted.status_code == 204 and deleted.content == b""
    assert request("DELETE", "/" + str(uuid4()), token=w.token).status_code == 204
    assert request("GET", token=w.token).json()["total"] == 0


@pytest.mark.parametrize("body", [{}, {"available": None}, {"available": "false"}, {"available": 1},
                                   {"available": True, "user_id": str(uuid4())}])
def test_invalid_patch_cannot_modify_inventory(inventory, body):
    item = add(inventory, {"name": "Ingredient"}).json()
    response = request("PATCH", "/" + item["id"], token=inventory.token, body=body)
    assert response.status_code == 422
    assert request("GET", token=inventory.token).json()["items"] == [item]


def test_cross_user_isolation_for_all_operations(inventory):
    w = inventory
    own = add(w, {"food_id": str(w.food)}).json()
    other = add(w, {"food_id": str(w.food)}, other=True).json()
    assert own["id"] != other["id"]
    assert request("GET", token=w.other_token).json()["items"] == [other]
    assert request("GET", "?user_id=" + str(w.user), token=w.other_token).json()["items"] == [other]
    for item_id in (own["id"], str(uuid4())):
        response = request("PATCH", "/" + item_id, token=w.other_token, body={"available": False})
        assert response.status_code == 404 and response.json()["error"]["code"] == "KITCHEN_ITEM_NOT_FOUND"
        assert request("DELETE", "/" + item_id, token=w.other_token).status_code == 204
    assert request("GET", token=w.token).json()["items"] == [own]
    assert request("DELETE", token=w.other_token).status_code == 204
    assert request("GET", token=w.token).json()["items"] == [own]
    assert request("GET", token=w.other_token).json()["total"] == 0


@pytest.mark.parametrize(("method", "path", "body"), [
    ("GET", "", None), ("POST", "", {"name": "Ingredient"}),
    ("PATCH", "/" + str(uuid4()), {"available": False}),
    ("DELETE", "/" + str(uuid4()), None), ("DELETE", "", None),
])
def test_all_endpoints_require_authentication(method, path, body):
    assert request(method, path, body=body).status_code == 401


@pytest.mark.parametrize("kind", ["catalog", "custom"])
def test_concurrent_duplicate_http_requests(inventory, kind):
    w = inventory
    barrier = Barrier(3)
    bodies = [{"food_id": str(w.food)}] * 2 if kind == "catalog" else [
        {"name": "Concurrent  ingredient"}, {"name": "CONCURRENT\tingredient"},
    ]
    def send(body):
        barrier.wait(timeout=5)
        return request("POST", token=w.token, body=body)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(send, body) for body in bodies]
        barrier.wait(timeout=5)
        responses = [future.result(timeout=10) for future in futures]
    assert sorted(r.status_code for r in responses) == [200, 201]
    assert responses[0].json()["id"] == responses[1].json()["id"]
    assert request("GET", token=w.token).json()["total"] == 1


@pytest.mark.parametrize("action", ["single", "clear"])
def test_delete_retains_transfer_markers_and_grocery_records(inventory, action):
    w = inventory
    item = add(w, {"food_id": str(w.food)}).json()
    other_item = add(w, {"name": "Other user's ingredient"}, other=True).json()
    with engine.begin() as conn:
        values = transfer_values(w, destination_kitchen_item_id=item["id"])
        conn.execute(insert(KitchenGroceryTransfer).values(values))
        before = conn.execute(select(KitchenGroceryTransfer).where(KitchenGroceryTransfer.id == values["id"])).one()
    response = request("DELETE", "/" + item["id"] if action == "single" else "", token=w.token)
    assert response.status_code == 204
    with engine.connect() as conn:
        assert conn.execute(select(KitchenGroceryTransfer).where(KitchenGroceryTransfer.id == values["id"])).one() == before
        assert conn.scalar(select(GroceryList.id).where(GroceryList.id == w.grocery_list)) == w.grocery_list
        assert conn.scalar(select(GroceryListItem.id).where(GroceryListItem.id == w.source)) == w.source
    assert request("GET", token=w.other_token).json()["items"] == [other_item]
    assert request("GET", token=w.token).json()["total"] == 0


@pytest.mark.parametrize("action", ["create", "patch", "delete", "clear"])
def test_transaction_failure_rolls_back_and_sanitizes_errors(inventory, action):
    item = add(inventory, {"name": "Existing ingredient"}).json()
    method, path, body = {
        "create": ("POST", "", {"name": "Rolled back"}),
        "patch": ("PATCH", "/" + item["id"], {"available": False}),
        "delete": ("DELETE", "/" + item["id"], None),
        "clear": ("DELETE", "", None),
    }[action]
    def fail_commit(session):
        raise OperationalError("private SQL text", {}, RuntimeError("must-not-be-exposed"))
    event.listen(Session, "before_commit", fail_commit)
    try:
        response = request(method, path, token=inventory.token, body=body)
    finally:
        event.remove(Session, "before_commit", fail_commit)
    assert response.status_code == 503 and response.json()["error"]["code"] == "KITCHEN_UNAVAILABLE"
    assert "private SQL" not in response.text and "must-not-be-exposed" not in response.text
    assert request("GET", token=inventory.token).json()["items"] == [item]


def test_user_lock_contention_is_bounded_and_retry_after_is_preserved(inventory):
    w = inventory
    with engine.connect() as conn, conn.begin():
        conn.execute(select(User.id).where(User.id == w.user).with_for_update())
        response = request("POST", token=w.token, body={"name": "Blocked"})
        assert response.status_code == 503 and response.headers["retry-after"] == "1"
        assert response.json()["error"]["code"] == "KITCHEN_BUSY"
    assert request("GET", token=w.token).json()["total"] == 0
