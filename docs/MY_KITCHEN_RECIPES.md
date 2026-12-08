# Cook From My Kitchen: Stage 4

This read-only catalog preview extends Grocery / My Kitchen. It does not generate
recipes, write recipes or plans, change image URLs, reserve ingredients, or deduct
stock. No new migration or dependency is required. Use the existing Stage 1–3
migrations through `20261207_0027`.

## API

`POST /api/v1/kitchen/recipes/preview` requires the existing authenticated Bearer
access token. Ownership comes exclusively from the authenticated user. Successful
responses use `Cache-Control: no-store`.

```json
{
  "meal_type": "dinner",
  "max_total_time_minutes": 30,
  "max_missing_ingredients": 2,
  "require_complete_nutrition": true,
  "limit": 20,
  "offset": 0
}
```

Meal type and cooking time are required. Meal type is exactly `breakfast`, `lunch`,
`snack`, or `dinner`; time is an integer from 0 through 240 minutes. The explicit
time overrides the profile time limit, matching existing candidate semantics.
Missing ingredients is exactly integer 0 or 2 (default 0). Completeness is a
boolean (default true). Limit is 1–100 (default 20); offset is 0–10000 (default 0).
Unknown fields, numeric strings, floats for integers, and boolean/numeric
coercions are rejected. The API does not accept owner IDs, ingredients supplied
by the client, substitutions, or custom nutrient-code exemptions.

The response uses the existing inventory pagination envelope with Kitchen-specific
candidate extensions. Example with one recipe and one missing ingredient (shortened
nutrient lists for illustration):

```json
{
  "items": [{
    "recipe_id": "10000000-0000-4000-8000-000000000001",
    "image_url": null,
    "name": "Carrot and rice",
    "servings": 2.0,
    "total_time_minutes": 20,
    "meal_tags": ["dinner"],
    "tags": ["dinner"],
    "required_equipment": ["stovetop"],
    "total_nutrition": [{"code": "calories", "name": "Calories", "amount": 400.0,
      "unit": "kcal", "complete": true, "missing_ingredient_count": 0}],
    "per_serving_nutrition": [{"code": "calories", "name": "Calories", "amount": 200.0,
      "unit": "kcal", "complete": true, "missing_ingredient_count": 0}],
    "nutrition_complete": true,
    "missing_nutrient_codes": [],
    "preference_match_count": 0,
    "matched_preference_food_names": [],
    "matched_preference_tags": [],
    "matched_ingredient_count": 1,
    "missing_ingredient_count": 1,
    "missing_ingredients": [{"food_id": "20000000-0000-4000-8000-000000000002", "name": "Rice"}]
  }],
  "total": 1,
  "limit": 20,
  "offset": 0,
  "matching_basis": "ingredient_availability",
  "quantity_limitation": "Matching uses ingredient availability only; sufficient ingredient quantities are not assessed.",
  "allergy_filtering_supported": true,
  "unsupported_allergies": [],
  "allergy_filtering_scope": "reviewed_ingredient_metadata_only",
  "allergy_limitation": "Cross-contact and medical safety are not assessed."
}
```

Actual nutrient arrays preserve all existing stored candidate values, units,
per-recipe and per-serving amounts, completeness flags, and missing-ingredient
counts. No total is recomputed or fabricated. `image_url` is returned exactly as
stored, including null. No image generation or storage configuration is involved.

## Matching and safety

1. Load the authenticated user's saved profile. Missing profile is an error.
2. Build the existing candidate context from that user's equipment, allergies,
   dietary restrictions, disliked and preferred foods, meal type, time and
   requested completeness policy.
3. Reject unsupported or blank/uninterpretable saved dietary restrictions for
   this endpoint. Supported restrictions are vegetarian, vegan, dairy_free,
   gluten_free, pescatarian and halal, including existing normalized aliases.
4. Read only that user's `available=true` Kitchen entries with a catalog food ID.
   Custom entries never match a catalog food by name.
5. Run the existing candidate safety predicate on each active, time/meal-filtered
   catalog recipe. It enforces equipment, all supported dietary tags, allergies
   with reviewed ingredient metadata, dislikes, and nutrition completeness.
