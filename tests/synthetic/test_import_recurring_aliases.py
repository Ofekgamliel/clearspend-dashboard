from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from openpyxl import Workbook

from clearspend.recurring.queries import upcoming_payload
from clearspend.staging.analysis import analyze_staged_files
from clearspend.staging.service import commit_staged_statement
from tests.synthetic.support import add_import, add_transaction, connect, create_database


class ImportRecurringAliasesTests(TestCase):
    alias = "synthetic streaming new"
    group = "synthetic-streaming"

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.database = self.root / "history.db"
        create_database(self.database)
        with connect(self.database) as db:
            import_id = add_import(db)
            for month in ("2030-10", "2030-11"):
                add_transaction(
                    db, import_id, key=month, merchant="Synthetic Streaming Old",
                    amount=30, category="Subscriptions", transaction_date=f"{month}-10",
                    billing_month=month, card_last4="0003",
                )
            db.execute("UPDATE transactions SET provider='isracard'")
            db.execute(
                "INSERT INTO merchant_display_mappings VALUES(?,?,?,?)",
                ("synthetic streaming old", self.group, "Synthetic Streaming", "2030-10-10"),
            )
            db.execute(
                """INSERT INTO recurring_profiles(canonical_group_id,display_name,verdict,
                   recurring_type,cadence,cadence_months,lifecycle_status,updated_at)
                   VALUES(?,?,'recurring','Fixed recurring','Monthly',1,'active','2030-10-10')""",
                (self.group, "Synthetic Streaming"),
            )
            db.execute(
                "INSERT INTO recurring_profile_members VALUES(?,?,TRUE,?)",
                (self.group, "synthetic streaming old", "2030-10-10"),
            )
        self.statement = self.root / "synthetic-december.xlsx"
        self.write_workbook()

    def write_workbook(self, charge=30):
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(("תאריך רכישה", None, "December 2030"))
        sheet.append(("ישראכרט Synthetic - 0003",))
        sheet.append(("נכונים לתאריך 31/12/2030",))
        sheet.append((None, 'סה"כ לחיוב החודש בכרטיס', None, None, charge))
        sheet.append(("10.12.30", "Synthetic Streaming New", charge, "ILS", charge, "ILS", "new-ref"))
        workbook.save(self.statement)

    def analyze(self):
        return analyze_staged_files(self.database, [(self.statement.name, self.statement)])

    def commit(self, analysis, mode=None):
        decision = {
            "merchant_normalized": self.alias, "canonical_group_id": self.group,
            "resolution": "link", "scope": "exact", "category": "Subscriptions",
            "display_name": "Synthetic Streaming",
        }
        if mode:
            decision["recurring_membership"] = {
                "mode": mode,
                "revision": analysis["merchants"][0]["recurring_options"][self.group]["revision"],
            }
        return commit_staged_statement(
            self.database, {"uploads": [{"path": self.statement, "filename": self.statement.name}]},
            [decision], [], analysis,
        )

    def upcoming(self):
        return upcoming_payload(
            self.database, "all", clock=lambda: datetime(2030, 12, 15, tzinfo=timezone.utc),
        )["months"]

    def test_matching_alias_is_suggested_and_import_confirms_the_existing_schedule(self):
        analysis = self.analyze()
        self.assertTrue(analysis["merchants"][0]["recurring_options"][self.group]["suggested"])
        self.assertEqual(self.upcoming()[0]["forecast_total"], 30)
        self.commit(analysis, "suggested")
        december, january, _ = self.upcoming()
        self.assertEqual((december["confirmed_total"], december["forecast_total"]), (30, 0))
        self.assertEqual(len(december["payments"]), 1)
        self.assertEqual(january["forecast_total"], 30)

    def test_opt_out_keeps_the_charge_out_of_recurring_membership(self):
        self.commit(self.analyze())
        self.assertEqual(self.upcoming()[0]["confirmed_total"], 0)
        with connect(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM transactions").fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT count(*) FROM recurring_profile_members").fetchone()[0], 1)

    def test_amount_mismatch_requires_manual_selection(self):
        self.write_workbook(charge=45)
        analysis = self.analyze()
        self.assertFalse(analysis["merchants"][0]["recurring_options"][self.group]["suggested"])
        self.commit(analysis, "manual")
        self.assertEqual(self.upcoming()[0]["confirmed_total"], 45)

    def test_stale_approval_preserves_a_new_explicit_exclusion(self):
        analysis = self.analyze()
        with connect(self.database) as db:
            db.execute(
                "INSERT INTO recurring_profile_members VALUES(?,?,FALSE,?)",
                (self.group, self.alias, "2030-12-10"),
            )
        with self.assertRaisesRegex(ValueError, "recurring alias match changed"):
            self.commit(analysis, "suggested")
        with connect(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM transactions").fetchone()[0], 2)
            self.assertEqual(
                db.execute("SELECT included FROM recurring_profile_members WHERE merchant_normalized=?",
                           (self.alias,)).fetchone()[0], 0,
            )
            self.assertIsNone(db.execute(
                "SELECT 1 FROM merchant_display_mappings WHERE merchant_normalized=?", (self.alias,),
            ).fetchone())

    def test_manual_approval_requires_the_reviewed_profile_revision(self):
        analysis = self.analyze()
        with connect(self.database) as db:
            db.execute(
                """UPDATE recurring_profiles SET cadence='Quarterly',
                   cadence_months=3, updated_at='2030-12-10' WHERE canonical_group_id=?""",
                (self.group,),
            )
        with self.assertRaisesRegex(ValueError, "Stage the file again"):
            self.commit(analysis, "manual")
        with connect(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM transactions").fetchone()[0], 2)

    def test_original_name_profile_is_available_in_picker_and_at_commit(self):
        with connect(self.database) as db:
            db.execute("DELETE FROM recurring_profile_members")
            db.execute("DELETE FROM merchant_display_mappings")
            self.group = "synthetic streaming old"
            db.execute("UPDATE recurring_profiles SET canonical_group_id=?", (self.group,))
            db.execute(
                "INSERT INTO recurring_profile_members VALUES(?,?,TRUE,?)",
                (self.group, self.group, "2030-10-10"),
            )
        analysis = self.analyze()
        self.assertIn(self.group, [entry["canonical_group_id"] for entry in analysis["display_identities"]])
        self.assertTrue(analysis["merchants"][0]["recurring_options"][self.group]["suggested"])
        self.commit(analysis, "suggested")
        self.assertEqual(self.upcoming()[0]["confirmed_total"], 30)
