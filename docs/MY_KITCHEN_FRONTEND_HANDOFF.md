# My Kitchen frontend handoff — Stage 5

Source of truth: the isolated backend based on
`6d07ad9f14acee721cc323d3d4e873e9b85e777d`, with Kitchen migrations
`20261207_0026` and `20261207_0027`. This is an extension of the existing Grocery
tab. Frontend development and deployment are separate work.

## Shared transport, ownership and errors

All paths below are relative to the configured backend origin and include `/api/v1`.
Do not hardcode a provider hostname in the client. The stable backend authenticates
these routes with `Authorization: Bearer <access-token>` and its existing
`get_current_user` dependency. Use the application's approved authentication
transport; send Content-Type: application/json for JSON bodies and do not put
credentials in URLs, UI state exports or logs. This release
does not implement or enable the unfinished Browser Session / Planning Operations
protocols, nor fix frontend cookie races.

Every Kitchen/transfer endpoint requires authentication. Missing/invalid/revoked
credentials return **401 INVALID_TOKEN**; expired access tokens return **401
TOKEN_EXPIRED**; inactive accounts return **403 USER_INACTIVE**. User ownership
comes only from the authenticated subject. Requests cannot select an owner.
Unknown query parameters are not an ownership mechanism; strict JSON request
models reject extra body fields. UUIDs must be valid UUID strings.

All successful inventory, transfer and preview responses, including 204 responses,
have **Cache-Control: no-store**. Do not cache authenticated responses in shared
Next.js caches or across accounts. Error responses do not universally inherit the
route's success headers; clients should disable caching for errors too.

Application errors use the existing envelope:

```json
{"error":{"code":"KITCHEN_ITEM_NOT_FOUND","message":"Kitchen ingredient not found.","details":{}}}
```

Invalid fields/bodies/UUIDs use **422 VALIDATION_ERROR**. Validation details omit
raw request values. Infrastructure/proxy errors may instead be 502/503/504 with
non-JSON bodies: handle those without interpreting them as an empty Kitchen.
Forward `Retry-After` through the frontend proxy. Honor it as a minimum wait;
it does not authorize an automatic mutation retry or prove a write failed.

## Reusable successful response shapes

These types describe JSON, not additional endpoints. UUID and timestamp values
are strings; timestamps include an offset. Inventory has no stock quantities.

```ts
type Category = "produce" | "meat_seafood" | "dairy" | "grains"
  | "pantry" | "frozen" | "other";

type KitchenItem = {
  id: string;
  food_id: string | null;
  name: string;
  category: Category;
  available: boolean;
  created_at: string;
  updated_at: string;
};
type Page<T> = { items: T[]; total: number; limit: number; offset: number };
```

Example `KitchenItem`, used verbatim by POST and PATCH responses:

```json
{
  "id": "10000000-0000-4000-8000-000000000001",
  "food_id": "20000000-0000-4000-8000-000000000001",
  "name": "Cooked rice",
  "category": "grains",
  "available": true,
  "created_at": "2026-12-08T10:00:00Z",
  "updated_at": "2026-12-08T10:00:00Z"
}
```

IDs/times/names above are illustrative. Names/categories on existing inventory
entries are snapshots; later catalog edits do not silently rewrite them.

## 1. GET /api/v1/kitchen/items

Authenticated, read-only; returns **200 Page<KitchenItem>**. No request body.

| Query | Default / validation |
| --- | --- |
| `search` | Optional, 1–128 characters; trimmed case-insensitive substring; whitespace-only applies no filter. `%` and `_` are literal. |
| `category` | Optional exact `Category` value. |
| `available` | Optional boolean (`true` / `false`); omitted returns both states. |
| `limit` | 20; integer 1–100. |
| `offset` | 0; integer 0–10000. |

Example: `GET /api/v1/kitchen/items?available=true&category=grains&limit=20&offset=0`.

```json
{"items":[],"total":0,"limit":20,"offset":0}
```

Only the current user's entries contribute to items and total. Order is PostgreSQL
`lower(name_snapshot)`, UUID. Count/page use one statement snapshot. An offset past
the end returns an empty page with the correct matching total. Read retries are
safe subject to unchanged client session ownership. Relevant errors: common auth
and validation errors, **503 KITCHEN_UNAVAILABLE** (no guaranteed Retry-After).

