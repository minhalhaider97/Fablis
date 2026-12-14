"""Deterministic final-stage selection and source/item connected-component splits."""

from app.platform.persistence.database import all_rows, one


class ReportEvidence:
    """Aggregate actual checks without keeping every image's verdict in memory."""

    def __init__(self):
        from collections import Counter, defaultdict

        self.variation = defaultdict(lambda: defaultdict(Counter))
        self.views = defaultdict(Counter)
        self.domain, self.diversity = {}, {}

    @staticmethod
    def add_score(bucket, value):
        import math

        if type(value) not in (int, float) or not math.isfinite(value):
            return
        bucket["count"] = bucket.get("count", 0) + 1
        bucket["sum"] = bucket.get("sum", 0) + value
        bucket["min"] = min(bucket.get("min", value), value)
        bucket["max"] = max(bucket.get("max", value), value)

    @staticmethod
    def summary(bucket, metric):
        count = bucket.get("count", 0)
        return {
            "status": "supporting_evidence" if count else "unavailable",
            "metric": metric,
            "samples": count,
            "mean": bucket.get("sum", 0) / count if count else None,
            "min": bucket.get("min"),
            "max": bucket.get("max"),
            "calibrated": False,
        }

    def consume(self, image, checks, min_confidence=0.75):
        for check in checks:
            if check["check_id"] == "V09":
                self.add_score(
                    self.domain, check["details"].get("dinov2", {}).get("nearest_cosine")
                )
            if check["check_id"] == "V03":
                self.add_score(self.diversity, check["details"].get("nearest_cosine"))
        semantic = next((check for check in checks if check["check_id"] == "S01"), None)
        if image["status"] != "accepted" or not semantic or semantic["outcome"] != "pass":
            return
        details = semantic["details"]
        met = {
            entry["id"]
            for entry in details.get("verdict", {}).get("requirements", [])
            if entry.get("met") is True and entry.get("confidence", 0) >= min_confidence
        }
        requirements = details.get("requirements", [])
        if (
            details.get("source") == "explicit_user_visual_review"
            and details.get("automatic_inference") is False
        ):
            # Explicit review is evidence, not a fabricated model confidence score.
            requirements = image["params"].get("visual_requirements", [])
            met = set(details.get("reviewed_requirements", [])) & {r["id"] for r in requirements}
        category = details.get("verdict", {}).get("class_name") or image["params"].get(
            "target_class"
        )
        if details.get("source") == "explicit_user_visual_review" and "actual_classes" in image:
            classes = image["actual_classes"]
            category = classes[0] if len(classes) == 1 else None
        if not category:
            return
        for name, value in image["params"].get("variation_assignment", {}).items():
            if any(
                r["id"] in met and r.get("description") == f"{name}: {value}" for r in requirements
            ):
                self.variation[category][name][str(value)] += 1
        if image["params"].get("view_name") and "requested-view" in met:
            self.views[category][image["params"]["view_name"]] += 1


def class_targets(task):
    from collections import Counter

    from app.platform.planning.planning_intelligence import assigned_class

    names = [c["name"] for c in task.get("classes", [])]
    if not names:
        return {}
    count = task.get("target_count", 0)
    multiplier = (
        len(task.get("multi_view", {}).get("views", []))
        if (task.get("count_semantics") == "items" and task.get("multi_view", {}).get("enabled"))
        else 1
    )
    allocated = Counter(
        assigned_class(names, i, task.get("class_allocation")) for i in range(count)
    )
    return {name: allocated[name] * multiplier for name in names}


async def export_candidates(db, job_id, include_review=False):
    rows = await all_rows(
        db,
        """SELECT i.*,l.class_id,l.type,l.bbox_x,l.bbox_y,l.bbox_w,l.bbox_h,
        l.mask_key AS label_mask,c.is_negative,c.name AS class_name FROM images i
        JOIN stage_runs sr ON sr.id=i.stage_run_id
        JOIN plan_stages ps ON ps.id=sr.plan_stage_id JOIN jobs j ON j.id=i.job_id
        LEFT JOIN labels l ON l.image_id=i.id AND l.is_current
        LEFT JOIN job_classes c ON c.id=l.class_id
        WHERE i.job_id=:id AND NOT i.is_preview AND i.origin='generated'
        AND ps.plan_id=j.approved_plan_id AND sr.run_kind='full'
        AND ps.stage_index=(SELECT max(stage_index) FROM plan_stages
            WHERE plan_id=j.approved_plan_id)
        AND (i.status='accepted' OR (:review AND i.status='review')) ORDER BY i.id,l.id""",
        id=job_id,
        review=include_review,
    )
    plan = await one(
        db,
        """SELECT p.task_spec FROM jobs j JOIN plans p
        ON p.id=j.approved_plan_id WHERE j.id=:id""",
        id=job_id,
    )
    from app.platform.review.acceptance import image_acceptance

    failures = await image_acceptance(db, {row["id"] for row in rows})
    eligible = [row for row in rows if not failures.get(row["id"])]
    return select_final_candidates(eligible, plan["task_spec"]) if plan else []


def select_final_candidates(rows, task):
    """Stable whole-image selection; retain all current labels, cap quotas and exact hashes."""
    from collections import defaultdict

    groups = defaultdict(list)
    for row in rows:
        groups[row["id"]].append(row)
    quotas = class_targets(task)
    remaining = dict(quotas)
    selected, hashes = [], set()
    maximum = sum(quotas.values())
    for group in groups.values():
        if maximum <= 0:
            break
        if group[0].get("status") != "accepted":
            continue
        names = {r.get("class_name") for r in group if r.get("class_id") is not None}
        digest = bytes(group[0]["sha256"]) if group[0].get("sha256") else None
        if not names or any(not remaining.get(n, 0) for n in names) or digest in hashes:
            continue
        if any(r.get("class_id") is None for r in group):
            continue
        selected.extend(group)
        if digest is not None:
            hashes.add(digest)
        for name in names:
            remaining[name] -= 1
        maximum -= 1
    return selected


def selection_summary(rows, task):
    from collections import Counter

    unique = {r["id"] for r in rows}
    counted = Counter()
    for iid in unique:
        counted.update({r["class_name"] for r in rows if r["id"] == iid})
    targets = class_targets(task)
    independent_groups = len(set(lineage_groups(rows).values()))
    return {
        "requested_accepted": sum(targets.values()),
        "selected": len(unique),
        "shortfall": max(0, sum(targets.values()) - len(unique)),
        "class_deficits": {name: max(0, count - counted[name]) for name, count in targets.items()},
        "independent_groups": independent_groups,
        "split_notice": "Insufficient independent images for meaningful train/val/test coverage"
        if independent_groups < 3
        else "Lineage groups, not individual images, are split",
    }


def lineage_groups(images):
    parents = {}

    def find(key):
        root = key
        while parents.get(root, root) != root:
            root = parents[root]
        while parents.get(key, key) != key:
            old = parents[key]
            parents[key] = root
            key = old
        return root

    def union(a, b):
        a, b = find(a), find(b)
        if a != b:
            parents[max(a, b)] = min(a, b)

    for image in images:
        key = str(image["id"])
        parents.setdefault(key, key)
        if image.get("parent_image_id"):
            union(key, str(image["parent_image_id"]))
        if image.get("item_id"):
            union(key, "item:" + str(image["item_id"]))
        if image.get("origin") == "reference" and image.get("sha256"):
            union(key, "source:" + bytes(image["sha256"]).hex())
    return {image["id"]: find(str(image["id"])) for image in images}
