# My Kitchen — purchased Grocery transfers (Stage 3)

This extends existing Grocery with availability inventory transfers and read-only
purchase reconciliation. No stock balance, recipe recommendations, AI calls,
nutrition changes or image generation are introduced.

## Migration and retention

Apply the additive revision `20261207_0027` after `20261207_0026` in an approved
environment before using these endpoints. It adds purchase-name and destination
name/category snapshots. The Stage 1 migration is unchanged. Existing immutable
markers remain unchanged and return null for these newly added historical fields;
missing historical names are never invented. New inserts capture/verify exact
names and destination category using a schema-qualified PostgreSQL trigger.

Downgrade removes only the new trigger, constraints and three snapshot columns.
It preserves inventory, Grocery records and all existing marker identities and
quantity/unit data, while discarding these three display snapshots. Disable
transfer writers before any deliberate rollback. No live migration was executed.

Source grocery item IDs and destination Kitchen item IDs remain snapshots without
item foreign keys. Removing/regenerating a source item or deleting/clearing Kitchen
inventory retains markers. Grocery list DELETE remains a soft archive and retains
history. Physical parent-list or account deletion retains the existing Stage 1
cascade behavior; account deletion removes owned data.

## PUT /api/v1/grocery-lists/{grocery_list_id}/items/{item_id}/kitchen-transfer

Uses existing authentication. User/list/item ownership is derived and checked
server-side. The list must be active. No request can provide user IDs, source
keys, destination IDs, quantities or checked state.

Generated item request (body may also be absent or null):

```json
{}
```

Manual item with an explicit catalog mapping:

```json
{"resolved_food_id": "00000000-0000-4000-8000-000000000010"}
```

Without a mapping, a manual item creates/reuses a private normalized custom entry.
Names never imply catalog identity. Explicit catalog food must exist or return
404 `FOOD_NOT_FOUND`. Generated items always use their own catalog food; a
conflicting supplied mapping returns 422 `INVALID_KITCHEN_TRANSFER`.

On the first successful transfer the transaction marks the source checked,
creates or reactivates the corresponding Kitchen entry, captures purchase and
destination snapshots, and inserts one stable marker. Existing Kitchen names and
categories remain unchanged. In particular, an existing custom entry with the
same normalized identity is reused even if its category differs from the Grocery
category; the destination snapshot records its actual category.

HTTP **200**, `Cache-Control: no-store`:

```json
{
  "grocery_list_id": "00000000-0000-4000-8000-000000000001",
  "source_grocery_item_id": "00000000-0000-4000-8000-000000000002",
  "kitchen_item_id": "00000000-0000-4000-8000-000000000003",
  "status": "transferred",
  "kitchen_item_created": true,
  "checked": true
}
```

`kitchen_item_created` describes this request, not a cumulative count. A first
transfer that reuses/reactivates an entry returns false. All purchases are
availability changes, not quantity increments.

## Stable duplicate semantics

The database unique key is `(user_id, grocery_list_id, source_key)`:

- Generated identity: `food:<food_id>`. It survives generated row replacement.
- Manual identity: `manual:<original_item_id>`, including explicitly resolved
  manual entries. Different manual rows remain distinct purchases.

A repeat with a current owned item returns 200 `already_transferred`, the original
destination ID snapshot, `kitchen_item_created: false`, and `checked: true`.
It may check the source again, but never recreates, reactivates or changes Kitchen
inventory and never updates the original marker. The destination snapshot ID may
no longer exist after inventory removal. Clients must fetch current inventory
rather than reconstructing it from this ID.

Unchecking only changes Grocery checked state. Rechecking through legacy PATCH
has no automatic transfer side effect. Regeneration preserves checked state by
catalog ID and never transfers anything itself. Changed source quantities and
names do not rewrite an earlier purchase snapshot.

On a repeated manual transfer:

- Omitted `resolved_food_id` means reuse the recorded mapping.
- An explicit different UUID, or explicit null replacing a recorded catalog
  mapping, returns 409 `KITCHEN_TRANSFER_MAPPING_CONFLICT` without any changes.

An old source item ID deleted by regeneration/removal returns the existing 404
`GROCERY_LIST_ITEM_NOT_FOUND`; it is never guessed to mean a replacement row.
Refresh the Grocery list to get current IDs and use reconciliation to inspect the
old purchase. A replacement generated row with the same food identity returns
`already_transferred` when a marker exists. Clearing inventory does not reset it.

## GET /api/v1/grocery-lists/{grocery_list_id}/kitchen-transfers