## 2. POST /api/v1/kitchen/items

Authenticated; no query parameters. Send exactly one of these JSON bodies:

```json
{"food_id":"20000000-0000-4000-8000-000000000001"}
```

```json
{"name":"Smoked paprika","category":"pantry"}
```

Catalog mode accepts only `food_id`. The Food must exist; name and mapped category
come from the catalog, not the client. Custom mode accepts `name` and optional
`category` (default `other`), never a simultaneous food ID. Name must be a nonblank
string of 1–255 characters; category must be a `Category`. Extra fields, including
`available`, owner IDs or metadata overrides, return 422.

**201 KitchenItem** means a new identity was created, initially available.
**200 KitchenItem** means the same identity already existed and is unchanged.
Both have the complete item shape above. A custom item has `food_id:null`.

Catalog identity is per-user food ID. Custom identity uses PostgreSQL lowercasing
after trimming/collapsing whitespace; case/whitespace differences do not create
duplicates. No fuzzy matching, Unicode rewrite or catalog lookup by name occurs.
Catalog and identically named custom items can coexist. The database protects
concurrent duplicates. A duplicate custom identity with a different category is
**409 KITCHEN_ITEM_CONFLICT** (omitting category requests `other`).

**Re-adding an unavailable item returns 200 and leaves it unavailable.** Reactivate
with PATCH. Do not assume every successful POST selected the checkbox. After an
ambiguous response, refetch before another explicit user mutation; duplicates do
not create quantities, but later intent and availability must still be respected.

Other errors: **404 FOOD_NOT_FOUND**, **422 INVALID_KITCHEN_ITEM** for invalid
database-normalized names, common auth/validation errors, and write errors below.

## 3. PATCH /api/v1/kitchen/items/{item_id}

Authenticated; no query parameters. Send only a real JSON boolean:

```json
{"available":false}
```

Returns **200 KitchenItem**, with all item fields above and `available:false`.
The item is retained. `{available:true}` reactivates it. Empty updates, null,
strings, numbers and extra fields return 422. Missing and foreign UUIDs both return
**404 KITCHEN_ITEM_NOT_FOUND** with the same message. Repeating the assignment
does not add quantities, but a delayed repeat can supersede a newer toggle:
serialize intent and reconcile uncertain outcomes instead of automatically retrying.
Other errors: common auth/validation and inventory write errors.

## 4. DELETE /api/v1/kitchen/items/{item_id}

Authenticated; no body or query parameters. Returns **204 with no response body**.
Removes only an owned item. Missing, previously deleted and foreign item UUIDs all
return the same 204; foreign records are never disclosed or deleted. Invalid UUID
strings return 422. Grocery lists/items and transfer markers remain intact.
This is idempotent for that item ID, but do not turn a stale callback into a new
delete against another session. Other errors: common auth and inventory write errors.

## 5. DELETE /api/v1/kitchen/items

Authenticated; no body or query parameters. Returns **204 with no response body**,
including when already empty. Clears only the current user's inventory; does not
delete purchases, Grocery records or another user's entries. This means remove
all entries, not deselect all. Do not automatically replay a timed-out clear: new
items may have been added since it started. Other errors: common auth and
inventory write errors.

### Inventory write errors and ordering

POST/PATCH/DELETE use a single transaction and the authenticated User row lock.
Lock contention/deadlock/cancellation returns **503 KITCHEN_BUSY** with
**Retry-After: 1**. Other database failures return sanitized **503
KITCHEN_UNAVAILABLE**, without a guaranteed Retry-After. Lock timeout is 2 seconds;
statement timeout is 5 seconds, transaction-local. There is no universal overall
request/connection deadline. A lost commit response can be ambiguous.

## 6. PUT /api/v1/grocery-lists/{list_id}/items/{item_id}/kitchen-transfer

Authenticated, owned active list and current owned source item required. No query
parameters. This is the purchase action; it atomically checks the source item,
creates/reactivates availability on first transfer and stores one immutable marker.
No quantity is incremented in Kitchen.

Generated item: send `{}`, omit the body, or use JSON null. Its own `food_id` is
authoritative. Manual item: `{}` creates/reuses a private custom ingredient.
An explicitly reviewed catalog selection is optional:

