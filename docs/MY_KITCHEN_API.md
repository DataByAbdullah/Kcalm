# My Kitchen inventory API — Stage 2

My Kitchen extends Grocery. This stage adds authenticated availability inventory
CRUD only. It does not transfer purchases, deduct stock, match or generate recipes,
change nutrition policy, generate images, or alter existing Grocery endpoints.

## Prerequisites and authentication

The Stage 1 migration `20261207_0026` (parent `20261120_0025`) must be applied in
an approved environment before enabling these routes. This stage adds no migration
or indexes. It remains isolated from uncommitted Browser Session/Planning work.

All paths below use `/api/v1` and the existing authenticated `current_user`.
The stable baseline accepts `Authorization: Bearer <access-token>`. No ownership
fields are accepted in request bodies. Existing authentication errors are retained.
Successful inventory responses use `Cache-Control: no-store`.

## Item response

POST and PATCH return the same item structure:

```json
{
  "id": "00000000-0000-4000-8000-000000000001",
  "food_id": null,
  "name": "Brown rice",
  "category": "grains",
  "available": true,
  "created_at": "2026-12-07T12:00:00Z",
  "updated_at": "2026-12-07T12:00:00Z"
}
```

Catalog items have a non-null `food_id`; custom items have `null`. Internal owner
IDs, normalized name keys and transfer records are not included. There are no
inventory quantity fields. Names and categories are snapshots; catalog edits do
not silently rewrite an existing inventory entry.

## GET /kitchen/items

Query parameters:

| Parameter | Contract |
| --- | --- |
| `search` | Optional 1–128 character substring, case-insensitive. Leading/trailing whitespace is ignored; whitespace-only means no name filter. `%` and `_` are literal characters. |
| `category` | Optional canonical Grocery category listed below. |
| `available` | Optional boolean; omitted returns both available and unavailable entries. |
| `limit` | Default 20; 1–100. |
| `offset` | Default 0; 0–10000. |

Ordering is PostgreSQL `lower(name_snapshot)`, then UUID. Only owned items are
considered by search, filters and counts. Count and page use one database statement
and therefore the same snapshot. An offset beyond the final item returns an empty
page and the actual matching total.

```json
{
  "items": [],
  "total": 0,
  "limit": 20,
  "offset": 0
}
```

## POST /kitchen/items

Send exactly one of:

```json
{"food_id": "00000000-0000-4000-8000-000000000002"}
```

```json
{"name": "Brown rice", "category": "grains"}
```

Custom category defaults to `other`. Catalog requests cannot supply name or
category overrides; ambiguous, extra or invalid fields return 422. Catalog food
must exist or the response is 404 `FOOD_NOT_FOUND`.

Catalog names and mapped categories come from Food. Custom display names have
whitespace trimmed/collapsed by PostgreSQL. Their identity key is PostgreSQL
`lower(btrim(regexp_replace(name, '[[:space:]]+', ' ', 'g')))`, exactly matching
Stage 1; application/browser Unicode normalization is not substituted. Input is
limited to 255 characters and a normalized key must fit the same bound.

- New identity: **201**, initially `available: true`.
- Existing identical identity: **200**, return the existing item unchanged.
- **Re-adding an unavailable item leaves it unavailable. Use PATCH to reactivate.**
- For custom identity, case/whitespace differences do not create a new item.
  Reusing its normalized name with a different category returns **409
  `KITCHEN_ITEM_CONFLICT`**. Omitting category means `other`, including on repeats.
- The original display name and timestamps are preserved on a duplicate POST.
- A custom entry matching a catalog name remains custom; it can coexist with the
  catalog entry. No catalog identity or allergen/nutrition data is inferred.

## PATCH /kitchen/items/{item_id}

```json
{"available": false}
```

Only a real JSON boolean is accepted; empty bodies, null, strings, numbers and
additional fields return 422. Return **200** with the updated item. Unavailable
entries remain stored. Missing and foreign item IDs both return **404
`KITCHEN_ITEM_NOT_FOUND`** with the same message.

## DELETE /kitchen/items/{item_id}

Return **204**, empty body. Only an owned entry is removed. Repeating deletion,
using an unknown UUID or supplying another user's UUID returns the same 204;
the endpoint does not reveal whether that other entry exists. Malformed UUIDs
return 422. Grocery lists, source items and transfer markers are untouched.

## DELETE /kitchen/items

Return **204**, empty body. Clear only the current user's inventory. Calling it
on an empty inventory also returns 204. It does not delete other users' entries,
grocery lists/items or retained purchase markers.

## Categories

Custom values and GET filters accept only `produce`, `meat_seafood`, `dairy`,
`grains`, `pantry`, `frozen`, `other`.

Catalog entries reuse `grocery_service.category_for_food_category()`:

| Existing Food category | Kitchen/Grocery category |
| --- | --- |
| `vegetable`, `fruit`, `starchy_vegetable` | `produce` |
| `grain`, `grains` | `grains` |
| `protein` | `meat_seafood` |
| `dairy` | `dairy` |
| `fat`, `pantry` | `pantry` |
| `frozen` | `frozen` |
| Anything unrecognized or missing | `other` |

Mapping normalizes category case and whitespace using the existing mapper. These
are coarse Grocery groups, not dietary/allergen classifications. Supporting a
category does not promise that the current Food catalog contains ingredients in
that category. New UI category names are not automatically supported.

## Transactions and errors

All inventory mutations serialize on the authenticated user's database row, then
commit once. PostgreSQL partial unique indexes plus `ON CONFLICT DO NOTHING`
handle duplicate creation without aborting a successful duplicate request.
No in-memory locks or automatic mutation retries are used.

Transaction-local lock timeout is 2 seconds and statement timeout is 5 seconds.
Contention/cancellation returns **503 `KITCHEN_BUSY`**, with `Retry-After: 1`.
Other database failures return sanitized **503 `KITCHEN_UNAVAILABLE`**. A lost
commit response can be ambiguous: inspect inventory before deciding on another
mutation. In particular, never automatically replay clear/delete after a network
failure because new entries may have been added meanwhile.

Errors use the existing Kcalm envelope:

```json
{
  "error": {
    "code": "KITCHEN_ITEM_NOT_FOUND",
    "message": "Kitchen ingredient not found.",
    "details": {}
  }
}
```

Validation uses existing **422 `VALIDATION_ERROR`**; database-normalized invalid
names can return **422 `INVALID_KITCHEN_ITEM`**. No SQL, driver exception details
or authentication credentials are returned by these routes.

## Validation and next stage

Use the guarded runner documented in `MY_KITCHEN_SCHEMA.md`. Its existing name
is retained for compatibility, but it now includes Stage 2 checks:

```sh
python -I -B tests/run_kitchen_stage1.py --offline
python -I -B tests/run_kitchen_stage1.py --manifest /absolute/path/to/disposable-manifest.json --regressions
```

Stage 3 must implement purchased-item transfer separately. It must acquire the
same User lock first, coordinate competing Grocery writers, preserve retained
markers, and commit checked state/inventory/marker changes atomically. No claim
is made that Stage 2 alone provides the complete future purchase protocol.
Kitchen inclusion in account data export is a separate future integration;
existing export contracts are unchanged in this stage.
