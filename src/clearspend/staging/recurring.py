"""Suggest reviewed recurring membership for genuinely new statement aliases."""

import re
from collections import Counter, defaultdict
from decimal import Decimal

from clearspend.recurring.rules import CADENCE_MONTHS, canonical_cadence
from clearspend.reporting.periods import shift_month
from clearspend.reporting.sql import REPORTING_MONTH_SQL
from clearspend.staging.references import DISPLAY_ALIASES_SQL

MONTH_PATTERN = re.compile(r"\d{4}-(0[1-9]|1[0-2])")
MAX_CADENCE = max(CADENCE_MONTHS.values())


def _incoming_aliases(analysis: dict) -> dict:
    aliases = {item["merchant_normalized"] for item in analysis["merchants"] if item["needs_review"]}
    aliases -= {row["merchant_normalized"] for row in analysis["possible_duplicates"]}
    incoming = defaultdict(list)
    for row in analysis["new_transactions"]:
        if row["merchant_normalized"] in aliases:
            incoming[row["merchant_normalized"]].append(row)
    eligible = {}
    for alias, rows in incoming.items():
        if len(rows) != 1:
            continue
        row = rows[0]
        month = row.get("billing_month") or (row.get("billing_date") or row.get("transaction_date") or "")[:7]
        amount = Decimal(str(row.get("amount") or 0))
        if (
            MONTH_PATTERN.fullmatch(month) and amount > 0
            and row.get("installment_number") is None and row.get("installment_total") is None
        ):
            eligible[alias] = (row, month, amount)
    return eligible


def recurring_alias_options(connection, analysis: dict) -> dict:
    incoming = _incoming_aliases(analysis)
    if not incoming:
        return {}
    # Membership applies to all history for this exact alias. Leave previously
    # seen aliases and explicit recurring decisions to Merchant Management.
    names = list(incoming)
    for offset in range(0, len(names), 200):
        batch = names[offset:offset + 200]
        values = ", ".join("(CAST(? AS TEXT))" for _ in batch)
        known = connection.execute(
            f"""WITH aliases(merchant_normalized) AS (VALUES {values})
            SELECT a.merchant_normalized FROM aliases a
            WHERE EXISTS (SELECT 1 FROM transactions t WHERE t.merchant_normalized=a.merchant_normalized)
               OR EXISTS (SELECT 1 FROM recurring_profile_members m WHERE m.merchant_normalized=a.merchant_normalized)
               OR EXISTS (SELECT 1 FROM merchant_display_mappings d WHERE d.merchant_normalized=a.merchant_normalized)""",
            batch,
        )
        for row in known:
            incoming.pop(row["merchant_normalized"])
    if not incoming:
        return {}

    earliest = min(month for _, month, _ in incoming.values())
    profiles = {}
    history = defaultdict(lambda: defaultdict(list))
    for row in connection.execute(
        f"""WITH display_aliases AS ({DISPLAY_ALIASES_SQL})
            SELECT p.canonical_group_id, p.display_name, p.recurring_type, p.cadence, p.updated_at,
            {REPORTING_MONTH_SQL} report_month, t.provider, t.card_last4,
            t.charged_currency, t.charged_amount
            FROM recurring_profiles p
            JOIN recurring_profile_members rpm
              ON rpm.canonical_group_id=p.canonical_group_id AND rpm.included=TRUE
            LEFT JOIN transactions t
              ON t.merchant_normalized=rpm.merchant_normalized
              AND CAST(t.charged_amount AS NUMERIC)>0
              AND t.installment_number IS NULL AND t.installment_total IS NULL
              AND {REPORTING_MONTH_SQL}>=?
            WHERE p.verdict='recurring' AND p.lifecycle_status='active'
              AND EXISTS (SELECT 1 FROM display_aliases d WHERE d.canonical_group_id=p.canonical_group_id)""",
        (shift_month(earliest, -2 * MAX_CADENCE),),
    ):
        group = row["canonical_group_id"]
        profiles[group] = row
        if row["report_month"]:
            history[group][row["report_month"]].append(row)

    options = {}
    matches = Counter()
    for alias, (row, month, amount) in incoming.items():
        options[alias] = {}
        for group, profile in profiles.items():
            cadence = canonical_cadence(profile["cadence"])
            interval = CADENCE_MONTHS.get(cadence, 0)
            charge_history = history[group]
            strong = (
                profile["recurring_type"] == "Fixed recurring"
                and row.get("source_status") == "monthly"
                and interval > 0 and bool(charge_history) and bool(row.get("currency"))
                and max(charge_history) == shift_month(month, -interval)
                and all(
                    len(charges) == 1
                    and charges[0]["provider"] == row["provider"]
                    and charges[0]["card_last4"] == row["card_last4"]
                    and charges[0]["charged_currency"] == row["currency"]
                    and Decimal(str(charges[0]["charged_amount"])) == amount
                    for charges in (
                        charge_history.get(shift_month(month, -interval), []),
                        charge_history.get(shift_month(month, -2 * interval), []),
                    )
                )
            )
            options[alias][group] = {
                "display_name": profile["display_name"], "cadence": cadence,
                "revision": profile["updated_at"], "suggested": strong,
            }
            if strong:
                matches[group] += 1

    for candidates in options.values():
        unique = sum(option["suggested"] for option in candidates.values()) == 1
        for group, option in candidates.items():
            option["suggested"] = option["suggested"] and unique and matches[group] == 1
    return options


def reviewed_recurring_aliases(connection, analysis: dict, decisions: dict) -> dict[str, str]:
    requested = {
        alias: decision for alias, decision in decisions.items() if "recurring_membership" in decision
    }
    if not requested:
        return {}
    options = recurring_alias_options(connection, analysis)
    reviewed = {}
    for alias, decision in requested.items():
        membership = decision["recurring_membership"]
        if not isinstance(membership, dict):
            raise ValueError("Invalid recurring alias approval.")
        mode = membership.get("mode")
        group = decision.get("canonical_group_id")
        option = options.get(alias, {}).get(group) if isinstance(group, str) else None
        if (
            mode not in ("suggested", "manual") or decision.get("resolution") != "link"
            or decision.get("scope") != "exact" or not option
            or membership.get("revision") != option["revision"]
            or (mode == "suggested" and not option["suggested"])
        ):
            raise ValueError("The recurring alias match changed. Stage the file again to review the latest profile.")
        reviewed[alias] = group
    return reviewed


def save_recurring_aliases(connection, import_id: int, memberships: dict, now: str) -> None:
    for alias, group in memberships.items():
        inserted = connection.execute(
            """SELECT 1 FROM import_transactions it JOIN transactions t ON t.id=it.transaction_id
            JOIN merchant_display_mappings d ON d.merchant_normalized=t.merchant_normalized
            WHERE it.import_id=? AND it.was_duplicate=0 AND t.merchant_normalized=?
            AND d.canonical_group_id=?""",
            (import_id, alias, group),
        ).fetchone()
        if not inserted:
            raise ValueError("No new transaction was imported for the recurring alias.")
        connection.execute(
            """INSERT INTO recurring_profile_members(
            canonical_group_id,merchant_normalized,included,updated_at
            ) VALUES(?,?,TRUE,?)""", (group, alias, now),
        )
    for group in set(memberships.values()):
        connection.execute(
            "UPDATE recurring_profiles SET updated_at=? WHERE canonical_group_id=?", (now, group),
        )