```json
{"resolved_food_id":"20000000-0000-4000-8000-000000000001"}
```

Only optional `resolved_food_id` (UUID or null) is accepted. Do not send quantities,
checked state, source keys, destination IDs, name overrides or owner IDs. A generated
item cannot be mapped to another Food. A manual name never implies a catalog match.
Manual catalog resolution uses the authoritative Food name/category. An existing
custom destination is reused with its current category even if Grocery differs.

First transfer: **200**, exact response shape:

```json
{
  "grocery_list_id":"30000000-0000-4000-8000-000000000001",
  "source_grocery_item_id":"40000000-0000-4000-8000-000000000001",
  "kitchen_item_id":"10000000-0000-4000-8000-000000000001",
  "status":"transferred",
  "kitchen_item_created":true,
  "checked":true
}
```

`kitchen_item_created:false` is also possible on a first transfer if a destination
already exists. First transfer reactivates it if unavailable. Repeats return the
same shape with `status:"already_transferred"`, `kitchen_item_created:false` and
`checked:true`. They **never recreate/reactivate inventory or rewrite the marker**.
The returned destination snapshot ID may now refer to a deleted entry; refetch
current inventory rather than reconstructing it from that ID.

Duplicate identity is `(authenticated user, list, source_key)`. Generated items
use `food:<food_id>` across regeneration; manual items use `manual:<original UUID>`,
including manually resolved catalog items. An old regenerated/deleted source ID
returns 404, not an inferred replacement. Different manual rows or lists are
different purchases. Clearing inventory does not reset prior transfer eligibility.

On manual repeats, omission of `resolved_food_id` reuses the recorded mapping.
An explicit different UUID, or explicit null replacing an earlier catalog mapping,
returns **409 KITCHEN_TRANSFER_MAPPING_CONFLICT**. For generated items, null/omission
uses their own catalog food; a conflicting UUID is **422 INVALID_KITCHEN_TRANSFER**.
Changed source quantity/name does not rewrite the original purchase snapshot.

Additional errors:

| Status | Code / meaning |
| --- | --- |
| 404 | GROCERY_LIST_NOT_FOUND, GROCERY_LIST_ITEM_NOT_FOUND; absent and foreign resources are indistinguishable. FOOD_NOT_FOUND for a missing explicitly resolved Food. |
| 409 | GROCERY_LIST_ARCHIVED; KITCHEN_TRANSFER_MAPPING_CONFLICT. |
| 422 | VALIDATION_ERROR; INVALID_KITCHEN_TRANSFER for invalid generated identity or purchase data; INVALID_KITCHEN_ITEM for invalid normalized custom identity. |
| 503 | GROCERY_LIST_BUSY, Retry-After: 1; the reused inventory helper can also return KITCHEN_BUSY, Retry-After: 1. |
| 500 | GROCERY_LIST_SAVE_FAILED for other database write failures. |

Common authentication errors also apply. Current cooperating Grocery/Inventory
writers serialize on PostgreSQL User, then list/source locks; transaction commit
atomically covers checked state, inventory and marker. Ordering is database lock
acquisition order, not browser click timestamps. There is no automatic retry.

## 7. GET /api/v1/grocery-lists/{list_id}/kitchen-transfers

Authenticated, owned active **or archived** list. No request body. Query `limit`
defaults 20, range 1–100; `offset` defaults 0, range 0–10000. No other filters.
Returns **200 Page<TransferRecord>**, ordered by transferred_at then UUID. Count
and page use the same statement snapshot. Empty pages retain the total.

```json
{
  "items":[{
    "id":"50000000-0000-4000-8000-000000000001",
    "grocery_list_id":"30000000-0000-4000-8000-000000000001",
    "source_key":"food:20000000-0000-4000-8000-000000000001",
    "source_grocery_item_id":"40000000-0000-4000-8000-000000000001",
    "kitchen_item_id":"10000000-0000-4000-8000-000000000001",
    "resolved_food_id":"20000000-0000-4000-8000-000000000001",
    "purchased_name_snapshot":"Cooked rice",
    "destination_name_snapshot":"Cooked rice",
    "destination_category_snapshot":"grains",
    "purchased_quantity":250.5,
    "purchased_unit":"g",
    "purchased_quantity_grams":250.5,
    "transferred_at":"2026-12-08T10:00:00Z"
  }],
  "total":1,
  "limit":20,
  "offset":0
}
```

