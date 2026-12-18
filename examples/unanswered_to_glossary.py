"""Review recurring questions without printing anyone's prompt."""

import os
import unicodedata

from kaizen import AkumaCurationInput, KaizenClient, KaizenError


def canonical(name: str) -> str:
    # Orders.Cust_ID, "orders"."cust_id" and orders.cust_id name the same column.
    unquoted = "".join(name.split()).replace('"', "").replace("`", "")

    # Match FoldCurationName's single-character upper then lower mappings.
    # Preserve dotless ı and avoid Python's multi-character expansions (İ, ß).
    def fold(char: str) -> str:
        if char == "ı":
            return char
        if char == "İ":
            return "i"
        upper = char.upper()
        return (upper if len(upper) == 1 else char).lower()

    return "".join(fold(char) for char in unquoted)


def main() -> None:
    source_id = os.getenv("KAIZEN_SOURCE_ID")
    if not source_id or not os.getenv("KAIZEN_API_KEY"):
        raise SystemExit("Set KAIZEN_API_KEY and KAIZEN_SOURCE_ID first.")

    with KaizenClient() as client:
        if base_url := os.getenv("KAIZEN_API_BASE_URL"):
            client.set_base_url(base_url)
        akuma = client.akuma
        report = akuma.list_unanswered_questions(source_id, window="7d", scope="all", limit=10)
        print(f"Blocked or abstained in 7 days: {report.total_unanswered}")

        # Most frequent first. Even a mixed group can have a withheld sample.
        for group in report.questions:
            sample = "withheld" if group.sample_prompt is None else "available to owner"
            print(
                f"{group.reason}: {group.count} questions, "
                f"{group.distinct_tenant_count} distinct tenants, sample {sample}"
            )

        # Choose a label based on your schema, never infer it from a hidden prompt.
        rule = AkumaCurationInput(
            entity_kind="column",
            entity_name="orders.cust_id",
            display_name="Customer ID",
        )
        print(f"Proposed label: {rule.entity_name} → {rule.display_name}")
        if os.getenv("APPLY_GLOSSARY") != "true":
            print("Preview only. Review the column and label before opting in.")
            return

        # Upsert replaces the whole rule. Avoid clearing any existing exclusions.
        # Not atomic: a concurrent edit can slip in. Try a staging or disposable source first.
        if any(unicodedata.category(char) == "Cn" for char in rule.entity_name):
            raise SystemExit("This Python version cannot safely compare the proposed column name.")
        target = canonical(rule.entity_name)
        for existing in akuma.list_curation(source_id).rules:
            if existing.entity_kind == "column" and canonical(existing.entity_name) == target:
                print("This column already has a rule. Review it before editing.")
                return
        saved = akuma.upsert_curation_rule(source_id, rule)
        print(f"Saved {saved.display_name}. Check the report again next week.")


if __name__ == "__main__":
    try:
        main()
    except KaizenError as error:
        if error.status in (403, 404):
            raise SystemExit(
                f"Check source ownership and whether the feature is enabled ({error.status})."
            ) from None
        raise SystemExit(f"Request failed: {error}") from None
