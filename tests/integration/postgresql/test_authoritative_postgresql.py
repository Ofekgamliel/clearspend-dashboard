from __future__ import annotations

import os
from io import BytesIO
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator
from unittest.mock import patch
from zoneinfo import ZoneInfo

import psycopg
from psycopg import sql
from psycopg.errors import InsufficientPrivilege
from psycopg.rows import dict_row

from clearspend.database.connection import database_transaction
from clearspend.database.postgresql import PostgreSQLConnection, PostgreSQLPool
from clearspend.database.postgresql_backup import (
    EXPECTED_CLEARSPEND_TABLES,
    PostgreSQLBackupConfiguration,
)
from clearspend.database.postgresql_migration_runner import (
    inspect_postgresql_schema,
    migrate_postgresql,
)
from clearspend.database.postgresql_migrations import DEFAULT_POSTGRESQL_MIGRATIONS
from clearspend.database.postgresql_provisioning import (
    API_ROLES,
    bootstrap_postgresql_runtime_role,
    provision_postgresql,
)
from clearspend.database.settings import PostgreSQLSettings
from clearspend.events.queries import events_payload
from clearspend.http.imports import commit_staged_import, process_import_uploads
from clearspend.http.multipart import UploadedFile
from clearspend.observations.payloads import observations_payload
from clearspend.recurring.queries import upcoming_payload
from clearspend.reporting.dashboard import dashboard_payload
from clearspend.staging.service import commit_staged_statement_postgresql
from clearspend.transactions.queries import transactions_payload
from clearspend.transactions.service import (
    save_transaction_adjustment,
    save_transaction_category,
)
from tests.synthetic.browser_seed import create_browser_statement


POSTGRES_HOST = os.environ.get("CLEARSPEND_TEST_POSTGRES_HOST", "")
POSTGRES_PORT = int(os.environ.get("CLEARSPEND_TEST_POSTGRES_PORT", "5432"))
POSTGRES_DATABASE = os.environ.get("CLEARSPEND_TEST_POSTGRES_DATABASE", "postgres")
POSTGRES_ADMIN_PASSWORD = os.environ.get("CLEARSPEND_TEST_POSTGRES_ADMIN_PASSWORD", "")
POSTGRES_RUNTIME_PASSWORD = os.environ.get("CLEARSPEND_TEST_POSTGRES_RUNTIME_PASSWORD", "")


class LocalPostgreSQLPool(PostgreSQLPool):
    """Use the production adapter against an isolated non-TLS CI service."""

    def __init__(self, user: str, password: str) -> None:
        settings = PostgreSQLSettings(
            host=POSTGRES_HOST,
            port=POSTGRES_PORT,
            database=POSTGRES_DATABASE,
            user=user,
            ssl_root_certificate=Path("unused-in-isolated-ci.crt"),
            keychain_service="unused-in-isolated-ci",
            keychain_account=user,
        )
        super().__init__(settings, password_loader=lambda service, account: password)
        self._test_password = password

    @contextmanager
    def connection(self) -> Iterator[PostgreSQLConnection]:
        with psycopg.connect(
            host=self.settings.host,
            port=self.settings.port,
            dbname=self.settings.database,
            user=self.settings.user,
            password=self._test_password,
            row_factory=dict_row,
        ) as connection:
            yield PostgreSQLConnection(connection)