`resolved_food_id` and purchased_quantity_grams may be null. Display snapshot
name/category fields may be null for history predating migration 0027. Missing
historical names are not fabricated. Source/destination UUIDs remain snapshots
after source deletion, regeneration or inventory clearing. Soft archive retains
history; physical parent-list deletion and account deletion cascade it.

Errors: common auth/validation, **404 GROCERY_LIST_NOT_FOUND**, **503
GROCERY_LIST_UNAVAILABLE** (no guaranteed Retry-After). Read retries are safe for
the same verified client identity. Paginate all needed history before concluding
a marker is absent. Even an empty complete history is only a snapshot: an in-flight
transfer may commit later. It is not an operation-status or cancellation API.

## 8. POST /api/v1/kitchen/recipes/preview

Authenticated, **read-only** catalog matching. No query parameters; strict body:

```json
{
  "meal_type":"dinner",
  "max_total_time_minutes":30,
  "max_missing_ingredients":2,
  "require_complete_nutrition":true,
  "limit":20,
  "offset":0
}
```

Meal type and time are required. Meal type is exactly breakfast/lunch/snack/dinner,
not `pre_workout`. Time is a strict integer 0–240 inclusive. Missing mode is strict
integer **0 or 2**, default 0. Completeness is a real boolean, default **true**.
Limit is strict integer 1–100, default 20; offset is 0–10000, default 0. Numeric
strings, floats, nulls, boolean-as-integer and extra body fields are rejected.

Exact empty successful response (**200**, including no eligible matches):

```json
{
  "items":[],
  "total":0,
  "limit":20,
  "offset":0,
  "matching_basis":"ingredient_availability",
  "quantity_limitation":"Matching uses ingredient availability only; sufficient ingredient quantities are not assessed.",
  "allergy_filtering_supported":true,
  "unsupported_allergies":[],
  "allergy_filtering_scope":"reviewed_ingredient_metadata_only",
  "allergy_limitation":"Cross-contact and medical safety are not assessed."
}
```

Nonempty `items` have exactly the following Kitchen candidate fields:

```ts
type Nutrient = {
  code: string; name: string; amount: number; unit: string;
  complete: boolean; missing_ingredient_count: number;
};
type KitchenRecipe = {
  recipe_id: string;
  image_url: string | null;
  name: string;
  servings: number;
  total_time_minutes: number;
  meal_tags: string[];
  tags: string[];
  required_equipment: string[];
  total_nutrition: Nutrient[];
  per_serving_nutrition: Nutrient[];
  nutrition_complete: boolean;
  missing_nutrient_codes: string[];
  preference_match_count: number;
  matched_preference_food_names: string[];
  matched_preference_tags: string[];
  matched_ingredient_count: number;
  missing_ingredient_count: number;
  missing_ingredients: {food_id: string; name: string}[];
};
```

The backend first applies existing active/meal/time/equipment/diet/allergy/dislike/
nutrition candidate filters, then compares distinct ingredient food IDs against
only the user's available, catalog-linked Kitchen entries. Missing is the set
difference; duplicates count once. Custom names do not match Foods. There are no
oil/seasoning/staple exemptions or inferred substitutions. Zero-ingredient recipes
are excluded. Empty inventory never yields all-available matches, although 2-extra
mode can return one/two-ingredient recipes with every ingredient shown as missing.

Order is PostgreSQL lower(recipe name), UUID; total/matching are computed before
offset/limit. Missing ingredients use lower(name), UUID ordering. Recipes stream
in eager-loaded batches of 100; full eligible-catalog scanning is still required
for an accurate total. This endpoint does not rank by calories, protein, preferences
or missing count, and does not run a meal solver.

Unsupported dietary restrictions return **422
UNSUPPORTED_KITCHEN_DIETARY_RESTRICTIONS**. Supported restrictions are vegetarian,
vegan, dairy_free, gluten_free, pescatarian and halal, with existing aliases. Known
allergies require complete valid reviewed ingredient-allergen metadata; conflicts
or unknown metadata exclude the recipe. Unsupported allergies return 200 with no
items, allergy_filtering_supported=false, and unsupported_allergies populated.
No result guarantees medical or cross-contact safety.

