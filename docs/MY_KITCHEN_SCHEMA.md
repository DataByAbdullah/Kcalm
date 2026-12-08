# My Kitchen — Stage 1 schema

This additive foundation extends Grocery. It exposes no endpoints, transfers no
purchases, changes no candidate filtering and creates no inventory automatically.
Inventory records availability only; there are no stock balances or deductions.

## Isolation and migration

The implementation is based on approved commit
`6d07ad9f14acee721cc323d3d4e873e9b85e777d`, whose migration head is
`20261120_0025`. Revision `20261207_0026` descends directly from that head. It
does not depend on the uncommitted Browser Session or Planning Operations work.
Reconcile migration heads deliberately if those features are integrated later.

Upgrade creates two empty tables and an ownership key on `grocery_lists(id,
user_id)`. Existing users, recipes, images and grocery records are not rewritten.
The new unique constraint and foreign keys require PostgreSQL DDL locks; review
deployment lock budgets and grocery-list table size before production migration.
No production migration has been run by this implementation.

On an approved environment with explicitly reviewed configuration, normal
Alembic upgrade targets `20261207_0026`. A deliberate downgrade to
`20261120_0025` drops only the Kitchen tables, functions and added ownership key;
it discards Kitchen data while preserving existing application data. Disable
future Kitchen writers before rollback. Historical migrations are unchanged.

## Inventory identity

`kitchen_items` uses the standard UUID and created/updated timestamp conventions.
Each item has immutable user ownership, a name snapshot, Grocery category and
`available` (default true).

- Catalog entry: `food_id` is present and `custom_name_key` is null. A partial
  unique index permits one entry per user and food.
- Custom entry: `food_id` is null and `custom_name_key` equals PostgreSQL
  `lower(btrim(regexp_replace(name_snapshot, '[[:space:]]+', ' ', 'g')))`. A
  second partial unique index permits one normalized custom name per user.
- Names cannot be whitespace-only. Categories use the existing seven Grocery
  categories, with `other` as the default.
- The PostgreSQL normalization expression is authoritative. Future services must
  use that normalization rather than assuming Python Unicode case folding or
  browser normalization is identical to the database collation.
- Catalog entries and same-named unresolved custom entries remain separate.
  No catalog mapping, nutrition or allergen metadata is inferred from names.

## Purchase markers and ownership

`kitchen_grocery_transfers` stores an immutable purchase marker:

- Unique `(user_id, grocery_list_id, source_key)`.
- Generated item key: `food:<canonical UUID>` for its catalog ingredient.
- Manual item key: `manual:<canonical original item UUID>`, even when explicitly
  resolved to a catalog ingredient.
- Original grocery item and destination Kitchen item IDs are snapshots, without
  item foreign keys. Markers survive source item removal/regeneration and
  Kitchen item removal/clear. Clearing inventory must not delete markers.
- A composite list/owner FK prevents cross-user source list references. An
  insertion trigger locks and checks the list, source item and destination item,
  verifies matching ownership using schema-qualified lookups that cannot be
  shadowed by temporary tables, validates source identity, and checks the resolved
  food and exact purchased quantity/unit/gram snapshots.
- Unresolved manual transfers must target the matching normalized custom entry;
  resolved manual transfers must target the selected catalog food.
- Quantity snapshots mirror existing Grocery Float values and must be positive
  and finite. Optional gram snapshots must also be positive and finite. They are
  historical snapshots only, never quantities deducted or nutrition inputs.
- Markers remain unchanged when an item is unchecked or its quantity changes.
- Physical deletion of the owning grocery list cascades its markers. Existing
  Grocery list DELETE is a soft archive and therefore retains markers. Account
  deletion cascades inventory and markers. Catalog foreign keys prevent dangling
  catalog references.

Database ownership checks establish relational consistency; they do not identify
the authenticated caller. Future routes must derive user ownership exclusively
from `current_user` and authorize every read/write.

Use migrations rather than `metadata.create_all()` to provision this schema:
PostgreSQL ownership/immutability triggers are migration-managed, consistent with
other trigger-managed features in this repository.

## Future service transaction requirements

There is no purchase transfer service in Stage 1. A future implementation must
lock User, GroceryList, source GroceryListItem, then KitchenItem in that order;
check for an existing durable marker before making an inventory change; and
commit the checked state, inventory update and marker atomically. It must not
call existing helpers that commit halfway through the operation. All competing
grocery writers must participate in the lock protocol before claiming complete
transfer/regeneration concurrency protection. Never automatically replay an
ambiguous write.

## Safe validation

Database-independent checks (no database connections and no `.env` loading):

```sh
python -I -B tests/run_kitchen_stage1.py --offline
```

Integration checks require a separately provisioned disposable PostgreSQL with a
manifest containing `host` (exactly `127.0.0.1`), an explicit `port`, `database`
(exactly `kcalm_kitchen_stage1`) and a UUID `nonce`. The database must already have
`public.kitchen_test_guard(nonce text PRIMARY KEY)` containing that one nonce.
The runner validates the guard before application imports, migrations or pytest
fixtures, disables environment-file loading, and uses an empty working directory.
It never creates the guard in an arbitrary database.

After editing this new local migration, `--rebuild-kitchen` deliberately
downgrades and re-upgrades only the Kitchen revision in the verified disposable
database. This option is rejected in offline mode or at a different migration
head. It must never be used for a persistent application database.

```sh
python -I -B tests/run_kitchen_stage1.py --manifest /absolute/path/to/disposable-manifest.json
python -I -B tests/run_kitchen_stage1.py --manifest /absolute/path/to/disposable-manifest.json --regressions
```

Do not run repository database fixtures against implicit configuration. The
regression option runs existing Grocery, Food, Recipe, candidate and export tests.
Stage 2 remains Inventory CRUD; APIs, export integration, purchased-item transfer,
recipe matching and authentication changes are outside this schema stage.
