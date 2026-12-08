# My Kitchen release checklist — Stage 5

This is a preparation/runbook document, not deployment authorization. No production
database, service configuration, credential or frontend was inspected or changed.
Complete the unchecked operational gates with an authorized operator before release.
The frontend contract is [MY_KITCHEN_FRONTEND_HANDOFF.md](MY_KITCHEN_FRONTEND_HANDOFF.md).

## Release boundary and reviewed artifact

Implementation checkout: `/private/tmp/kcalm-kitchen-stage1-6d07ad9`.
Approved stable baseline: `6d07ad9f14acee721cc323d3d4e873e9b85e777d`.
Release branch: `feature/my-kitchen-backend`. This is a local release artifact;
committing it does not authorize pushing or deploying it. It extends existing
Grocery with availability inventory, immutable purchase markers, read-only catalog recipe matching, and
owned account exports. It adds no stock deduction, AI generation, recipe/image
updates, frontend changes, credentials, dependencies or Stage 5 migration.

Modified tracked files relative to the approved baseline:

```text
app/api/router.py
app/api/routes/grocery_lists.py
app/models/__init__.py
app/models/grocery.py
app/services/account_service.py
app/services/grocery_service.py
tests/test_migration_integrity.py
```

New files relative to that baseline (must be included in a later approved release):

```text
alembic/versions/20261207_0026_kitchen_inventory.py
alembic/versions/20261207_0027_kitchen_transfer_snapshots.py
app/api/routes/kitchen.py
app/models/kitchen.py
app/schemas/kitchen.py
app/schemas/kitchen_recipe.py
app/schemas/kitchen_transfer.py
app/services/inventory_transaction.py
app/services/kitchen_recipe_service.py
app/services/kitchen_service.py
app/services/kitchen_transfer_service.py
docs/MY_KITCHEN_API.md
docs/MY_KITCHEN_FRONTEND_HANDOFF.md
docs/MY_KITCHEN_RECIPES.md
docs/MY_KITCHEN_RELEASE_CHECKLIST.md
docs/MY_KITCHEN_SCHEMA.md
docs/MY_KITCHEN_TRANSFERS.md
tests/kitchen/test_account_lifecycle.py
tests/kitchen/test_api.py
tests/kitchen/test_database.py
tests/kitchen/test_metadata.py
tests/kitchen/test_recipe_offline.py
tests/kitchen/test_recipe_preview.py
tests/kitchen/test_recipe_schemas.py
tests/kitchen/test_schemas.py
tests/kitchen/test_transfer_migration.py
tests/kitchen/test_transfer_schemas.py
tests/kitchen/test_transfers.py
tests/run_kitchen_stage1.py
```

Stage 5 itself modifies only account_service.py and the test runner; it creates
the lifecycle test and these two handoff/release documents. Earlier stage documents
remain stage-specific historical descriptions; use the consolidated handoff for
the final API, including the now-completed account-export integration.

- [x] Review tracked diffs **and untracked files** against the allowlist above.
  Plain `git diff` does not include new untracked models, routes, migrations or tests.
- [x] Obtain approval to package and commit this isolated Kitchen artifact locally.
- [ ] Obtain separate approval before pushing or deploying anything.
- [ ] Build from a clean, explicitly approved Kitchen artifact based on the stable
  commit; never deploy the original dirty feature branch or copy its whole tree.
- [ ] Exclude `.env*`, private-note.txt, temporary manifests, DB credentials,
  test reports containing private data, `.git`, local virtualenvs and caches.
- [ ] Verify the artifact registers Kitchen models/routes and includes both migrations.

### Experimental migration conflict

The isolated Kitchen chain is:

```text
20261120_0025
  -> 20261207_0026 (inventory, transfer markers, Grocery owner key, guards)
  -> 20261207_0027 (new-marker purchase/destination display snapshots)
```

Read-only inspection of the original dirty repository found a separate
`20261126_0026_browser_sessions.py`, revision `20261126_0026`, also descending from
`20261120_0025`. Its shared `_0026` suffix is not the revision identity, but copying
it into this artifact would introduce a parallel migration branch. Unfinished
Planning Operations code is also outside scope. Neither is a Kitchen dependency.

- [ ] Confirm `alembic heads` yields only **20261207_0027** in the release artifact.
- [ ] Confirm metadata has no browser_session_contexts, browser_sessions,
  planning_operations or planning revision/enrollment columns. Kitchen metadata
  tests enforce this boundary.
- [ ] If the target already has another branch/revision, **stop**. Do not stamp it
  as Kitchen, rename migrations, modify historical files or improvise a merge.
  An explicitly approved migration integration/release is required separately.

## Verified locally versus operator checks