Completeness=true requires all 16 canonical nutrients and complete metadata.
Explicit false allows incomplete nutrition, without relaxing any other safety
filter. Missing nutrient rows stay absent, never converted to zero. Kitchen flags
absent canonical codes in missing_nutrient_codes and sets nutrition_complete=false.
Amounts/units are the stored candidate values: total_nutrition describes the whole
recipe, per_serving_nutrition one recipe serving, servings the recipe's yield.
Do not label a whole-recipe amount as per-serving or infer added sugar from carbs.
`image_url` is passed through exactly as stored; null uses the UI's image fallback.

Other errors: common auth/validation, **404 PROFILE_NOT_FOUND**, **503
KITCHEN_RECIPE_PREVIEW_UNAVAILABLE** with **Retry-After: 1**. Database statement
timeout is 5 seconds, lock timeout 2 seconds; no single overall network deadline is
promised. Read-only POST can be retried after checking client identity and backoff.
No inventory, consumption logs, plans, recipe/image records or execution sessions
are changed. Existing `/recipes/candidates/preview` retains its original policy.

## Frontend workflow in the existing Grocery tab

1. Load the catalog using authenticated `GET /api/v1/foods?limit=100&offset=0`,
   paging by total. Existing filters: search 1–128, category 1–128, limit 1–100,
   offset >=0. Response is `{items:[{id,name,category,source}],total,limit,offset}`.
   Food category filtering is case-insensitive exact matching; its existing search
   uses SQL wildcard semantics. Do not use the external USDA search/import routes
   as an automatic Kitchen catalog-expansion workflow.
2. Load the owned Kitchen inventory, including unavailable items. Index catalog
   entries by food_id and custom entries by Kitchen item ID; use available for
   selection. Do not infer custom catalog IDs from names. Catalog/inventory have
   different categories and pagination limits; process each deliberately.
3. Group using the mapping below. To select a new catalog ingredient POST food_id;
   if the returned existing entry is unavailable, PATCH its id available=true.
   Deselect using PATCH available=false; do not delete for an ordinary checkbox.
4. Select All must name its scope (visible page, filtered group or explicitly
   enumerated catalog). There is no atomic bulk endpoint. Process owned IDs with
   bounded concurrency, preferably serial writes per user, and surface partial
   failures. Select None PATCHes availability=false. Clear inventory DELETE is a
   separate intentional removal action and still retains transfer markers.
5. Load existing shopping lists with `GET /api/v1/grocery-lists` (optional
   weekly_plan_id/status), then `GET /api/v1/grocery-lists/{id}`. Collection returns
   `{items,total}` without pagination parameters. Existing detail contains
   grocery_list_id, weekly_plan_id, status, generated_at, items, created_at,
   updated_at, item_count, checked_item_count, completion_percent. Item fields are
   id, food_id|null, food_name, quantity, unit, quantity_grams|null, category,
   checked, manually_added, created_at, updated_at. This contract is unchanged.
6. On an explicit user purchase gesture call the transfer PUT, **not** legacy PATCH
   checked=true. Do not trigger transfers from rendering, mounting, effect replay,
   restoration of saved checked state, or regeneration. Disable/track pending
   gestures so rapid checkbox changes do not silently reverse intent.
7. Uncheck with existing `PATCH /api/v1/grocery-lists/{list_id}/items/{item_id}`
   body `{"checked":false}`. It returns **200 the full GroceryList detail**, not a
   KitchenItem. It never removes Kitchen availability or transfer history. Legacy
   PATCH checked=true remains compatible but does not perform a transfer.
8. On transfer success refetch/reconcile Grocery and Kitchen; repeat status does
   not imply a destination still exists. Following network error, preserve an
   explicit unknown/pending state, read transfer history, current list and inventory.
   A found marker confirms a committed purchase. Absence cannot cancel a delayed
   commit. Never automatically replay PUT, create, delete, clear or regenerate
   after ambiguous failures. A user-requested repeat may use the same current
   source/mapping, with the documented duplicate semantics.