@unittest.skipUnless(
    POSTGRES_HOST and POSTGRES_ADMIN_PASSWORD and POSTGRES_RUNTIME_PASSWORD,
    "Disposable PostgreSQL integration environment is not configured",
)
class AuthoritativePostgreSQLIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.admin_pool = LocalPostgreSQLPool("postgres", POSTGRES_ADMIN_PASSWORD)
        cls._create_supabase_api_roles()
        cls.bootstrap = bootstrap_postgresql_runtime_role(
            cls.admin_pool,
            POSTGRES_RUNTIME_PASSWORD,
            salt_factory=lambda size: bytes(range(size)),
        )
        cls.provisioning = provision_postgresql(
            cls.admin_pool,
            POSTGRES_RUNTIME_PASSWORD,
            salt_factory=lambda size: bytes(range(size)),
        )
        cls.initial_migration = migrate_postgresql(
            cls.admin_pool,
            migrations=DEFAULT_POSTGRESQL_MIGRATIONS[:4],
        )
        with cls._admin_connection() as connection:
            import_id = connection.execute(
                """INSERT INTO clearspend.imports(
                original_name,source_path,byte_hash,source_format,status,imported_at
                ) VALUES(%s,%s,%s,%s,%s,%s) RETURNING id""",
                (
                    "legacy-numeric.xlsx", "legacy-numeric.xlsx", "legacy-numeric-hash",
                    ".xlsx", "imported", "2030-01-15T10:00:00+00:00",
                ),
            ).fetchone()["id"]
            connection.execute(
                """INSERT INTO clearspend.transactions(
                transaction_key,base_key,occurrence,provider,card_last4,source_sheet,
                transaction_date,billing_month,billing_month_source,merchant_raw,
                merchant_normalized,charged_amount,charged_currency,exchange_rate,
                first_import_id,created_at
                ) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    "legacy-numeric", "legacy-numeric", 1, "synthetic", "0001",
                    "synthetic-sheet", "2030-01-10", "2030-01", "statement",
                    "Synthetic Legacy Numeric", "synthetic legacy numeric", "0.10",
                    "ILS", "4.123456", import_id, "2030-01-15T10:00:00+00:00",
                ),
            )
        cls.migration = migrate_postgresql(cls.admin_pool)
        with cls._admin_connection() as connection:
            cls.converted_legacy_values = connection.execute(
                """SELECT charged_amount::TEXT charged_amount,
                exchange_rate::TEXT exchange_rate
                FROM clearspend.transactions WHERE transaction_key=%s""",
                ("legacy-numeric",),
            ).fetchone()
        cls.runtime_pool = LocalPostgreSQLPool(
            "clearspend_app",
            POSTGRES_RUNTIME_PASSWORD,
        )

    @classmethod
    def _admin_connection(cls):
        return psycopg.connect(
            host=POSTGRES_HOST,
            port=POSTGRES_PORT,
            dbname=POSTGRES_DATABASE,
            user="postgres",
            password=POSTGRES_ADMIN_PASSWORD,
            row_factory=dict_row,
        )

    @classmethod
    def _create_supabase_api_roles(cls) -> None:
        with cls._admin_connection() as connection:
            for role in API_ROLES:
                if role == "PUBLIC":
                    continue
                present = connection.execute(
                    "SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname=%s) AS present",
                    (role,),
                ).fetchone()["present"]
                if not present:
                    connection.execute(
                        sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role))
                    )

    def setUp(self) -> None:
        self._clear_application_rows()

    def tearDown(self) -> None:
        self._clear_application_rows()

    def _clear_application_rows(self) -> None:
        tables = sorted(EXPECTED_CLEARSPEND_TABLES - {"schema_migrations"})
        identifiers = sql.SQL(", ").join(
            sql.Identifier("clearspend", table) for table in tables
        )
        with self._admin_connection() as connection:
            connection.execute(
                sql.SQL("TRUNCATE TABLE {} RESTART IDENTITY CASCADE").format(
                    identifiers
                )
            )

    def _seed_transaction(self) -> int:
        with database_transaction(self.runtime_pool) as connection:
            import_id = connection.execute(
                """INSERT INTO imports(
                original_name,source_path,byte_hash,source_format,provider,
                card_last4,status,parsed_rows,inserted_rows,imported_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?) RETURNING id""",
                (
                    "synthetic-ci.xlsx",
                    "synthetic-ci.xlsx",
                    "synthetic-ci-byte-hash",
                    ".xlsx",
                    "synthetic",
                    "0001",
                    "imported",
                    1,
                    1,
                    "2030-01-15T10:00:00+00:00",
                ),
            ).fetchone()["id"]
            return int(
                connection.execute(
                    """INSERT INTO transactions(
                    transaction_key,base_key,occurrence,provider,card_last4,
                    source_sheet,transaction_date,billing_month,
                    billing_month_source,merchant_raw,merchant_normalized,
                    charged_amount,charged_currency,provider_category,
                    first_import_id,created_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) RETURNING id""",
                    (
                        "synthetic-ci-transaction",
                        "synthetic-ci-base",
                        1,
                        "synthetic",
                        "0001",
                        "synthetic-sheet",
                        "2030-01-10",
                        "2030-01",
                        "statement",
                        "Synthetic CI Merchant",
                        "synthetic ci merchant",
                        "125.00",
                        "ILS",
                        "Household",
                        import_id,
                        "2030-01-15T10:00:00+00:00",
                    ),
                ).fetchone()["id"]
            )

    @staticmethod
    def _analysis(coverage: list[dict] | None = None) -> dict:
        return {
            "possible_duplicates": [],
            "merchants": [],
            "pending_transactions": [],
            "files": [{"coverage": coverage or []}],
        }

    @staticmethod
    def _backup_configuration() -> PostgreSQLBackupConfiguration:
        return PostgreSQLBackupConfiguration(
            Path(tempfile.gettempdir()) / "clearspend-ci-backups",
            "synthetic-ci-keychain",
            "synthetic-ci-archive",
        )

    def test_provisioning_and_all_migrations_are_real_and_repeatable(self) -> None:
        self.assertTrue(self.bootstrap.role_created)
        self.assertFalse(self.provisioning.role_created)
        self.assertEqual(self.initial_migration.applied_versions, (1, 2, 3, 4))
        self.assertEqual(self.migration.applied_versions, (5,))
        self.assertEqual(
            self.converted_legacy_values,
            {"charged_amount": "0.10", "exchange_rate": "4.123456"},
        )
        status = inspect_postgresql_schema(self.admin_pool)
        self.assertEqual((status.state, status.version), ("versioned", 5))
        second = migrate_postgresql(self.admin_pool)
        self.assertEqual(second.applied_versions, ())
        self.assertEqual(second.ending_version, 5)

        with self._admin_connection() as connection:
            numeric_columns = connection.execute(
                """SELECT table_name,column_name,data_type
                FROM information_schema.columns
                WHERE table_schema='clearspend' AND data_type='numeric'"""
            ).fetchall()
        self.assertEqual(
            {(row["table_name"], row["column_name"]) for row in numeric_columns},
            {
                ("transactions", "charged_amount"),
                ("transactions", "original_amount"),
                ("transactions", "exchange_rate"),
                ("transaction_spending_adjustments", "reimbursed_amount"),
                ("income_entries", "amount"),
                ("events", "budget"),
                ("import_coverage", "official_total"),
            },
        )

    def test_runtime_role_reads_writes_and_cannot_create_schema_objects(self) -> None:
        transaction_id = self._seed_transaction()

        category = save_transaction_category(
            self.runtime_pool,
            transaction_id,
            "Synthetic reviewed category",
            "",
        )
        adjustment = save_transaction_adjustment(
            self.runtime_pool,
            transaction_id,
            25,
            "2030-01-20",
            "Synthetic CI reimbursement",
        )
        payload = transactions_payload(
            self.runtime_pool,
            "all",
            "all",
            complete_history=True,
        )

        self.assertEqual(category["status"], "saved")
        self.assertEqual(adjustment["status"], "saved")
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["transactions"][0]["category"], "Synthetic reviewed category")
        self.assertEqual(payload["transactions"][0]["personal_amount"], 100.0)

        with self.runtime_pool.connection() as connection:
            with self.assertRaises(InsufficientPrivilege):
                connection.execute("CREATE TABLE clearspend.forbidden_ci_table(id INTEGER)")
            connection.rollback()

    def test_numeric_values_preserve_dashboard_and_observation_contracts(self) -> None:
        self._seed_transaction()
        with database_transaction(self.runtime_pool) as connection:
            import_id = connection.execute(
                "SELECT id FROM imports ORDER BY id LIMIT 1"
            ).fetchone()["id"]
            for suffix, amount in (("decimal-a", "0.10"), ("decimal-b", "0.20")):
                connection.execute(
                    """INSERT INTO transactions(
                    transaction_key,base_key,occurrence,provider,card_last4,
                    source_sheet,transaction_date,billing_month,billing_month_source,
                    merchant_raw,merchant_normalized,charged_amount,charged_currency,
                    provider_category,first_import_id,created_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        suffix, suffix, 1, "synthetic", "0001", "synthetic-sheet",
                        "2030-01-11", "2030-01", "statement", "Synthetic Decimal",
                        "synthetic decimal", amount, "ILS", "Household", import_id,
                        "2030-01-15T10:00:00+00:00",
                    ),
                )
            income_import_id = connection.execute(
                """INSERT INTO income_imports(
                original_name,source_path,byte_hash,source_format,status,
                parsed_rows,inserted_rows,imported_at
                ) VALUES(?,?,?,?,?,?,?,?) RETURNING id""",
                (
                    "synthetic-income.xlsx", "synthetic-income.xlsx", "income-hash",
                    ".xlsx", "imported", 1, 1, "2030-01-15T10:00:00+00:00",
                ),
            ).fetchone()["id"]
            connection.execute(
                """INSERT INTO income_entries(
                month,source_name,amount,entry_key,first_import_id,created_at
                ) VALUES(?,?,?,?,?,?)""",
                (
                    "2030-01", "Synthetic income", "1000.1234", "income-entry",
                    income_import_id, "2030-01-15T10:00:00+00:00",
                ),
            )

        dashboard = dashboard_payload(self.runtime_pool, "all", "all")
        monthly_dashboard = dashboard_payload(
            self.runtime_pool, "month", "all", "2030-01"
        )
        observations = observations_payload(
            self.runtime_pool,
            period="all",
            card="all",
        )

        self.assertEqual(dashboard["metrics"]["spent"], 125.3)
        self.assertEqual(dashboard["income_summary"]["income"], 1000.12)
        self.assertEqual(monthly_dashboard["purchase_activity_summary"]["total"], 125.3)
        self.assertEqual(observations["period"], "all")
        self.assertEqual(observations["selectedCard"], "all")

    def test_upcoming_forecast_uses_postgresql_runtime_contract(self) -> None:
        with database_transaction(self.runtime_pool) as connection:
            import_id = connection.execute(
                """INSERT INTO imports(
                original_name,source_path,byte_hash,source_format,provider,
                card_last4,status,parsed_rows,inserted_rows,imported_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?) RETURNING id""",
                (
                    "upcoming-ci.xlsx", "upcoming-ci.xlsx", "upcoming-ci-hash",
                    ".xlsx", "synthetic", "0001", "imported", 5, 5,
                    "2030-04-15T10:00:00+00:00",
                ),
            ).fetchone()["id"]
            connection.execute(
                """INSERT INTO recurring_profiles(
                canonical_group_id,display_name,verdict,recurring_type,cadence,
                cadence_months,lifecycle_status,updated_at
                ) VALUES(?,?,?,?,?,?,?,?)""",
                (
                    "postgres-upcoming", "PostgreSQL Upcoming", "recurring",
                    "Fixed recurring", "Monthly", 1, "active",
                    "2030-04-15T10:00:00+00:00",
                ),
            )
            connection.execute(
                """INSERT INTO recurring_profile_members(
                canonical_group_id,merchant_normalized,included,updated_at
                ) VALUES(?,?,?,?)""",
                (
                    "postgres-upcoming", "postgres upcoming", True,
                    "2030-04-15T10:00:00+00:00",
                ),
            )
            connection.execute(
                """INSERT INTO recurring_profiles(
                canonical_group_id,display_name,verdict,recurring_type,cadence,
                cadence_months,lifecycle_status,updated_at
                ) VALUES(?,?,?,?,?,?,?,?)""",
                (
                    "postgres-unresolved", "PostgreSQL Unresolved", "recurring",
                    "Fixed recurring", "Custom", 1, "active",
                    "2030-04-15T10:00:00+00:00",
                ),
            )
            connection.execute(
                """INSERT INTO recurring_profile_members(
                canonical_group_id,merchant_normalized,included,updated_at
                ) VALUES(?,?,?,?)""",
                (
                    "postgres-unresolved", "postgres unresolved", True,
                    "2030-04-15T10:00:00+00:00",
                ),
            )
            rows = [
                ("pg-upcoming-jan", "2030-01-10", None, "2030-01", "postgres upcoming", "100.00"),
                ("pg-upcoming-feb", "2030-02-10", None, "2030-02", "postgres upcoming", "100.00"),
                ("pg-upcoming-mar", "2030-03-10", None, "2030-03", "postgres upcoming", "100.00"),
                ("pg-upcoming-apr", "2030-03-29", "2030-04-12", "2030-04", "postgres upcoming", "110.00"),
                ("pg-unresolved-mar", "2030-03-11", None, "2030-03", "postgres unresolved", "25.00"),
            ]
            for key, transaction_date, billing_date, billing_month, merchant, amount in rows:
                connection.execute(
                    """INSERT INTO transactions(
                    transaction_key,base_key,occurrence,provider,card_last4,
                    source_sheet,transaction_date,billing_date,billing_month,
                    billing_month_source,merchant_raw,merchant_normalized,
                    charged_amount,charged_currency,provider_category,
                    first_import_id,created_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        key, f"base-{key}", 1, "synthetic", "0001",
                        "synthetic-sheet", transaction_date, billing_date,
                        billing_month, "statement", merchant.title(), merchant,
                        amount, "ILS", "Subscriptions", import_id,
                        "2030-04-15T10:00:00+00:00",
                    ),
                )

        clock = lambda: datetime(
            2030, 4, 15, 10, tzinfo=ZoneInfo("Asia/Jerusalem")
        )
        payload = upcoming_payload(self.runtime_pool, "all", clock=clock)
        wrong_card = upcoming_payload(
            self.runtime_pool, "synthetic:9999", clock=clock,
        )

        april = payload["months"][0]
        self.assertEqual(april["confirmed_total"], 110)
        self.assertEqual(april["payments"][0]["expected_date"], "2030-04-12")
        self.assertEqual(payload["months"][1]["forecast_total"], 100)
        self.assertEqual(payload["unresolved"][0]["reason"], "unsupported_cadence")
        self.assertTrue(april["payments"][0]["occurrence_id"].startswith("occurrence_"))
        self.assertNotIn("pg-upcoming-apr", repr(payload))
        self.assertTrue(all(not month["payments"] for month in wrong_card["months"]))
        self.assertEqual(wrong_card["unresolved"], [])

    def test_events_bulk_load_memberships_through_runtime_role(self) -> None:
        first_transaction_id = self._seed_transaction()
        with database_transaction(self.runtime_pool) as connection:
            import_id = connection.execute(
                "SELECT id FROM imports ORDER BY id LIMIT 1"
            ).fetchone()["id"]
            second_transaction_id = connection.execute(
                """INSERT INTO transactions(
                transaction_key,base_key,occurrence,provider,card_last4,
                source_sheet,transaction_date,billing_month,billing_month_source,
                merchant_raw,merchant_normalized,charged_amount,charged_currency,
                provider_category,first_import_id,created_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) RETURNING id""",
                (
                    "second-event-transaction", "second-event-base", 1,
                    "synthetic", "0002", "synthetic-sheet", "2030-01-11",
                    "2030-01", "statement", "Second Synthetic Merchant",
                    "second synthetic merchant", "75.00", "ILS", "Travel",
                    import_id, "2030-01-15T10:00:00+00:00",
                ),
            ).fetchone()["id"]
            for event_id, name, transaction_id in (
                ("synthetic-event-a", "Synthetic Event A", first_transaction_id),
                ("synthetic-event-b", "Synthetic Event B", second_transaction_id),
            ):
                connection.execute(
                    """INSERT INTO events(
                    id,name,event_type,start_date,end_date,status,created_at,updated_at
                    ) VALUES(?,?,?,?,?,?,?,?)""",
                    (
                        event_id, name, "other", "2030-01-01", "2030-01-31",
                        "completed", "2030-01-15T10:00:00+00:00",
                        "2030-01-15T10:00:00+00:00",
                    ),
                )
                connection.execute(
                    """INSERT INTO event_transactions(transaction_id,event_id,assigned_at)
                    VALUES(?,?,?)""",
                    (
                        transaction_id, event_id,
                        "2030-01-15T10:00:00+00:00",
                    ),
                )

        payload = events_payload(self.runtime_pool, "month", "all", "2030-01")

        self.assertEqual([item["name"] for item in payload["events"]], [
            "Synthetic Event A", "Synthetic Event B",
        ])
        self.assertEqual(
            [item["total_amount"] for item in payload["events"]], [125.0, 75.0]
        )
        self.assertTrue(all(len(item["transactions"]) == 1 for item in payload["events"]))

    def test_supabase_api_roles_have_no_private_schema_access(self) -> None:
        with self._admin_connection() as connection:
            rows = connection.execute(
                """SELECT role.rolname,
                has_schema_privilege(role.rolname,'clearspend','USAGE') AS can_use,
                has_schema_privilege(role.rolname,'clearspend','CREATE') AS can_create
                FROM pg_roles role
                WHERE role.rolname=ANY(%s)
                ORDER BY role.rolname""",
                ([role for role in API_ROLES if role != "PUBLIC"],),
            ).fetchall()
            exposed = connection.execute(
                """SELECT grantee,table_name,privilege_type
                FROM information_schema.table_privileges
                WHERE table_schema='clearspend'
                AND grantee=ANY(%s)""",
                (["PUBLIC", *[role for role in API_ROLES if role != "PUBLIC"]],),
            ).fetchall()

        self.assertEqual(len(rows), 3)
        self.assertTrue(all(not row["can_use"] and not row["can_create"] for row in rows))
        self.assertEqual(exposed, [])
        for role in (role for role in API_ROLES if role != "PUBLIC"):
            with self._admin_connection() as connection:
                connection.execute(
                    sql.SQL("SET ROLE {}").format(sql.Identifier(role))
                )
                with self.assertRaises(InsufficientPrivilege):
                    connection.execute("SELECT COUNT(*) FROM clearspend.transactions")
                connection.rollback()

    def test_reviewed_import_commits_against_real_postgresql(self) -> None:
        source = create_browser_statement()
        self.addCleanup(source.unlink, missing_ok=True)
        result = commit_staged_statement_postgresql(
            self.runtime_pool,
            self._backup_configuration(),
            {"uploads": [{"filename": "synthetic-ci-import.xlsx", "path": source}]},
            [],
            [],
            self._analysis(),
            backup_creator=lambda *args, **kwargs: Path("synthetic-ci-backup.dump.enc"),
        )

        with self.runtime_pool.connection() as connection:
            imported = connection.execute(
                """SELECT original_name,source_path,error_message
                FROM imports WHERE status='imported'"""
            ).fetchone()
            transaction = connection.execute(
                "SELECT source_payload FROM transactions"
            ).fetchone()

        self.assertEqual(result["status"], "committed")
        self.assertEqual(imported["original_name"], "synthetic-ci-import.xlsx")
        self.assertEqual(imported["source_path"], "synthetic-ci-import.xlsx")
        self.assertIsNone(imported["error_message"])
        self.assertIsNone(transaction["source_payload"])

    def test_failed_reviewed_import_rolls_back_every_real_write(self) -> None:
        source = create_browser_statement()
        self.addCleanup(source.unlink, missing_ok=True)
        with self.assertRaises(KeyError):
            commit_staged_statement_postgresql(
                self.runtime_pool,
                self._backup_configuration(),
                {"uploads": [{"filename": "synthetic-ci-rollback.xlsx", "path": source}]},
                [],
                [],
                self._analysis([{}]),
                backup_creator=lambda *args, **kwargs: Path(
                    "synthetic-ci-backup.dump.enc"
                ),
            )

        with self.runtime_pool.connection() as connection:
            imports = connection.execute(
                "SELECT COUNT(*) AS count FROM imports"
            ).fetchone()["count"]
            transactions = connection.execute(
                "SELECT COUNT(*) AS count FROM transactions"
            ).fetchone()["count"]
        self.assertEqual((imports, transactions), (0, 0))

    def test_staged_recurring_alias_approval_commits_with_the_statement(self) -> None:
        group = "synthetic browser legacy"
        revision = "2030-11-15T10:00:00+00:00"
        transaction_id = self._seed_transaction()
        with database_transaction(self.runtime_pool) as connection:
            connection.execute(
                """UPDATE transactions SET merchant_normalized=?,merchant_raw=?,provider='isracard',
                card_last4='0003',charged_amount=300,charged_currency='ILS',
                transaction_date='2030-10-10',billing_month='2030-10' WHERE id=?""",
                (group, "Synthetic Browser Legacy", transaction_id),
            )
            connection.execute(
                """INSERT INTO transactions(transaction_key,base_key,occurrence,provider,card_last4,source_sheet,
                transaction_date,billing_month,merchant_raw,merchant_normalized,
                charged_amount,charged_currency,first_import_id,created_at)
                SELECT 'pg-recurring-nov','pg-recurring-nov',1,provider,card_last4,source_sheet,
                '2030-11-10','2030-11',merchant_raw,merchant_normalized,
                charged_amount,charged_currency,first_import_id,created_at FROM transactions WHERE id=?""",
                (transaction_id,),
            )
            connection.execute(
                """INSERT INTO recurring_profiles(canonical_group_id,display_name,verdict,recurring_type,
                cadence,cadence_months,lifecycle_status,updated_at)
                VALUES(?,?,'recurring','Fixed recurring','Monthly',1,'active',?)""",
                (group, "Synthetic Browser Legacy", revision),
            )
            connection.execute(
                """INSERT INTO recurring_profile_members(canonical_group_id,merchant_normalized,included,updated_at)
                VALUES(?,?,TRUE,?)""", (group, group, revision),
            )

        source = create_browser_statement()
        self.addCleanup(source.unlink, missing_ok=True)
        with tempfile.TemporaryDirectory() as directory:
            staged = {}
            preview, status = process_import_uploads(
                self.runtime_pool, staged, [UploadedFile(source.name, BytesIO(source.read_bytes()))],
                local_state_directory=Path(directory),
            )
            self.assertEqual(status, 200)
            merchant = preview["merchants"][0]
            option = merchant["recurring_options"][group]
            self.assertTrue(option["suggested"])
            request = {
                "batch_id": preview["batch_id"],
                "decisions": [{
                    "merchant_normalized": merchant["merchant_normalized"],
                    "canonical_group_id": group, "display_name": "Synthetic Browser Legacy",
                    "resolution": "link", "scope": "exact", "category": "Utilities",
                    "recurring_membership": {"mode": "suggested", "revision": option["revision"]},
                }],
            }
            with patch("clearspend.staging.service.create_verified_postgresql_backup",
                       return_value=Path("synthetic-backup.dump.enc")) as backup:
                result, status = commit_staged_import(
                    self.runtime_pool, staged, request, postgresql_backup=self._backup_configuration(),
                )
            backup.assert_called_once()
            self.assertEqual(status, 200)
            self.assertEqual(result["results"][0]["inserted"], 1)
            self.assertEqual(staged, {})

        forecast = upcoming_payload(
            self.runtime_pool, "all", clock=lambda: datetime(2030, 12, 15, tzinfo=ZoneInfo("Asia/Jerusalem")),
        )
        december, january, _ = forecast["months"]
        self.assertEqual((december["confirmed_total"], december["forecast_total"]), (300, 0))
        self.assertEqual(len(december["payments"]), 1)
        self.assertEqual(january["forecast_total"], 300)


if __name__ == "__main__":
    unittest.main()
