"""Shared hard evidence gate for manual acceptance and exports."""

from app.platform.persistence.database import all_rows


def acceptance_failures(checks, has_labels):
    failures = []
    if not has_labels:
        failures.append("Required labels are missing")
    for check in ("V01", "V12", "V14", "S01"):
        if checks.get(check) != "pass":
            failures.append(check + " requires current passing evidence")
    for check in ("V02", "V04", "V05", "V09"):
        if checks.get(check) in {"fail", "error"}:
            failures.append(check + " has an unresolved hard failure")
    return failures


async def image_acceptance(db, image_ids):
    if not image_ids:
        return {}
    rows = await all_rows(
        db,
        """SELECT DISTINCT ON(image_id,check_id) image_id,check_id,outcome
        FROM verification_results WHERE image_id=ANY(:ids)
        ORDER BY image_id,check_id,created_at DESC,id DESC""",
        ids=list(image_ids),
    )
    labels = await all_rows(
        db,
        "SELECT DISTINCT image_id FROM labels WHERE image_id=ANY(:ids) AND is_current",
        ids=list(image_ids),
    )
    labeled = {r["image_id"] for r in labels}
    evidence = {iid: {} for iid in image_ids}
    for row in rows:
        evidence[row["image_id"]][row["check_id"]] = row["outcome"]
    return {iid: acceptance_failures(checks, iid in labeled) for iid, checks in evidence.items()}