Verified source facts: existing JWT authentication remains; export schema_version
stays 1.0 with two additive record keys; account deletion is a physical User delete
with database cascades; all cooperating Grocery/Inventory mutations lock the User
row first; purchase markers are immutable and database-unique; preview reads only.
The existing API health endpoint returns status ok/service kcalm-api but **does not
query PostgreSQL**. No new worker, storage service or provider credential is needed
for Kitchen.

Not verified here: actual deployed commit, live Alembic version, Neon schema/data,
backup capability, Render start command/instance settings, rolling-worker drain
behavior, proxy deadlines, staging CORS origins, connection quotas, network TLS
settings and production catalog coverage. These require approved environment checks.
Mac Python tests plus Linux PostgreSQL are not a Linux application build test.

## Backup and pre-deployment checks

- [ ] Authorize a maintenance window, designate the operator and record the exact
  release and rollback artifacts. Verify the target environment identity before
  any command; never infer it from a developer `.env` or default localhost URL.
- [ ] Take an approved consistent PostgreSQL backup including schema, data,
  migration state, ownership/FKs/triggers and existing user/meal/log/Grocery data.
  Encrypt and restrict it: profiles, inventories and purchases are personal data.
  Confirm retention, space, restore access and the provider plan's actual recovery
  features. A provider snapshot/PITR option must be verified, not assumed on Free.
- [ ] Prove restoration into a **different disposable/staging database**. Never
  test restore by overwriting the target. Backup commands should use the approved
  secret/service-file mechanism, not a database URL/password in terminal output,
  shell history, tickets or process arguments.
- [ ] Check the target Alembic version through an authorized, verified connection.
  Expected parent for this isolated release is 20261120_0025. If earlier, assess
  every missing historical revision separately; this checklist does not authorize
  catching up unknown changes. If ahead/divergent, stop for migration review.
- [ ] Estimate Grocery table size and active traffic. The new `(id,user_id)` unique
  constraint on existing grocery_lists can take table/index-build locks; additive
  does not mean lock-free or instantaneous. Verify maintenance/DDL timeout budgets.
- [ ] Check migration privileges for tables, constraints, indexes, triggers and
  PL/pgSQL functions. `create_all()` is insufficient: it does not install the guards.
- [ ] Confirm no old long-running Grocery or Kitchen writers remain before DDL.

Authorized preflight read examples (not executed on live systems in this task):

```sql
SELECT current_database(), current_user;
SELECT version_num FROM alembic_version;
SELECT to_regclass('public.users'), to_regclass('public.foods'),
       to_regclass('public.grocery_lists'), to_regclass('public.grocery_list_items');
```

Use the deployment's actual schema if it is not public. Do not log connection
strings or credentials. Verify the release migration graph locally without loading
an original working-tree environment file:

```sh
python -m alembic heads --verbose
python -m alembic history
```

## Deployment sequence: drain old writers

**Do not assume rolling or zero-downtime deployment is safe.** The backend does
not have a Kitchen feature flag; frontend visibility is not an access-control gate.
Old Grocery code can regenerate, check/uncheck, delete or archive without the new
User lock. A mixed-version deployment cannot claim the complete transfer ordering
guarantee even though uniqueness constraints protect marker identity.

1. With approval, enter deployment-level maintenance / block relevant mutations.
   Blocking only the new transfer URL is insufficient while old requests are still
   running; identify all web instances, background jobs and other Grocery writers.
   If the platform cannot prove path blocking and complete draining, use a full
   service maintenance window rather than an assumed rolling transition.
2. Drain and stop old writers, including in-flight transactions. Confirm no
   overlapping worker can continue after the new service becomes reachable.
3. Back up and run the two additive migrations once, from the reviewed artifact
   using the approved environment connection. The explicit intended target is:

   ```sh
   python -m alembic upgrade 20261207_0027
   ```

   This is a future operator command, **not permission to run it now**. Avoid
   uncoordinated migrations from each web-worker startup. Verify committed schema
   after errors; do not blindly replay an ambiguous migration command.
4. Start only the new reviewed backend version. Existing Uvicorn application target
   is app.main:app. A Render-compatible web command template is:

   ```sh
   uvicorn app.main:app --host 0.0.0.0 --port "$PORT"
   ```

   The actual live command was not inspected. Preserve approved existing startup,
   password-reset delivery and other worker behavior; Kitchen adds no worker.
5. Confirm every serving writer runs the new coordinated version. Run authorized
   schema/read checks, then designated test-account mutations. Only after these
   pass remove the maintenance block and separately enable the reviewed frontend.
6. Monitor errors/locks before broad traffic. Keep the rollback artifact and backup
   until the observation period has passed. No frontend switch is performed here.

## Render / Neon environment checks

