from __future__ import annotations

from typing import Any


DISPLAY_ALIASES_SQL = """
    SELECT d.merchant_normalized, d.canonical_group_id, d.display_name
    FROM merchant_display_mappings d
    UNION ALL
    SELECT t.merchant_normalized, t.merchant_normalized, p.display_name
    FROM recurring_profiles p
    JOIN transactions t ON t.merchant_normalized=p.canonical_group_id
    LEFT JOIN merchant_display_mappings d ON d.merchant_normalized=t.merchant_normalized
    WHERE p.verdict='recurring' AND p.lifecycle_status='active' AND d.merchant_normalized IS NULL
    GROUP BY t.merchant_normalized, p.display_name
"""


def staged_reference_data(connection: Any) -> tuple[list[str], list[dict]]:
    """Return category and display-identity choices used during staged review."""
    categories = [row["category"] for row in connection.execute(
        """SELECT DISTINCT category AS category FROM (
        SELECT category FROM merchant_mappings
        UNION SELECT user_category category FROM transactions WHERE user_category IS NOT NULL
        UNION SELECT provider_category category FROM transactions WHERE provider_category IS NOT NULL
        ) WHERE category IS NOT NULL ORDER BY category"""
    )]
    identities = [dict(row) for row in connection.execute(
        f"""WITH display_aliases AS ({DISPLAY_ALIASES_SQL}), identities AS (
            SELECT d.canonical_group_id, MIN(d.display_name) display_name,
            COUNT(DISTINCT d.merchant_normalized) aliases, COUNT(t.id) transactions
            FROM display_aliases d LEFT JOIN transactions t ON t.merchant_normalized=d.merchant_normalized
            GROUP BY d.canonical_group_id
        ), ordinary AS (
            SELECT * FROM identities ORDER BY transactions DESC,display_name,canonical_group_id LIMIT 500
        )
        SELECT * FROM ordinary
        UNION
        SELECT i.* FROM identities i JOIN recurring_profiles p USING(canonical_group_id)
        WHERE p.verdict='recurring' AND p.lifecycle_status='active'
        ORDER BY transactions DESC,display_name,canonical_group_id"""
    )]
    identities_by_group = {item["canonical_group_id"]: item for item in identities}
    for item in identities:
        item["alias_names"] = []
        item["categories"] = []
        item["category"] = None
        item["category_status"] = "unmapped"
    for row in connection.execute(
        f"""SELECT canonical_group_id,merchant_normalized
        FROM ({DISPLAY_ALIASES_SQL}) AS d ORDER BY canonical_group_id,merchant_normalized"""
    ):
        identity = identities_by_group.get(row["canonical_group_id"])
        if identity is not None:
            identity["alias_names"].append(row["merchant_normalized"])
    for row in connection.execute(
        f"""SELECT d.canonical_group_id,m.category,COUNT(DISTINCT d.merchant_normalized) aliases
        FROM ({DISPLAY_ALIASES_SQL}) AS d
        JOIN merchant_mappings m ON m.merchant_normalized=d.merchant_normalized
        GROUP BY d.canonical_group_id,m.category
        ORDER BY d.canonical_group_id,aliases DESC,m.category"""
    ):
        identity = identities_by_group.get(row["canonical_group_id"])
        if identity is not None:
            identity["categories"].append({"category": row["category"], "aliases": row["aliases"]})
    for item in identities:
        if len(item["categories"]) == 1:
            item["category"] = item["categories"][0]["category"]
            item["category_status"] = "unanimous"
        elif len(item["categories"]) > 1:
            item["category_status"] = "mixed"
    return categories, identities