Owned active or archived list only; unknown and foreign lists use the same 404
`GROCERY_LIST_NOT_FOUND`. This endpoint never writes markers or inventory.
Query: `limit` defaults to 20, range 1–100; `offset` defaults to 0, range 0–10000.
Order: `transferred_at`, then UUID. Count/page share one statement snapshot.

HTTP **200**, `Cache-Control: no-store`:

```json
{
  "items": [
    {
      "id": "00000000-0000-4000-8000-000000000004",
      "grocery_list_id": "00000000-0000-4000-8000-000000000001",
      "source_key": "food:00000000-0000-4000-8000-000000000010",
      "source_grocery_item_id": "00000000-0000-4000-8000-000000000002",
      "kitchen_item_id": "00000000-0000-4000-8000-000000000003",
      "resolved_food_id": "00000000-0000-4000-8000-000000000010",
      "purchased_name_snapshot": "Purchased ingredient",
      "destination_name_snapshot": "Catalog ingredient",
      "destination_category_snapshot": "produce",
      "purchased_quantity": 250.5,
      "purchased_unit": "g",
      "purchased_quantity_grams": 250.5,
      "transferred_at": "2026-12-07T12:00:00Z"
    }
  ],
  "total": 1,
  "limit": 20,
  "offset": 0
}
```

An empty reconciliation result is not proof that an in-flight transfer cannot
commit later. It reflects the database snapshot when read. Never automatically
replay a mutation after a timeout or lost response.

## Lock order and transaction boundaries

All cooperating writers use real PostgreSQL locks, in this order:

1. Authenticated User row (`FOR UPDATE`), shared with Stage 2 Inventory CRUD.
2. Owned GroceryList row (`FOR UPDATE`), where applicable.
3. Source GroceryListItem (`FOR UPDATE`); regeneration locks item rows by UUID.
4. Existing marker (`FOR UPDATE`), then catalog metadata (`FOR SHARE`) and Kitchen
   inventory as needed. A transaction never acquires another user's lock.

The shared User lock serializes same-user writes across processes. Transfer,
check/uncheck/quantity edits, manual add, item removal, regeneration, archive and
Grocery creation participate. Kitchen clear/delete/toggle/add use the same root
lock. PostgreSQL unique indexes remain the final duplicate protection.

The single commit atomically includes checked state, Kitchen availability and the
marker. Failure rolls back all three. The non-committing inventory helper is
shared with Stage 2, avoiding nested commits. No solver, external API call, image
generation, process-local lock or automatic retry is used.

Lock timeout is 2 seconds; statement timeout is 5 seconds, transaction-local.
Contention/cancellation returns 503 `GROCERY_LIST_BUSY` with `Retry-After: 1` (or
the existing `KITCHEN_BUSY` for Kitchen endpoints). Other Grocery database failures
retain 500 `GROCERY_LIST_SAVE_FAILED`. Read failures return sanitized 503
`GROCERY_LIST_UNAVAILABLE`. Existing 401 authentication, 404 ownership and 409
`GROCERY_LIST_ARCHIVED` behavior is preserved. Invalid bodies use the existing
422 `VALIDATION_ERROR` structure; invalid source purchase data returns 422
`INVALID_KITCHEN_TRANSFER`. No raw SQL/driver details are exposed.

Concurrent actions are serialized by database acquisition order, not browser
click timestamps. For example, a later serialized uncheck can leave checked=false
while retaining a valid purchase and inventory. An archive/deletion/regeneration
that wins first can cause a delayed transfer to return its normal conflict/404.
Already-committed effects are not undone. Callers inspect current Grocery,
Kitchen and reconciliation state after uncertain outcomes.

Rollout must migrate first and deploy/drain all old Grocery/Kitchen writers before
enabling transfers in the UI. Mixed backend versions whose legacy writers do not
take these locks cannot provide the complete coordination guarantee. Reconcile
the isolated migration chain with other unfinished work only during an explicitly
approved integration; no such integration or deployment is part of Stage 3.

## Validation and scope

Use the existing safety-marker-verified disposable PostgreSQL runner; never
implicit environment-file database settings:

```sh
python -I -B tests/run_kitchen_stage1.py --offline
python -I -B tests/run_kitchen_stage1.py --manifest /absolute/path/to/disposable-manifest.json --regressions
```

Tests run both race orderings using independent HTTP/database workers and observe
the blocked PostgreSQL backend through `pg_stat_activity` before allowing the
first commit. They cover regeneration, uncheck, source removal, archive, Kitchen
clear/removal, duplicate requests, rollback and retained audit records.

Stage 4 recipe matching and account-export inclusion remain separate work. This
feature does not enroll or depend on unfinished Browser Session/Planning protocols.