- [ ] Preserve the existing DATABASE_URL, JWT_SECRET, APP_ENV, CORS_ORIGINS,
  email/outbox, image/storage and nutrition settings. This feature introduces no
  environment variables. Verify names/configuration through authorized operations
  without copying values into docs or source. APP_ENV=production/prod enforces a
  non-default JWT secret and disables interactive API docs in existing code.
- [ ] Staging uses an independently approved database and secrets; it must not
  point to production. Review CORS_ORIGINS for the intended frontend origin;
  code defaults are the existing frontend origin and localhost, not arbitrary
  preview deployments. No Vercel/Render/Neon variables were changed here.
- [ ] Verify provider-recommended PostgreSQL TLS verification and connection
  settings, pooler transaction/SET LOCAL/row-lock compatibility and migration
  connection requirements. Do not disable certificate validation to solve access.
- [ ] Review effective SQLAlchemy pools and worker count against the actual Neon
  connection budget. app/core/database.py uses pre_ping and READ COMMITTED with
  existing default pool behavior; Kitchen does not introduce pool/connect limits.
  Test-runner connect_timeout=3 is **test configuration**, not a production promise.
- [ ] Verify Render plan's current cold-start/sleep/restart/deployment behavior and
  allowed request duration. Verify frontend proxy timeout separately. Service and
  database cold starts can make outcomes ambiguous even when queries are short.
  Keep read backoff and mutation reconciliation; do not extend unrelated deadlines
  or silently retry writes as a release workaround.
- [ ] Build/import the approved baseline dependencies in the target Python/Linux
  environment, including OR-Tools/Pillow. Kitchen adds no package; dependency files
  are unchanged. Existing partly unpinned requirements still require a reproducible
  reviewed build and smoke test, rather than assuming a fresh install is identical.
- [ ] Profile typical and larger inventories/catalogs in staging. Preview streams
  batches and avoids N+1 SQL, but an exact total scans all eligible recipes. Exports
  intentionally include all owned records and are not paginated/streamed. No new
  per-route quota is introduced. Monitor abuse, memory, response size and latency.

## Post-migration schema checks

- [ ] `alembic current` reports 20261207_0027, matching the single artifact head.
- [ ] kitchen_items and kitchen_grocery_transfers exist with expected columns,
  partial uniqueness, owner/time indexes and snapshot nullability.
- [ ] grocery_lists has uq_grocery_lists_id_user. Transfer composite FK validates
  `(grocery_list_id,user_id)` against that key; both new tables cascade on User delete.
- [ ] Both insertion-validation/snapshot guards and immutability triggers exist
  and are enabled. Verify schema-qualified trigger bodies and finite quantity checks.
- [ ] No Browser Session/Planning experimental tables or user columns were introduced.
- [ ] Compare baseline user/Grocery/Recipe/log checks or counts against the approved
  backup/preflight baseline; do not backfill, delete, deduplicate or reseed records.

After table creation, authorized read-only constraint/trigger inspection can use:

```sql
SELECT conname, pg_get_constraintdef(oid)
FROM pg_constraint
WHERE conrelid IN ('public.kitchen_items'::regclass,
                  'public.kitchen_grocery_transfers'::regclass,
                  'public.grocery_lists'::regclass)
ORDER BY conname;

SELECT c.relname, t.tgname, t.tgenabled, pg_get_triggerdef(t.oid)
FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND NOT t.tgisinternal
  AND c.relname IN ('kitchen_items','kitchen_grocery_transfers')
ORDER BY c.relname, t.tgname;
```

## Approved smoke tests and monitoring

Start with unauthenticated `GET /api/v1/health`: expected
`{"status":"ok","service":"kcalm-api"}`. This proves the HTTP app responds,
not that PostgreSQL/migrations/authentication/catalog safety work.

After explicit approval use designated test accounts and disposable test ingredients/
shopping data. Never log passwords, JWTs, full exports or personal addresses.

- [ ] Login/current-user succeeds, invalid/missing credentials fail, and account B
  cannot retrieve/change account A's Kitchen inventory or list transfers.
- [ ] Inventory GET/filter/page, catalog/custom POST, duplicate 200, availability
  PATCH and owned removal have the documented statuses and no-store headers.
- [ ] On a designated existing test Grocery list, first transfer succeeds; repeat
  never duplicates markers or reactivates removed/unavailable inventory. Legacy
  uncheck does not remove Kitchen data. Test manual mapping/conflicts and current
  IDs after regeneration. Do not regenerate real users' plans or shopping lists.
- [ ] Preview with complete nutrition returns correct safe matches or an honest
  empty/error state. Verify known allergies, unsupported diets, missing ingredients,
  image passthrough and per-serving versus recipe-total nutrient fields.