9. On 404 after regeneration reload the list/current source IDs and history. Never
   silently reinterpret an old manual row as a new purchase. 409 archived/mapping
   conflict needs current state and a user decision, not another create operation.
10. Build Kitchen preview filters from the strict contract above; keep completeness
    true unless an explicit product-approved choice permits incomplete data.
    Display missing ingredients and the availability/quantity/allergy limitations.
    Load recipe detail via existing `GET /api/v1/recipes/{recipe_id}` for cooking
    instructions. Existing direct `POST /api/v1/recipes/{recipe_id}/execution-sessions`
    with required positive `servings` supports cooking state; it is a separate
    explicit mutation with its own contract. Kitchen preview does not start it.
    Existing execution completion does not automatically log consumption or deduct
    Kitchen stock. Do not invent those effects in the UI.
11. Distinguish loading, verified empty, unknown data and unavailable backend. A
    503 is not an empty inventory, zero intake or unsupported recipe. Preserve
    verified same-account data with a warning, disable actions depending on unknown
    data, and offer read reconciliation. Handle 401/403 through the auth coordinator;
    do not let a stale error from an old account sign out the current account.

### Account isolation in client state

Capture immutable verified account/session ownership and a local transition epoch
when starting every request, optimistic update, queued mutation, timer or callback.
Where the client implements the secure-session contract, include its user_id,
context_id, session_id, backend_generation and local_epoch; these are client
ownership checks, not extra Kitchen request-body fields. Cache keys/pending
promises must use that full verified identity, never date/recipe/list ID alone.

Check ownership before sending each queued mutation and again before applying
success, error, rollback, notification or callback. On logout, switch, revocation
or identity uncertainty, invalidate prior ownership, clear account-specific UI and
abort reads where possible. Abort cannot undo a backend write already accepted for
the original user. Never reissue it with the next account's credentials. A delayed
Account A response must not update Account B's state, cookies, download or logout.
Do not store the active account or its inventory in a shared unscoped localStorage
key, and do not assume independent tabs share the same selected identity.

## Nutrition-target integration: existing endpoints only

| UI value | Existing API / exact field | Semantics |
| --- | --- | --- |
| Current daily calorie target | GET `/users/profile`, then POST `/nutrition/calculate` with that profile's age, sex, height_cm, weight_kg, activity_level, goal, target_rate; response `target_calories` | Calculated from the supplied profile values by existing backend formulas. It does not implicitly load or update the saved profile. |
| Current daily protein target | Same calculation, `macros.protein_g` | Per-user inputs; grams/day. `macros.carbs_g` and `macros.fat_g` are also returned. |
| Saved plan daily calorie/protein targets | GET `/meal-plans/{id}`, `targets.calories` / `targets.protein_g`; weekly detail includes each daily plan's targets | Persisted generation-time snapshots, not necessarily the current profile after edits. |
| Per-meal calorie/protein target | No existing authoritative field/endpoint | Product/API decision remains. Plan item nutrition is planned actual food nutrition, not an assigned target. Do not manufacture a backend target by dividing daily values. |
| Recipe calories/protein | Kitchen `per_serving_nutrition` entries `calories` / `protein` with their units, or whole-recipe `total_nutrition` | Actual stored recipe data, not target-fit scores. Missing/incomplete values remain visibly unavailable. |

POST `/nutrition/calculate` requires authentication and age, sex, height_cm,
weight_kg, activity_level, goal; target_rate is optional according to the existing
goal rules. Exact result fields: bmr, tdee, target_calories and
macros:{protein_g,carbs_g,fat_g}. No new calculation or target endpoint is added.
GET profile alone does not return these calculated targets. Do not call the meal
solver or create a plan solely to display targets; solver previews can return
HTTP 200 with an infeasible status. Existing saved-plan targets and historical
consumption must remain intact if a profile changes.

Kitchen preview receives no calorie/protein target, provides no closeness ranking
and returns no personalized serving recommendation. Adding those behaviors needs
separate product decisions and backend work; frontend labels must not imply them.

## Categories and catalog limits

| Food category (normalized case/whitespace) | Kitchen/Grocery group |
| --- | --- |
| vegetable, fruit, starchy_vegetable | produce |
| grain, grains | grains |
| protein | meat_seafood |
| dairy | dairy |
| fat, pantry | pantry |
| frozen | frozen |
| Anything else / missing | other |