6. Exclude recipes without any ingredient rows, even in relaxed nutrition mode.
   For each other eligible recipe let R be distinct recipe ingredient food IDs
   and A be available Kitchen food IDs. Missing is `R - A`; matched count is
   `|R| - |R - A|`. Include only when missing count is <= the selected 0/2 bound.
7. Order by PostgreSQL `lower(recipe.name)`, then UUID; count all matches before
   applying offset/limit. Missing ingredients use lower(name), UUID ordering.

Oil, seasonings and staples count normally. Duplicate references count once.
Empty inventory produces no all-available matches; 2-extra mode may correctly
return recipes with one or two ingredients, all explicitly reported as missing.
No substitution, quantity sufficiency, nutrition-target fit, or medical safety
is inferred. Preview is advisory: inventory/profile/catalog may change after it.

Unsupported allergies preserve the existing candidate behavior: HTTP 200 with no
matches, `allergy_filtering_supported=false`, and `unsupported_allergies`.
Known allergies require reviewed, valid allergen metadata on every ingredient;
unknown or conflicting metadata excludes the recipe. This cannot assess
cross-contact or independently verify the correctness of catalog dietary tags.

Completeness defaults true and requires all 16 canonical nutrient rows to exist
and be marked complete. Explicit false allows incomplete recipes without
relaxing the other filters. Missing rows remain absent in the arrays (not zero).
For Kitchen only, absent canonical nutrient codes also appear in
`missing_nutrient_codes` and make `nutrition_complete=false`; this avoids the
legacy flag's vacuous completeness when there are no nutrient rows. The legacy
candidate endpoint, including its default completeness=false, is unchanged.

## Errors and operational bounds

Use the existing `{ "error": { "code", "message", "details" } }` envelope:

| Status | Code | Meaning |
| --- | --- | --- |
| 401 | Existing authentication codes | Missing, invalid, expired or revoked JWT |
| 404 | PROFILE_NOT_FOUND | No saved profile for the authenticated user |
| 422 | VALIDATION_ERROR | Invalid body/field types, bounds, unknown fields |
| 422 | UNSUPPORTED_KITCHEN_DIETARY_RESTRICTIONS | Some saved restrictions cannot be interpreted; no recipes returned |
| 503 | KITCHEN_RECIPE_PREVIEW_UNAVAILABLE | Database read failed or timed out; sanitized, Retry-After: 1 |

The service sets transaction-local 2-second lock and 5-second statement timeouts.
There are no write locks, commits, process-local caches, or automatic retries.
These bounds do not replace existing pool/connection-establishment behavior.
Recipes and their ingredient/Food, tag, equipment and nutrient relationships are
eager-loaded in batches of 100; only the response page is retained. A full eligible
catalog scan is still necessary for an exact total; statement timeouts are not
a single overall request deadline. Large catalogs should be profiled before
adding query/index optimizations. No N+1 per-recipe loading is intended.

## Verification

Run database-independent schemas, algorithm checks, metadata/migration checksum
checks, and the unauthenticated route with:

```sh
/Users/macbookpro/Documents/Kcalm/.venv/bin/python -I -B tests/run_kitchen_stage1.py --offline
```

The runner disables `.env` and inherited application settings. Integration tests
require its explicitly provisioned localhost PostgreSQL manifest and nonce marker;
they must never run against a production or implicit database:

```sh
/Users/macbookpro/Documents/Kcalm/.venv/bin/python -I -B tests/run_kitchen_stage1.py --manifest /absolute/path/to/disposable-manifest.json --regressions
```

Integration coverage includes all Stage 1–3 suites, Kitchen matching/filtering,
pagination and batching, ownership, legacy candidate compatibility and selected
existing Grocery/Foods/Recipes/export regressions. Offline algorithm tests use
transient catalog objects and do not prove PostgreSQL query execution.

Stage 5 integration/export work is separate; this stage does not change account
export allowlists, existing JWT authentication, meal planning or consumption.
