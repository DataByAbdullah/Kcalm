"""Run Kitchen checks without ever selecting a database from .env.

Use --offline for metadata/schema checks. PostgreSQL checks require an explicit local
disposable database manifest and an independently provisioned nonce marker.
"""
import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from uuid import UUID


ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--offline", action="store_true")
    choice.add_argument("--manifest", type=Path)
    parser.add_argument("--regressions", action="store_true")
    parser.add_argument("--lifecycle-only", action="store_true", help="Run account export/deletion integration checks only.")
    parser.add_argument("--junitxml", type=Path, help="Write test results to an explicit report path.")
    parser.add_argument("--rebuild-kitchen", action="store_true",
                        help="Drop/recreate only Kitchen tables in the verified disposable test database.")
    args = parser.parse_args()
    if args.offline and (args.regressions or args.rebuild_kitchen or args.lifecycle_only):
        parser.error("Database options require the explicitly isolated PostgreSQL manifest.")
    if args.lifecycle_only and args.regressions:
        parser.error("Choose the focused lifecycle checks or the full regression selection.")

    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT))
    from app.core.config import Settings
    # Settings construction and app/database imports happen only after these
    # changes. No environment file is read, including by migration configuration.
    Settings.model_config["env_file"] = None
    for key in list(os.environ):
        if key.lower() in Settings.model_fields:
            del os.environ[key]
    os.environ["APP_ENV"] = "test"
    os.environ["JWT_SECRET"] = "kitchen-isolated-tests-only-not-an-application-secret"
    os.environ["PASSWORD_RESET_DISPATCHER_ENABLED"] = "false"
    os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    os.environ.pop("PYTEST_ADDOPTS", None)
    os.environ.pop("PYTEST_PLUGINS", None)
    from sqlalchemy import URL
    if args.offline:
        url = URL.create("postgresql+psycopg", username="kcalm_kitchen", host="127.0.0.1",
                         port=1, database="kcalm_kitchen_offline")
    else:
        manifest = json.loads(args.manifest.resolve().read_text())
        nonce = UUID(manifest["nonce"])
        unique_target = manifest.get("database") == "kitchen_verify_" + nonce.hex
        legacy_target = (manifest.get("database") == "kcalm_kitchen_stage1"
                         and "username" not in manifest and "password" not in manifest)
        if (manifest.get("host") != "127.0.0.1" or not (unique_target or legacy_target)
                or type(manifest.get("port")) is not int or not 1024 <= manifest["port"] <= 65535
                or str(nonce) != manifest["nonce"]):
            parser.error("An explicit localhost disposable Kitchen database manifest is required.")
        username = manifest.get("username", "kcalm_kitchen")
        password = manifest.get("password")
        if unique_target and (
            username != "kitchen_user_" + nonce.hex
            or not isinstance(password, str) or not 43 <= len(password) <= 128
            or not str(manifest.get("system_identifier", "")).isdigit()
        ):
            parser.error("Unique disposable database credentials and instance identity are required.")
        import psycopg
        # This is the first database connection. Check the pre-existing guard
        # before importing app.core.database or running any migrations/fixtures.
        try:
            with psycopg.connect(host=manifest["host"], port=manifest["port"],
                                 dbname=manifest["database"], user=username, password=password,
                                 connect_timeout=3, options="-c statement_timeout=3000 -c lock_timeout=1000") as conn:
                if conn.execute("SELECT current_database(), current_user").fetchone() != (manifest["database"], username):
                    parser.error("Disposable database ownership mismatch; no tests were run.")
                if unique_target:
                    identity = conn.execute("SELECT system_identifier::text FROM pg_control_system()").fetchone()[0]
                    if identity != manifest["system_identifier"]:
                        parser.error("Disposable PostgreSQL instance mismatch; no tests were run.")
                row = conn.execute("SELECT nonce FROM public.kitchen_test_guard").fetchall()
                if row != [(manifest["nonce"],)]:
                    parser.error("Disposable database guard mismatch; no tests were run.")
        except psycopg.Error:
            parser.error("Disposable database could not be verified; no tests were run.")
        url = URL.create("postgresql+psycopg", username=username, password=password, host=manifest["host"],
                         port=manifest["port"], database=manifest["database"], query={"connect_timeout": "3"})
        os.environ["KCALM_KITCHEN_TEST_NONCE"] = manifest["nonce"]
        os.environ["KCALM_KITCHEN_TEST_DATABASE"] = manifest["database"]
        os.environ["KCALM_KITCHEN_TEST_USERNAME"] = username
    os.environ["DATABASE_URL"] = url.render_as_string(hide_password=False)

    import pytest
    report_args = ["--junitxml=" + str(args.junitxml.resolve())] if args.junitxml else []
    # Empty cwd also prevents child processes from finding a repository .env.
    with TemporaryDirectory(prefix="kcalm-kitchen-test-cwd-") as cwd:
        os.chdir(cwd)
        if args.offline:
            return pytest.main(["-q", "-p", "no:cacheprovider", "--tb=short",
                                "--confcutdir=" + str(ROOT / "tests/kitchen"),
                                str(ROOT / "tests/kitchen/test_metadata.py"),
                                str(ROOT / "tests/kitchen/test_schemas.py"),
                                str(ROOT / "tests/kitchen/test_transfer_schemas.py"),
                                str(ROOT / "tests/kitchen/test_recipe_schemas.py"),
                                str(ROOT / "tests/kitchen/test_recipe_offline.py"), *report_args])
        from alembic import command
        from alembic.config import Config
        config = Config(str(ROOT / "alembic.ini"))
        config.set_main_option("script_location", str(ROOT / "alembic"))
        if args.rebuild_kitchen:
            from alembic.migration import MigrationContext
            from app.core.database import engine
            with engine.connect() as conn:
                revision = MigrationContext.configure(conn).get_current_revision()
            if revision not in {"20261207_0026", "20261207_0027"}:
                parser.error("Kitchen rebuild requires the exact Kitchen test migration head.")
            command.downgrade(config, "20261120_0025")
        command.upgrade(config, "head")
        paths = [ROOT / "tests/kitchen", ROOT / "tests/test_migration_integrity.py"]
        if args.lifecycle_only:
            paths = [ROOT / "tests/kitchen/test_account_lifecycle.py", ROOT / "tests/test_user_export.py",
                     ROOT / "tests/test_delete_account.py"]
        if args.regressions:
            paths += [ROOT / ("tests/" + name) for name in (
                "test_grocery_lists.py", "test_grocery_progress.py", "test_foods.py",
                "test_recipes.py", "test_recipe_candidates.py", "test_user_export.py", "test_delete_account.py",
                "test_auth.py", "test_auth_hardening.py", "test_admin_authorization.py",
                "test_dietary_support.py", "test_nutrition.py", "test_intake_nutrients.py",
                "test_user_profile.py", "test_meal_plan_consumption.py", "test_profile_plan_invalidation.py",
            )]
        return pytest.main(["-q", "-p", "no:cacheprovider", "--tb=short", *map(str, paths), *report_args])


if __name__ == "__main__":
    raise SystemExit(main())