These are coarse shopping groups, not allergen or dietary classifications.
Protein can include eggs or plant foods, so meat_seafood is not a food-safety
claim. API category support does not imply catalog coverage. UI subgroups such
as spices, bakery, beverages, nuts, canned foods or frozen foods must not be
advertised as populated catalog categories without actual catalog evidence.

Code contains **12 development food fixtures**: chicken breast, cooked rice, egg,
oats, milk, Greek yogurt, spinach, broccoli, banana, salmon, olive oil and potato.
Their raw categories are protein, grain, dairy, vegetable, fruit, fat and
starchy_vegetable; there are no raw pantry/frozen/spice category entries (olive oil
maps from fat into the pantry shopping group).
The authored development recipe catalog contains **41 recipes**, with tag counts
breakfast 10, lunch 10, pre_workout 10, dinner 10 and snack 4. These tags overlap;
they are not a partition of the 41 recipes. Older P0 documentation lists only the
one retained standalone snack and does not count the other snack-tagged recipes.
Kitchen does not
accept pre_workout as a requested meal type. Equipment constraints and supported
dietary/allergy filters may reduce these counts to zero. No authored fixture is
tagged halal without sourcing evidence. All these are source-code fixture counts,
not a claim about the current production database, which was not inspected.

The fixtures use approximate development nutrition and modeled allergen reviews,
not a comprehensive verified retail catalog or medical guarantee. Custom Kitchen
entries improve the inventory UI but cannot match recipes until explicitly linked
through a supported catalog identity (no custom-item edit/link endpoint is added
here). Do not seed, import, create AI recipes or regenerate images to fill gaps as
part of frontend integration. Catalog expansion requires reviewed data separately.

## Account lifecycle

Existing authenticated GET `/api/v1/users/me/export` remains a 200 attachment
`kcalm-data.json`, Cache-Control:no-store, with top-level
`{schema_version:"1.0",exported_at,user,records}`. Stage 5 adds two record-array keys:

- records.kitchen_items: id, created_at, updated_at, user_id, food_id|null,
  name_snapshot, custom_name_key|null, category, available.
- records.kitchen_grocery_transfers: id, created_at, updated_at, user_id,
  grocery_list_id, source_key, original_grocery_item_id, resolved_food_id|null,
  destination_kitchen_item_id, purchased_name_snapshot|null,
  destination_name_snapshot|null, destination_category_snapshot|null,
  purchased_quantity, purchased_unit, purchased_quantity_grams|null, transferred_at.

These are raw owned export fields, not the public inventory/transfer aliases.
All existing record keys and user response fields remain; empty Kitchen arrays
are present for new accounts. No credentials, hashes, token versions or private
security tables are added. Snapshot IDs may refer to deleted rows; exports retain
the immutable purchase data. Exports are existing multi-query reads, not a new
global transactional snapshot guarantee. Clients should tolerate additive record
keys. Download callbacks must recheck session ownership before saving a file.

Existing DELETE `/api/v1/users/me` returns 204 and physically deletes the current
user; database cascades remove owned Kitchen rows/markers and existing owned data.
Other users and the shared Food/Recipe catalog remain. No request owner override
exists. Old access/refresh tokens subsequently fail; repeating with a deleted
user's token returns 401. Database failure retains **500 ACCOUNT_DELETE_FAILED**
and rollback behavior. Do not automatically retry an ambiguous account deletion
or let a delayed success clear another account's client state.

## Release and integration acceptance

Read [MY_KITCHEN_RELEASE_CHECKLIST.md](MY_KITCHEN_RELEASE_CHECKLIST.md) before any
deployment. All old Grocery writers must be drained before new transfers become
reachable; hiding a UI button alone is insufficient. This isolated release has no
backend Kitchen feature flag and does not include unfinished session/planning work.

Before frontend release, test two-account isolation, multi-tab selection, late
responses, Strict Mode/remount behavior, double-click purchases, regeneration,
clear-after-purchase, manual mapping conflicts, pagination and network ambiguity.
Use only isolated/staging test identities explicitly approved for that environment.
No frontend changes or live smoke tests were performed as part of this handoff.