- [ ] Owned export contains both Kitchen arrays, correct snapshots and no secrets.
  Delete only an explicitly disposable test account to verify cascade/token
  rejection, with another account and shared Food/Recipe data preserved.
- [ ] Verify Grocery/weekly-plan reads and historical intake totals remain correct.
  Do not archive real consumed plans or exclude archived consumption to "fix" totals.
- [ ] Observe 503 KITCHEN_BUSY / GROCERY_LIST_BUSY, other 5xx, lock waits/deadlocks,
  transaction/pool usage, preview/export size and latency. Timeouts are bounded per
  lock/statement (2s/5s for writers), not per whole request or solver operation.
  Capture sanitized error categories only; preserve Retry-After at the proxy.
- [ ] Frontend signoff separately covers late responses/account switching,
  remount/double-click purchase prevention, partial outages and ambiguous writes.

## Rollback and failed-deployment response

1. Keep/restore maintenance blocking, stop new writes, and record sanitized failure
   category, deployed artifact and **verified** Alembic state. Roll back an active
   failed DDL transaction through the migration tool/connection; PostgreSQL
   transactional DDL is used, but inspect the committed state rather than assuming
   what completed after a lost network response.
2. Prefer a forward fix or approved **code rollback with additive schema retained**.
   Disable access to new routes when the old artifact is restored. Coordinate all
   workers again; do not run old/new Grocery writers together. Existing data and
   immutable transfer history must remain until a deliberate data decision.
3. Downgrading 0027 removes its three display snapshot columns and associated
   guards/checks. Core marker identity/quantities and inventory remain, but those
   display snapshots are lost. Re-upgrade cannot reconstruct names for removed
   historical sources/destinations; it honestly leaves old snapshot columns null.
4. Downgrading 0026 **drops Kitchen inventory and transfer history** plus its new
   Grocery owner constraint/functions. It preserves older tables in tests, but it
   is still destructive to live Kitchen data and may invalidate duplicate-transfer
   protection if that history is lost. Do not run it as an automatic code rollback.
   Require explicit backup/restore review and separate approval for data loss.
5. Do not blanket-restore an older whole database over later legitimate consumption,
   profile or user changes. Assess targeted recovery/forward repair with an operator.
   Never delete or deduplicate historical meal logs as a deployment workaround.
6. Resume only after schema/data checks, a single coordinated writer version and
   approved smoke tests pass. Uncertain transfer results need read reconciliation;
   an empty history read cannot prove a delayed transaction will not commit.

## Local validation ledger and decision

The earlier independent Stage 1–4 verification passed 536 tests on disposable
PostgreSQL 16.15 with no skips. Stage 5's first full run recorded 537 passes and
9 new lifecycle-test failures because low-level fixtures used `.invalid` email
addresses rejected by the existing public UserResponse validator. Only the new
fixture emails were corrected; no authentication or response assertion was relaxed.
The focused lifecycle/export/deletion rerun passed all 11 tests.

Final Stage 5 full selection: **546 passed, 0 failed, 0 errors, 0 skipped**, in
532.69 seconds, against fresh identity-verified disposable PostgreSQL **16.15**.
This includes 9 new Kitchen lifecycle checks, the existing account export/deletion
tests and all previously selected Kitchen/compatibility regressions. The focused
11-test rerun is a subset, not an additional count of unique tests. Both Kitchen
migration round trips and integrity checks passed; final database revision was
20261207_0027. All 11 handoff JSON examples validate against actual response/request
schemas, and all 8 Kitchen methods are registered in generated OpenAPI.

Final release preparation re-ran the 96 database-independent Kitchen checks and
validated the saved 546-test PostgreSQL report; the full database run was not
repeated for branch creation and documentation-only packaging changes.

The guarded runner disables `.env`/inherited
application configuration, verifies an explicit localhost nonce/cluster identity,
and runs only against a fresh disposable PostgreSQL container. It supports:

```sh
python -I -B tests/run_kitchen_stage1.py --offline
python -I -B tests/run_kitchen_stage1.py --manifest /absolute/disposable-manifest.json --lifecycle-only
python -I -B tests/run_kitchen_stage1.py --manifest /absolute/disposable-manifest.json --regressions --junitxml /absolute/report.xml
git diff --check
```

Syntax/import, migration history/checksums, secret-pattern scanning and original
working-tree preservation checks passed. These are scoped Kitchen plus selected
compatibility regressions, not a claim of every backend test or a live Linux build.

Production release remains blocked until artifact approval, verified target
migration compatibility, tested backup/recovery, an old-writer draining/maintenance
plan, target-environment build checks and approved staging smoke tests are complete.
No nutrition per-meal target or calorie/protein ranking should be promised by the
frontend; these remain separate product/API decisions. No deployment is performed
by completing this checklist.
