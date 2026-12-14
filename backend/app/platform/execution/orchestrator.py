import asyncio
import hashlib
import io
import json
import random
import time
import zipfile
from collections import Counter
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid5

import httpx
from PIL import Image, ImageEnhance, ImageOps, ImageStat
from uuid6 import uuid7

from app.core.settings import get_settings
from app.platform.annotation.annotations import annotate, mask_polygon, mask_rle
from app.platform.datasets.dataset_artifacts import (
    ReportEvidence,
    class_targets,
    export_candidates,
    lineage_groups,
)
from app.platform.generation.cloudflare_images import CloudflareRequestError
from app.platform.generation.gpu import generation
from app.platform.inference.embeddings import compact_embeddings, record_embedding
from app.platform.integrations.events import change_state, locked_job
from app.platform.persistence import storage
from app.platform.persistence.database import all_rows, factory, one, partitions, query, set_tenant
from app.platform.planning.inference_budget import (
    invalidate_response,
    verification_post,
    verification_scope,
)
from app.platform.planning.planner import image_input
from app.platform.planning.planning_intelligence import (
    candidate_cap,
    candidate_class,
    candidate_parameters,
    candidate_seed,
    clean_feedback,
    refinement_class,
)
from app.platform.review.acceptance import image_acceptance
from app.platform.verification.quality import pipeline_signature
from app.platform.verification.verification import (
    independent_checks,
    localized_checks,
    semantic_outcome,
    semantics,
    spatial_checks,
)
from app.platform.verification.verification_tools import (
    escalation_policy,
    hash_distance,
    image_metrics,
)

settings = get_settings()


async def label_image(raw, classes):
    """Independent vision labeling. Generator output is never its own judge."""
    content = [
        {
            "type": "text",
            "text": "Classify this image using only these class names: "
            + json.dumps(classes)
            + '. Return JSON {"class_name":str,"confidence":float,'
            '"safe":bool}. safe=false for prohibited content. If uncertain use confidence<0.6.',
        },
        image_input(raw),
    ]
    async with httpx.AsyncClient(timeout=60) as client:
        response = await verification_post(
            client,
            settings.planner_base_url + "/chat/completions",
            headers={"Authorization": "Bearer " + settings.planner_api_key},
            json={
                "model": settings.planner_model,
                "messages": [{"role": "user", "content": content}],
                "response_format": {"type": "json_object"},
                "max_completion_tokens": 500,
            },
        )
        response.raise_for_status()
    try:
        result = json.loads(response.json()["choices"][0]["message"]["content"])
        if (
            result["class_name"] not in classes
            or type(result["confidence"]) not in (int, float)
            or not 0 <= result["confidence"] <= 1
        ):
            raise ValueError("Labeler returned invalid output")
        if not isinstance(result.get("safe"), bool):
            raise ValueError("Safety classifier did not produce a verdict")
    except (ValueError, KeyError, IndexError, TypeError):
        await invalidate_response(response)
        raise
    return result


async def evaluate_output(
    raw, references, classes, requirements, min_confidence=0.75, reference_context=None
):
    if get_settings().vlm_enabled or not get_settings().external_inference_enabled:
        started = time.perf_counter()
        captions = requirements or [
            {
                "id": "class-" + str(i),
                "class_names": [name],
                "positive_prompt": "A photograph of " + name,
                "negative_prompt": "A scene without " + name,
            }
            for i, name in enumerate(classes)
        ]
        domain = await independent_checks(
            raw,
            references,
            captions,
            **({"reference_context": reference_context} if reference_context else {}),
        )
        scores = domain.get("details", {}).get("clip", {})
        candidates = []
        for criterion, positive, negative in zip(
            captions, scores.get("positive", []), scores.get("negative", []), strict=False
        ):
            for name in criterion.get("class_names", []):
                if (
                    name in classes
                    and type(positive) in (int, float)
                    and type(negative) in (int, float)
                    and positive > negative
                ):
                    candidates.append((positive - negative, positive, name))
        best = max(candidates, default=None)
        label = {
            "class_name": best[2] if best else None,
            "confidence": max(0.0, min(1.0, best[1])) if best else 0.0,
            "safe": None,
            "requirements": [],
            "provisional_class": bool(best),
            "source": "clip_supporting_evidence",
        }
        if get_settings().vlm_enabled:
            from app.platform.verification.visual_verification import verify_candidate

            outcome, visual = await verify_candidate(
                get_settings(), raw, references, classes, requirements, reference_context
            )
            domain.setdefault("details", {})["vlm"] = visual
            if visual.get("visual_evidence", {}).get("safety") == "unsafe":
                label["safe"] = False
            label["requirements"] = [
                {"id": r["id"], "met": False, "observed": r["evidence"]}
                for r in visual.get("visual_evidence", {}).get("requirements", [])
                if r["state"] == "contradicted"
            ]
            # Safe/uncertain VLM verdicts cannot manufacture a policy safety pass.
            return (
                label,
                domain,
                outcome,
                {
                    "verdict": label,
                    "coverage": 0,
                    "requirements": requirements,
                    **visual,
                    "duration_ms": round((time.perf_counter() - started) * 1000),
                },
            )
        return (
            label,
            domain,
            "warn" if domain["outcome"] != "error" else "error",
            {
                "verdict": label,
                "coverage": 0,
                "calibrated": False,
                "requirements": requirements,
                "independent_ready": False,
                "requires_human_review": True,
                "reason": "CLIP/DINO support review; hard visual requirements "
                "and safety need explicit review",
                "duration_ms": round((time.perf_counter() - started) * 1000),
            },
        )
    durations = {}

    async def measured(name, call):
        started = time.perf_counter()
        try:
            return await call
        finally:
            durations[name] = round((time.perf_counter() - started) * 1000)

    if requirements:
        result = await asyncio.gather(
            measured("semantic", semantics(raw, classes, requirements)),
            measured("domain", independent_checks(raw, references, requirements)),
            return_exceptions=True,
        )
        label = (
            result[0]
            if not isinstance(result[0], Exception)
            else {
                "class_name": None,
                "confidence": 0,
                "safe": None,
                "requirements": [],
                "error": "Semantic inference unavailable or invalid",
                "error_type": type(result[0]).__name__,
                "provider_status": (
                    result[0].response.status_code
                    if isinstance(result[0], httpx.HTTPStatusError)
                    else None
                ),
            }
        )
        domain = (
            result[1]
            if not isinstance(result[1], Exception)
            else {"outcome": "error", "details": {"reason": "Independent verifier failed"}}
        )
    else:
        label = await measured("semantic", label_image(raw, classes))
        domain = await measured("domain", independent_checks(raw, references, []))
    domain["details"]["duration_ms"] = durations["domain"]
    outcome = semantic_outcome(label, requirements, min_confidence)
    if label.get("error"):
        outcome = "error"
    elif outcome != "pass" and label.get("confidence", 0) < min_confidence:
        outcome = "warn"
    clip = domain.get("details", {}).get("clip", {})
    margins = [
        p - n
        for p, n in zip(clip.get("positive", []), clip.get("negative", []), strict=False)
        if type(p) in (int, float) and type(n) in (int, float)
    ]
    if (
        outcome == "pass"
        and requirements
        and (
            domain["outcome"] in {"error", "fail"}
            or len(margins) != len(requirements)
            or any(margin <= 0 for margin in margins)
        )
    ):
        outcome = "warn"
    coverage = sum(
        r.get("met", False) and r.get("confidence", 0) >= min_confidence
        for r in label.get("requirements", [])
    ) / max(1, len(requirements))
    semantic = {
        "duration_ms": durations["semantic"],
        "verdict": label,
        "clip_margins": margins,
        "coverage": coverage,
        "calibrated": False,
        "requirements": requirements,
        "independent_ready": domain["outcome"] != "error" and not label.get("error"),
    }
    return label, domain, outcome, semantic


def procedural(raw, params, seed, mode):
    rng = random.Random(seed)
    with Image.open(io.BytesIO(raw)) as source:
        image = source.convert("RGB")
        if mode == "create":
            raise ValueError("The procedural generator does not support create")
        if mode == "edit":
            raise ValueError("Procedural appearance variation cannot synthesize semantic edits")
        assignment = params.get("variation_assignment", {})
        if set(assignment) - {"brightness", "contrast"} or params.get("view_name"):
            raise ValueError("Procedural variation supports numeric brightness/contrast only")
        brightness = float(
            assignment.get("brightness", params.get("brightness", rng.uniform(0.8, 1.2)))
        )
        contrast = float(assignment.get("contrast", params.get("contrast", rng.uniform(0.9, 1.1))))
        if not 0.2 <= brightness <= 2 or not 0.2 <= contrast <= 2:
            raise ValueError("Photometric factors must be between .2 and 2")
        params.update(brightness=brightness, contrast=contrast)
        image = ImageEnhance.Brightness(image).enhance(brightness)
        image = ImageEnhance.Contrast(image).enhance(contrast)
        output = io.BytesIO()
        image.save(output, format="PNG")
        return output.getvalue(), image.size


def composite(source_raw, mask_raw, background_raw, region):
    from app.platform.planning.planning_intelligence import Region

    Region(description="Composite placement", box=region, confidence=1)
    with (
        Image.open(io.BytesIO(source_raw)) as source,
        Image.open(io.BytesIO(mask_raw)) as original_mask,
    ):
        if original_mask.size != source.size or original_mask.mode not in {"1", "L"}:
            raise ValueError("Cutout mask must match source dimensions")
        mask = original_mask.convert("L")
        if set(mask.get_flattened_data()) - {0, 255} or not mask.getbbox():
            raise ValueError("Cutout mask must contain nonempty binary pixels")
        bounds = mask.getbbox()
        cutout = source.convert("RGB").crop(bounds)
        mask = mask.crop(bounds)
    with Image.open(io.BytesIO(background_raw)) as background:
        canvas = background.convert("RGB")
    if max(canvas.size) > 2048:
        raise ValueError("Composite background must be at most 2048 pixels per side")
    x, y, w, h = region
    cutout = ImageOps.contain(
        cutout, (max(1, round(w * canvas.width)), max(1, round(h * canvas.height)))
    )
    mask = mask.resize(cutout.size, Image.Resampling.NEAREST)
    left, top = round(x * canvas.width), round(y * canvas.height)
    canvas.paste(cutout, (left, top), mask)
    buffer = io.BytesIO()
    canvas.save(buffer, format="PNG")
    return buffer.getvalue(), canvas.size


async def settle_hold(db, job):
    if job["credits_held"] > 0:
        await query(
            db, "SELECT pg_advisory_xact_lock(hashtext(:wid))", wid=str(job["workspace_id"])
        )
        available = (
            await query(
                db,
                """SELECT COALESCE((SELECT balance_after
            FROM credit_ledger ORDER BY id DESC LIMIT 1),0)""",
            )
        ).scalar()
        await query(
            db,
            """INSERT INTO credit_ledger(workspace_id,entry_type,amount,balance_after,
            job_id,description)
            VALUES (:wid,'release',:amount,:balance,:jid,'Unused hold released')""",
            wid=job["workspace_id"],
            amount=job["credits_held"],
            balance=available + job["credits_held"],
            jid=job["id"],
        )
        await query(db, "UPDATE jobs SET credits_held=0 WHERE id=:id", id=job["id"])


async def report(db, job):
    rows = partitions(
        db,
        """SELECT DISTINCT i.id,i.status,l.class_id,c.name,i.quality_score
        FROM images i LEFT JOIN labels l ON l.image_id=i.id AND l.is_current
        LEFT JOIN job_classes c ON c.id=l.class_id
        JOIN stage_runs sr ON sr.id=i.stage_run_id JOIN plan_stages ps ON ps.id=sr.plan_stage_id
        WHERE i.job_id=:id AND i.origin='generated' AND NOT i.is_preview
        AND sr.run_kind='full' AND ps.plan_id=:plan AND ps.stage_index=(
            SELECT max(stage_index) FROM plan_stages WHERE plan_id=:plan)""",
        id=job["id"],
        plan=job["approved_plan_id"],
    )
    unique, balance = {}, Counter()
    async for batch in rows:
        for row in batch:
            unique[row["id"]] = row
            if row["status"] == "accepted" and row["name"]:
                balance[row["name"]] += 1
    counts = Counter(row["status"] for row in unique.values())
    plan = await one(db, "SELECT task_spec FROM plans WHERE id=:id", id=job["approved_plan_id"])
    targets = class_targets(plan["task_spec"]) if plan else {}
    from app.platform.datasets.dataset_artifacts import selection_summary

    selected = await export_candidates(db, job["id"])
    selection = selection_summary(selected, plan["task_spec"]) if plan else {}
    classes = await all_rows(
        db, "SELECT * FROM job_classes WHERE job_id=:id AND active ORDER BY position", id=job["id"]
    )
    summary = {
        "generated": len(unique),
        "accepted": counts["accepted"],
        "review": counts["review"],
        "rejected": counts["rejected"],
        "target": job["target_count"],
        "credits_spent": str(job["credits_spent"]),
        "requested_accepted": selection.get("requested_accepted", job["target_count"]),
        "selected": selection.get("selected", 0),
        "shortfall": selection.get("shortfall", 0),
        "completion_status": "partial" if selection.get("shortfall") else "target_satisfied",
        "split_notice": selection.get("split_notice", ""),
    }
    rid = uuid7()
    version = (
        await query(
            db, "SELECT COALESCE(max(version),0)+1 FROM job_reports WHERE job_id=:id", id=job["id"]
        )
    ).scalar()
    failures = await all_rows(
        db,
        """SELECT check_id,outcome,count(*) AS count FROM (
            SELECT DISTINCT ON(image_id,check_id) check_id,outcome FROM verification_results
            WHERE image_id=ANY(:images) ORDER BY image_id,check_id,created_at DESC,id DESC
        ) latest GROUP BY check_id,outcome""",
        images=list(unique),
    )
    evidence = ReportEvidence()
    from app.platform.inference.embeddings import batch_diversity

    completed_diversity = await batch_diversity(db, job, list(unique))
    async for batch in partitions(
        db,
        """SELECT i.id,i.status,i.params,ARRAY(
        SELECT DISTINCT c.name FROM labels l JOIN job_classes c ON c.id=l.class_id
        WHERE l.image_id=i.id AND l.is_current) AS actual_classes
        FROM images i WHERE i.id=ANY(:ids)""",
        ids=list(unique),
    ):
        checks = await all_rows(
            db,
            """SELECT DISTINCT ON(image_id,check_id) image_id,check_id,outcome,details
            FROM verification_results WHERE image_id=ANY(:ids) AND check_id IN ('S01','V03','V09')
            ORDER BY image_id,check_id,created_at DESC,id DESC""",
            ids=[image["id"] for image in batch],
        )
        for image in batch:
            evidence.consume(image, [check for check in checks if check["image_id"] == image["id"]])
    await query(
        db,
        """INSERT INTO job_reports(id,workspace_id,job_id,version,summary,funnel,
        class_balance,coverage,domain_gap,diversity,verifier_stats,thresholds)
        VALUES (:id,:wid,:jid,:version,CAST(:summary AS jsonb),CAST(:funnel AS jsonb),
        CAST(:balance AS jsonb),CAST(:coverage AS jsonb),CAST(:domain AS jsonb),
        CAST(:diversity AS jsonb),CAST(:checks AS jsonb),
        '{"notice":"Uncalibrated defaults. Missing model checks require human review."}'::jsonb)""",
        id=rid,
        wid=job["workspace_id"],
        jid=job["id"],
        version=version,
        summary=json.dumps(summary),
        funnel=json.dumps(dict(counts)),
        balance=json.dumps(
            {name: targets[name] - selection["class_deficits"].get(name, 0) for name in targets}
        ),
        coverage=json.dumps(
            [
                {
                    "class": c["name"],
                    "accepted_images": targets.get(c["name"], 0)
                    - selection.get("class_deficits", {}).get(c["name"], 0),
                    "target_images": targets.get(c["name"]),
                    "shortfall": selection.get("class_deficits", {}).get(c["name"], 0),
                    "variation_coverage": evidence.variation[c["name"]],
                    "view_coverage": evidence.views[c["name"]],
                    "coverage_basis": "Accepted images with current model or explicit human "
                    "criterion evidence",
                    "identity_validated": False,
                }
                for c in classes
            ]
        ),
        checks=json.dumps([dict(f) for f in failures]),
        domain=json.dumps(evidence.summary(evidence.domain, "DINOv2 nearest reference cosine")),
        diversity=json.dumps(
            {
                **evidence.summary(evidence.diversity, "DINOv2 within-job nearest cosine"),
                "comparison_window": 1000,
                "population_guarantee": False,
                "completed_batch": completed_diversity,
            }
        ),
    )
    await query(
        db,
        "UPDATE gap_recommendations SET status='dismissed' WHERE job_id=:id AND status='open'",
        id=job["id"],
    )
    for cls in classes:
        shortfall = selection.get("class_deficits", {}).get(cls["name"], 0)
        if shortfall:
            await query(
                db,
                """INSERT INTO gap_recommendations(id,workspace_id,job_id,report_id,
                class_id,dimension,value,suggested_count,rationale)
                VALUES (:id,:wid,:jid,:rid,:cid,'class_balance',:name,:count,:reason)""",
                id=uuid7(),
                wid=job["workspace_id"],
                jid=job["id"],
                rid=rid,
                cid=cls["id"],
                name=cls["name"],
                count=shortfall,
                reason=f"{shortfall} accepted images missing for {cls['name']}",
            )
    return rid


async def finalize(db, job, allow_partial=False):
    from app.platform.datasets.dataset_artifacts import selection_summary

    plan = await one(db, "SELECT task_spec FROM plans WHERE id=:id", id=job["approved_plan_id"])
    rows = await export_candidates(db, job["id"])
    selection = selection_summary(rows, plan["task_spec"]) if plan else {"shortfall": 0}
    if selection["shortfall"] and not allow_partial:
        await report(db, job)
        if job["state"] != "awaiting_checkpoint":
            await change_state(
                db,
                job,
                "awaiting_checkpoint",
                reason=f"Accepted dataset shortfall: {selection['shortfall']}; "
                "review, explicitly stop partially, or approve replacements",
            )
        await settle_hold(db, job)
        return
    if job["state"] != "finalizing":
        job = await change_state(db, job, "finalizing", reason="Building report")
    await report(db, job)
    await settle_hold(db, job)
    await change_state(
        db,
        job,
        "completed",
        reason=f"Explicit partial completion; shortfall {selection['shortfall']}"
        if selection["shortfall"]
        else "Report ready",
    )
    await query(db, "UPDATE jobs SET completed_at=now() WHERE id=:id", id=job["id"])


async def execute(workspace_id, job_id, preview=False):
    wid, jid = UUID(workspace_id), UUID(job_id)
    async with factory()() as db, db.begin():
        await set_tenant(db, wid)
        job = await locked_job(db, jid)
        if job["state"] not in {"queued", "preview_running", "running"}:
            return
        if job["state"] == "queued":
            job = await change_state(db, job, "running", reason="Worker started")
        plan = await one(db, "SELECT * FROM plans WHERE id=:id", id=job["approved_plan_id"])
        if not plan:
            return
        stages = await all_rows(
            db, "SELECT * FROM plan_stages WHERE plan_id=:id ORDER BY stage_index", id=plan["id"]
        )
        refs = await all_rows(
            db, """SELECT i.* FROM images i WHERE job_id=:id AND origin='reference'""", id=jid
        )
        if not refs:
            assets = await all_rows(
                db,
                """SELECT a.* FROM assets a JOIN job_assets j ON j.asset_id=a.id
                WHERE j.job_id=:id""",
                id=jid,
            )
            for asset in assets:
                raw = storage.get(asset["storage_key"])
                await query(
                    db,
                    """INSERT INTO images(id,workspace_id,job_id,origin,asset_id,
                    storage_key,thumb_key,width,height,byte_size,sha256,is_synthetic,status)
                    VALUES (:id,:wid,:jid,'reference',:aid,:key,:thumb,:w,:h,
                      :size,:sha,false,'accepted')
                    ON CONFLICT (id) DO NOTHING""",
                    id=uuid5(jid, str(asset["id"])),
                    wid=wid,
                    jid=jid,
                    aid=asset["id"],
                    key=asset["storage_key"],
                    thumb=asset["thumb_key"],
                    w=asset["width"],
                    h=asset["height"],
                    size=len(raw),
                    sha=hashlib.sha256(raw).digest(),
                )
    try:
        for stage in stages:
            async with factory()() as db, db.begin():
                await set_tenant(db, wid)
                job = await locked_job(db, jid)
                if job["state"] not in {"running", "preview_running"}:
                    return
                target = (
                    min(settings.preview_count, stage["target_outputs"])
                    if preview
                    else stage["target_outputs"]
                )
                run_kind = "preview" if preview else "full"
                intelligent = bool(stage["params"].get("visual_requirements"))
                policy = stage["params"].get("refinement", {})
                limit = candidate_cap(target, policy) if intelligent else target
                run = await one(
                    db,
                    """SELECT * FROM stage_runs WHERE job_id=:id AND
                    plan_stage_id=:stage AND run_kind=CAST(:kind AS run_kind)""",
                    id=jid,
                    stage=stage["id"],
                    kind=run_kind,
                )
                if run and run["status"] in {"completed", "completed_partial"}:
                    continue
                if not run:
                    run = await one(
                        db,
                        """INSERT INTO stage_runs(id,workspace_id,job_id,plan_stage_id,
                        stage_index,run_kind,status,target_outputs,candidates_planned,candidates_cap,
                        started_at) VALUES (:id,:wid,:jid,:pid,:stage,CAST(:kind AS run_kind),
                        'running',:target,:cap,:cap,now()) RETURNING *""",
                        id=uuid7(),
                        wid=wid,
                        jid=jid,
                        pid=stage["id"],
                        stage=stage["stage_index"],
                        kind=run_kind,
                        target=target,
                        cap=limit,
                    )
                elif run["status"] == "failed":
                    await query(
                        db,
                        "UPDATE stage_runs SET status='running',finished_at=NULL WHERE id=:id",
                        id=run["id"],
                    )
                if stage["input_from"] == "references":
                    parents = await all_rows(
                        db, "SELECT * FROM images WHERE job_id=:id AND origin='reference'", id=jid
                    )
                else:
                    parents = await all_rows(
                        db,
                        """SELECT i.* FROM images i JOIN stage_runs sr
                        ON sr.id=i.stage_run_id WHERE i.job_id=:id AND sr.stage_index=:index
                        AND sr.run_kind=CAST(:kind AS run_kind)
                        AND (i.status='accepted' OR (CAST(:preview AS boolean) AND i.status='review'
                          AND EXISTS(SELECT 1 FROM verification_results v WHERE v.image_id=i.id
                            AND v.check_id='S01' AND v.outcome='pass')
                          AND NOT EXISTS(SELECT 1 FROM verification_results v WHERE v.image_id=i.id
                            AND v.check_id='V09' AND v.outcome IN ('error','fail'))))
                        AND sr.plan_stage_id IN
                          (SELECT id FROM plan_stages WHERE plan_id=:plan)""",
                        id=jid,
                        index=int(stage["input_from"]),
                        kind=run_kind,
                        plan=plan["id"],
                        preview=preview,
                    )
                classes = await all_rows(
                    db,
                    "SELECT * FROM job_classes WHERE job_id=:id AND active ORDER BY position",
                    id=jid,
                )
                reference_free_create = (
                    stage["type"] == "create"
                    and stage["adapter_id"] == "diffusers_t2i"
                    and stage["input_from"] == "references"
                    and not plan["task_spec"].get("references", [])
                )
                if not parents and not reference_free_create:
                    if preview and intelligent:
                        await query(
                            db,
                            """UPDATE stage_runs SET status='completed_partial',
                            finished_at=now(),
                            gate_result='{"reason":"No independently verified inputs"}'
                            WHERE id=:id""",
                            id=run["id"],
                        )
                        await settle_hold(db, job)
                        await change_state(
                            db, job, "preview_ready", reason="Preview needs plan refinement"
                        )
                        return
                    raise ValueError("No accepted inputs are available for this stage")
                reference_rows = await all_rows(
                    db,
                    "SELECT storage_key FROM images "
                    "WHERE job_id=:id AND origin='reference' ORDER BY id LIMIT 16",
                    id=jid,
                )
                reference_bytes = [
                    await asyncio.to_thread(storage.get, row["storage_key"])
                    for row in reference_rows
                ]
            for index in range(limit):
                image_id = uuid5(run["id"], str(index))
                async with factory()() as db, db.begin():
                    await set_tenant(db, wid)
                    job = await locked_job(db, jid)
                    if job["state"] not in {"running", "preview_running"}:
                        return
                    if await one(db, "SELECT id FROM images WHERE id=:id", id=image_id):
                        continue
                    failed_candidate = await one(
                        db,
                        "SELECT COALESCE(gate_result->'candidate_failures' ? :idx,false) AS failed "
                        "FROM stage_runs WHERE id=:id",
                        idx=str(index),
                        id=run["id"],
                    )
                    if failed_candidate and failed_candidate["failed"]:
                        continue
                    feedback = None
                    if intelligent and index >= target:
                        evaluations = await all_rows(
                            db,
                            """SELECT CASE WHEN i.status IN ('rejected','superseded') THEN 'fail'
                            ELSE v.outcome::text END AS outcome,
                            v.details,i.params->>'target_class' AS target_class
                            FROM images i JOIN LATERAL (
                                SELECT outcome,details FROM verification_results
                                WHERE image_id=i.id AND check_id='S01'
                                ORDER BY created_at DESC,id DESC LIMIT 1) v ON true
                            WHERE i.stage_run_id=:run ORDER BY
                                COALESCE((i.params->>'candidate_index')::bigint,i.seed),i.id""",
                            run=run["id"],
                        )
                        if sum(v["outcome"] == "pass" for v in evaluations) >= target:
                            break
                        if any(
                            not v["details"].get("independent_ready")
                            or v["details"].get("refinement_actionable") is False
                            for v in evaluations
                        ):
                            break  # Missing evidence cannot justify spending on a repair.
                        if any(
                            v["details"].get("verdict", {}).get("safe") is False
                            for v in evaluations
                        ):
                            break  # A policy failure is never a repair target.
                        round_index = index // target
                        if round_index > policy.get("max_rounds", 1):
                            break
                        if round_index >= 2:
                            scores = [v["details"].get("coverage", 0) for v in evaluations]
                            before = sum(scores[:target]) / max(1, len(scores[:target]))
                            after = sum(scores[target : 2 * target]) / max(
                                1, len(scores[target : 2 * target])
                            )
                            if after <= before:
                                break
                        feedback = clean_feedback(
                            [v["details"].get("verdict", {}) for v in evaluations]
                        )
                        feedback["target_class"] = refinement_class(
                            [c["name"] for c in classes],
                            target,
                            evaluations,
                            stage["params"].get("class_allocation"),
                        )
                    if job["credits_held"] < 1 or job["credits_spent"] >= job["budget_cap_credits"]:
                        await query(
                            db,
                            "UPDATE jobs SET resume_preview=:preview WHERE id=:id",
                            preview=preview,
                            id=jid,
                        )
                        if not preview:
                            await change_state(
                                db, job, "paused_budget", reason="Budget cap reached"
                            )
                        else:
                            await change_state(
                                db, job, "paused_budget", reason="Preview budget cap reached"
                            )
                        return
                    parent = parents[index % len(parents)] if parents else None
                    seed = candidate_seed(
                        stage["plan_id"],
                        stage["stage_index"],
                        index,
                        namespace=run_kind
                        + (
                            ":" + str(stage["params"]["replacement_context"])
                            if stage["params"].get("replacement_context")
                            else ""
                        ),
                        base_seed=stage["params"].get("seed"),
                    )
                    if (
                        stage["params"].get("source_asset_id")
                        and stage["input_from"] == "references"
                    ):
                        parent = next(
                            (
                                p
                                for p in parents
                                if str(p.get("asset_id")) == str(stage["params"]["source_asset_id"])
                            ),
                            None,
                        )
                        if not parent:
                            raise ValueError("Selected source is no longer an attached reference")
                    processing_credit = 1
                    if stage["adapter_id"] in {"procedural_cv", "procedural_composite"}:
                        effective_params = candidate_parameters(stage["params"], index)
                        effective_params["seed"] = seed
                        effective_params["pipeline_signature"] = pipeline_signature()
                        if intelligent:
                            effective_params["target_class"] = (
                                (feedback or {}).get("target_class")
                                if not stage["params"].get("views")
                                else None
                            ) or candidate_class(
                                [c["name"] for c in classes],
                                index,
                                stage["params"],
                            )
                        if stage["adapter_id"] == "procedural_composite":
                            parent = next(
                                (
                                    p
                                    for p in parents
                                    if str(p.get("asset_id"))
                                    == effective_params.get("source_asset_id")
                                ),
                                None,
                            )
                            if not parent:
                                raise ValueError("Composite source must be an attached reference")
                            assets = {}
                            for name in ("mask_asset_id", "background_asset_id"):
                                asset = await one(
                                    db,
                                    """SELECT storage_key FROM assets WHERE id=:id
                                    AND project_id=:project AND status='ready'
                                    AND deleted_at IS NULL""",
                                    id=UUID(effective_params[name]),
                                    project=job["project_id"],
                                )
                                if not asset:
                                    raise ValueError(
                                        "Composite assets must be ready in this project"
                                    )
                                assets[name] = storage.get(asset["storage_key"])
                            source = storage.get(parent["storage_key"])
                            raw, size = await asyncio.to_thread(
                                composite,
                                source,
                                assets["mask_asset_id"],
                                assets["background_asset_id"],
                                effective_params["placement_region"],
                            )
                            effective_params.update(
                                operation="composite",
                                source_sha256=hashlib.sha256(source).hexdigest(),
                                mask_sha256=hashlib.sha256(assets["mask_asset_id"]).hexdigest(),
                                background_sha256=hashlib.sha256(
                                    assets["background_asset_id"]
                                ).hexdigest(),
                            )
                        else:
                            source = storage.get(parent["storage_key"])
                            effective_params.update(
                                operation="procedural",
                                source_sha256=hashlib.sha256(source).hexdigest(),
                            )
                            raw, size = await asyncio.to_thread(
                                procedural, source, effective_params, seed, stage["type"]
                            )
                    else:
                        try:
                            result = await generation(
                                db,
                                job,
                                stage,
                                run,
                                image_id,
                                index,
                                preview,
                                parent=parent,
                                feedback=feedback,
                            )
                        except CloudflareRequestError as error:
                            if error.details.get("http_status") not in {400, 422}:
                                raise  # Auth, quota and ambiguous completion require recovery.
                            await query(
                                db,
                                "UPDATE stage_runs SET "
                                "gate_result=COALESCE(gate_result,'{}'::jsonb) "
                                "||jsonb_build_object('candidate_failures',"
                                "COALESCE(gate_result->'candidate_failures','{}'::jsonb)"
                                "||CAST(:failure AS jsonb)) "
                                "WHERE id=:id",
                                id=run["id"],
                                failure=json.dumps({str(index): error.details}),
                            )
                            await query(
                                db,
                                "UPDATE jobs SET error=CAST(:error AS jsonb) WHERE id=:id",
                                id=jid,
                                error=json.dumps(
                                    {
                                        "code": "partial_provider_failure",
                                        "message": (
                                            "Some candidates were rejected. "
                                            "Successful images remain reviewable; "
                                            "correct or regenerate failed requests."
                                        ),
                                        "provider_details": error.details,
                                    }
                                ),
                            )
                            continue  # Commit failure evidence and preserve successful siblings.
                        if result is None:
                            # Commit the queued request, release the job lock and let the
                            # completion outbox wake this run. No CPU process waits on a GPU.
                            return
                        raw, size = result
                        task = await one(
                            db,
                            "SELECT request FROM gpu_tasks WHERE id=:id",
                            id=uuid5(image_id, "gpu-generation-v1"),
                        )
                        effective_params = {
                            **stage["params"],
                            **task["request"],
                            "refinement_round": index // target,
                        }
                        processing_credit = 0 if task["request"].get("cache_hit") else 1
                    requirements = effective_params.get("visual_requirements") or stage[
                        "params"
                    ].get("visual_requirements", [])
                    if effective_params.get("target_class"):
                        requirements = [
                            r
                            for r in requirements
                            if not r.get("class_names")
                            or effective_params["target_class"] in r["class_names"]
                        ]
                    effective_params["visual_requirements"] = requirements
                    measurements = image_metrics(raw)
                    digest = hashlib.sha256(raw).digest()
                    duplicate = await one(
                        db,
                        """SELECT id FROM images WHERE job_id=:jid
                        AND sha256=:sha AND origin='generated'""",
                        jid=jid,
                        sha=digest,
                    )
                    escalation = escalation_policy(
                        requirements, hard_failed=bool(duplicate) or not measurements["non_blank"]
                    )
                    if not escalation["call_vlm"]:
                        label = {"class_name": None, "confidence": 0, "safe": None}
                        domain = {
                            "outcome": "skip",
                            "details": {"reason": "Hard image gate failed"},
                        }
                        semantic_result, semantic_details = (
                            "skip",
                            {"reason": "Hard image gate failed", "independent_ready": False},
                        )
                    else:
                        with verification_scope(job, plan):
                            (
                                label,
                                domain,
                                semantic_result,
                                semantic_details,
                            ) = await evaluate_output(
                                raw,
                                reference_bytes,
                                [effective_params["target_class"]]
                                if effective_params.get("target_class")
                                else [c["name"] for c in classes],
                                requirements,
                                policy.get("min_semantic_confidence", 0.75),
                                reference_context={
                                    "purpose": effective_params.get("reference_purpose"),
                                    "change_extent": effective_params.get("change_extent"),
                                    "reference_transfer": effective_params.get(
                                        "reference_transfer", "direct"
                                    ),
                                    "approximate_reference_transfer": effective_params.get(
                                        "approximate_reference_transfer", False
                                    ),
                                    "reference_region": effective_params.get("reference_region"),
                                },
                            )
                    cls = next((c for c in classes if c["name"] == label["class_name"]), None)
                    semantic_details["escalation"] = escalation
                    hashes = await all_rows(
                        db,
                        """SELECT phash FROM images WHERE job_id=:jid
                        AND origin='generated' AND phash IS NOT NULL
                        ORDER BY created_at DESC LIMIT 1000""",
                        jid=jid,
                    )
                    nearest_hash = min(
                        (hash_distance(measurements["dhash"], r["phash"]) for r in hashes),
                        default=None,
                    )
                    with Image.open(io.BytesIO(raw)) as image:
                        nonblank = sum(ImageStat.Stat(image).stddev) > 6
                        thumb = image.copy()
                        thumb.thumbnail((256, 256))
                        thumbnail = io.BytesIO()
                        thumb.save(thumbnail, format="WEBP")
                    prefix = f"{wid}/jobs/{jid}/stages/{stage['stage_index']}/{run_kind}"
                    key = f"{prefix}/images/{image_id}.png"
                    thumb_key = key.replace("/images/", "/thumbs/").replace(".png", ".webp")
                    storage.put(key, raw)
                    storage.put(thumb_key, thumbnail.getvalue(), "image/webp")
                    edit_checks = []
                    if effective_params.get("operation") == "inpaint":
                        edit_checks = localized_checks(
                            raw,
                            storage.get(effective_params["image_key"]),
                            storage.get(effective_params["mask_key"]),
                        )
                    hard_pass = not duplicate and nonblank and label.get("safe") is not False
                    hard_pass = hard_pass and not any(
                        row[1] in {"fail", "error"} for row in edit_checks
                    )
                    # Missing embedding/detector verification remains visible as an error and
                    # routes outputs to human review instead of inventing a quality score.
                    status = "review" if hard_pass and semantic_result != "fail" else "rejected"
                    workspace_config = await one(
                        db, "SELECT settings FROM workspaces WHERE id=:id", id=wid
                    )
                    if (
                        status == "review"
                        and workspace_config["settings"].get("review_enabled") is False
                    ):
                        status = "rejected"
                    await query(
                        db,
                        """INSERT INTO images(id,workspace_id,job_id,stage_run_id,origin,
                        parent_image_id,storage_key,thumb_key,width,height,byte_size,sha256,seed,
                        adapter_id,adapter_version,prompt,params,is_preview,status,decision_reason)
                        VALUES (:id,:wid,:jid,:run,'generated',:parent,:key,:thumb,:w,:h,:size,:sha,
                        :seed,:adapter,'1',:prompt,CAST(:params AS jsonb),:preview,
                        CAST(:status AS image_status),:reason)""",
                        id=image_id,
                        wid=wid,
                        jid=jid,
                        run=run["id"],
                        parent=parent["id"] if parent else None,
                        key=key,
                        thumb=thumb_key,
                        w=size[0],
                        h=size[1],
                        size=len(raw),
                        sha=digest,
                        seed=effective_params.get("seed", index),
                        adapter=stage["adapter_id"],
                        prompt=effective_params.get("prompt", job["prompt"]),
                        params=json.dumps(effective_params),
                        preview=preview,
                        status=status,
                        reason="Independent evidence requires human review"
                        if status == "review"
                        else "Visual requirements or hard checks failed",
                    )
                    if effective_params.get("view_name"):
                        item_id = parent.get("item_id") if parent else None
                        item_id = item_id or uuid5(
                            run["id"], "item:" + str(effective_params["item_index"])
                        )
                        await query(
                            db,
                            """INSERT INTO job_items(id,workspace_id,job_id,attributes)
                            VALUES (:id,:wid,:jid,CAST(:attributes AS jsonb))
                            ON CONFLICT DO NOTHING""",
                            id=item_id,
                            wid=wid,
                            jid=jid,
                            attributes=json.dumps(
                                {
                                    "requested_views": stage["params"].get("views", []),
                                    "identity_validated": False,
                                }
                            ),
                        )
                        await query(
                            db,
                            "UPDATE images SET item_id=:item,view_name=:view WHERE id=:id",
                            item=item_id,
                            view=effective_params["view_name"],
                            id=image_id,
                        )
                    await query(
                        db,
                        "UPDATE images SET phash=:hash WHERE id=:id",
                        hash=measurements["dhash"],
                        id=image_id,
                    )
                    has_label = (
                        cls is not None
                        and semantic_result in {"pass", "warn"}
                        and (
                            label.get("provisional_class")
                            or label["confidence"] >= policy.get("min_semantic_confidence", 0.75)
                        )
                    )
                    label_type = plan["task_spec"]["label_type"]
                    negative_candidate = bool(
                        cls
                        and cls.get("is_negative")
                        and effective_params.get("target_class") == cls["name"]
                    )
                    supported_negative = False
                    annotation_result = None
                    if label_type != "classification":
                        has_label = False
                        if hard_pass and semantic_result != "fail":
                            annotation_result = await annotate(
                                raw,
                                [c["name"] for c in classes if not c.get("is_negative")],
                                label_type,
                            )
                            for annotation in annotation_result["annotations"]:
                                category = next(
                                    c for c in classes if c["name"] == annotation["class_name"]
                                )
                                mask_key = None
                                if annotation.get("mask_bytes"):
                                    mask_key = f"{prefix}/masks/{image_id}-{uuid7()}.png"
                                    storage.put(mask_key, annotation["mask_bytes"])
                                x, y, w, h = annotation["box"]
                                await query(
                                    db,
                                    """INSERT INTO labels
                                    (id,workspace_id,job_id,image_id,class_id,type,bbox_x,bbox_y,
                                    bbox_w,bbox_h,mask_key,mask_area_ratio,confidence,source)
                                    VALUES (:id,:wid,:jid,:image,:category,
                                    CAST(:kind AS label_type),
                                    :x,:y,:w,:h,:mask,:area,:confidence,'detector')""",
                                    id=uuid7(),
                                    wid=wid,
                                    jid=jid,
                                    image=image_id,
                                    category=category["id"],
                                    kind=label_type,
                                    x=x,
                                    y=y,
                                    w=w,
                                    h=h,
                                    mask=mask_key,
                                    area=annotation.get("mask_area_ratio"),
                                    confidence=annotation["confidence"],
                                )
                                has_label = True
                            if negative_candidate:
                                agreement = annotation_result.get("agreement", {})
                                supported_negative = (
                                    semantic_result == "pass"
                                    and annotation_result["outcome"] != "error"
                                    and not annotation_result["annotations"]
                                    and agreement.get("available")
                                    and agreement.get("independent_count") == 0
                                )
                                has_label = bool(supported_negative)
                                if not supported_negative:
                                    semantic_result = "warn"
                                    semantic_details["negative_absence"] = (
                                        "Independent absence evidence missing/disagrees"
                                    )
                    if has_label and (label_type == "classification" or supported_negative):
                        await query(
                            db,
                            """INSERT INTO labels(id,workspace_id,job_id,image_id,class_id,
                        type,confidence,source) VALUES (:id,:wid,:jid,:image,:cls,'classification',
                        :confidence,'detector')""",
                            id=uuid7(),
                            wid=wid,
                            jid=jid,
                            image=image_id,
                            cls=cls["id"],
                            confidence=label["confidence"],
                        )
                    embedding_evidence = {
                        "outcome": "warn",
                        "reason": "Within-job image embeddings unavailable",
                    }
                    features = domain.get("details", {}).pop("image_embedding", None)
                    if features is not None:
                        embedding_evidence = await record_embedding(
                            db,
                            job,
                            image_id,
                            features,
                            domain["details"].get("models", {}),
                            parent["id"] if parent else None,
                        )
                    checks = [
                        (
                            "V01",
                            "pass" if nonblank else "fail",
                            measurements,
                        ),
                        (
                            "V02",
                            "fail"
                            if duplicate
                            else "warn"
                            if nearest_hash is not None and nearest_hash <= 4
                            else "pass",
                            {
                                "sha256": digest.hex(),
                                "nearest_dhash_distance": nearest_hash,
                                "comparison_window": 1000,
                                "near_duplicate_threshold_calibrated": False,
                            },
                        ),
                        ("V03", embedding_evidence["outcome"], embedding_evidence),
                        (
                            "V06",
                            "warn",
                            {
                                "reason": "Uncalibrated class evidence; review subtle attributes",
                                "clip": domain.get("details", {}).get("clip", {}),
                                "vlm": domain.get("details", {}).get("vlm", {}),
                            },
                        ),
                        (
                            "V10",
                            "warn" if effective_params.get("reference_region") else "skip",
                            {
                                "reason": "Selected reference region needs reliable output "
                                "localization for comparison"
                                if effective_params.get("reference_region")
                                else "No paired localized reference crops; "
                                "crop comparison is inapplicable"
                            },
                        ),
                        (
                            "V11",
                            "warn",
                            {
                                "planned_variation": effective_params.get(
                                    "variation_assignment", {}
                                ),
                                "reason": "Planned values alone are not verified coverage",
                                "observed": False,
                                "vlm": domain.get("details", {}).get("vlm", {}),
                                "requirement_evidence": domain.get("details", {})
                                .get("clip", {})
                                .get("requirements", []),
                            },
                        ),
                        (
                            "V12",
                            "pass" if has_label else "error",
                            {
                                "label_type": label_type,
                                "real_annotations": has_label,
                                "supported_negative": bool(supported_negative),
                            },
                        ),
                        (
                            "V13",
                            "warn"
                            if effective_params.get("view_name")
                            else "pass"
                            if parent
                            else "skip",
                            {
                                "parent_image_id": str(parent["id"]) if parent else None,
                                "conditioning": effective_params.get("operation", "none"),
                                "source_sha256": effective_params.get("source_sha256"),
                                "identity_validated": False,
                                "notice": "Parent metadata alone is not image conditioning",
                            },
                        ),
                        (
                            "V14",
                            "error"
                            if label.get("safe") is None
                            else "pass"
                            if label["safe"]
                            else "fail",
                            {
                                "source": "ollama_vlm_advisory",
                                "vlm": domain.get("details", {}).get("vlm", {}),
                                "reason": "VLM safety is advisory; explicit review required",
                            }
                            if settings.vlm_enabled
                            else {"model": settings.planner_model}
                            if settings.external_inference_enabled
                            else {
                                "source": "unavailable",
                                "reason": "External visual inference disabled; "
                                "explicit content safety review required",
                            },
                        ),
                        ("V09", domain["outcome"], domain["details"]),
                        ("S01", semantic_result, semantic_details),
                    ]
                    if annotation_result is not None:
                        checks = [check for check in checks if check[0] not in {"V06", "V10"}]
                        checks.extend(
                            await spatial_checks(
                                db, jid, raw, classes, annotation_result["annotations"]
                            )
                        )
                        checks.extend(
                            [
                                (
                                    "V07",
                                    "warn" if has_label else "error",
                                    {
                                        "source": "real_localizer",
                                        "calibrated": False,
                                        "reason": annotation_result["reason"],
                                        "evidence": annotation_result.get("evidence", []),
                                        "independent_detector_agreement": annotation_result.get(
                                            "agreement", {}
                                        ),
                                    },
                                ),
                                (
                                    "V08",
                                    "warn",
                                    {"reason": "No calibrated reference box distribution"},
                                ),
                            ]
                        )
                    for check, outcome, details in checks + edit_checks:
                        await query(
                            db,
                            """INSERT INTO verification_results(workspace_id,job_id,
                            image_id,check_id,check_version,outcome,details,duration_ms)
                            VALUES (:wid,:jid,:image,:check,3,CAST(:outcome AS check_outcome),
                            CAST(:details AS jsonb),:duration)""",
                            wid=wid,
                            jid=jid,
                            image=image_id,
                            check=check,
                            outcome=outcome,
                            details=json.dumps(details),
                            duration=details.get("duration_ms"),
                        )
                    await query(
                        db,
                        """INSERT INTO image_decisions(workspace_id,job_id,image_id,
                        decision,actor,reason)
                        VALUES (:wid,:jid,:image,CAST(:status AS decision_value),
                        'system','Verification incomplete')""",
                        wid=wid,
                        jid=jid,
                        image=image_id,
                        status=status,
                    )
                    if status == "review":
                        await query(
                            db,
                            """INSERT INTO review_items(id,workspace_id,job_id,image_id,
                            reason) VALUES (:id,:wid,:jid,:image,'label_low_confidence')""",
                            id=uuid7(),
                            wid=wid,
                            jid=jid,
                            image=image_id,
                        )
                    await query(
                        db, """SELECT pg_advisory_xact_lock(hashtext(:wid))""", wid=str(wid)
                    )
                    available = (
                        await query(
                            db, "SELECT balance_after FROM credit_ledger ORDER BY id DESC LIMIT 1"
                        )
                    ).scalar()
                    for kind, amount, after in (
                        [
                            ("release", processing_credit, available + processing_credit),
                            ("debit", -processing_credit, available),
                        ]
                        if processing_credit
                        else []
                    ):
                        await query(
                            db,
                            """INSERT INTO credit_ledger(workspace_id,entry_type,amount,
                            balance_after,job_id,stage_run_id,description) VALUES (:wid,
                            CAST(:kind AS ledger_entry_type),:amount,:after,:jid,:run,
                            'Image processing')""",
                            wid=wid,
                            kind=kind,
                            amount=amount,
                            after=after,
                            jid=jid,
                            run=run["id"],
                        )
                    await query(
                        db,
                        """UPDATE jobs SET credits_held=credits_held-:charge,
                        credits_spent=credits_spent+:charge WHERE id=:id""",
                        id=jid,
                        charge=processing_credit,
                    )
                    await query(
                        db,
                        """UPDATE stage_runs SET generated_count=generated_count+1,
                        review_count=review_count+:review,rejected_count=rejected_count+:rejected,
                        credits_spent=credits_spent+:charge WHERE id=:id""",
                        id=run["id"],
                        charge=processing_credit,
                        review=int(status == "review"),
                        rejected=int(status == "rejected"),
                    )
                    await query(
                        db,
                        """INSERT INTO job_metrics(ts,workspace_id,job_id,metric,value,labels)
                        SELECT clock_timestamp(),workspace_id,job_id,'generated',generated_count,
                            jsonb_build_object('stage_run_id',id,'run_kind',run_kind,'stage_index',stage_index)
                        FROM stage_runs WHERE id=:id""",
                        id=run["id"],
                    )
            async with factory()() as db, db.begin():
                await set_tenant(db, wid)
                job = await locked_job(db, jid)
                evidence = await one(
                    db,
                    """SELECT count(DISTINCT i.id) AS generated,
                    count(DISTINCT i.id) FILTER(WHERE v.outcome='pass'
                      AND i.status IN ('review','accepted')) AS supported,
                    COALESCE(max(COALESCE((i.params->>'candidate_index')::bigint,i.seed)),0)
                    AS max_seed FROM images i
                    LEFT JOIN LATERAL (SELECT outcome FROM verification_results
                        WHERE image_id=i.id AND check_id='S01'
                        ORDER BY created_at DESC,id DESC LIMIT 1) v ON true
                    WHERE i.stage_run_id=:id""",
                    id=run["id"],
                )
                summary = {
                    "semantic_supported": evidence["supported"],
                    "target": target,
                    "candidates_used": evidence["generated"],
                    "candidate_limit": limit,
                    "refinement_rounds_used": int(evidence["max_seed"]) // target,
                    "stop": "supporting_evidence_target"
                    if evidence["supported"] >= target
                    else "bounded_without_sufficient_evidence",
                }
                await query(
                    db,
                    """UPDATE stage_runs SET status=CAST(:status AS stage_run_status),
                    finished_at=now(),gate_result=COALESCE(gate_result,'{}'::jsonb)
                        ||CAST(:summary AS jsonb)
                    WHERE id=:id""",
                    id=run["id"],
                    status="completed_partial"
                    if intelligent and evidence["supported"] < target
                    else "completed",
                    summary=json.dumps(summary),
                )
                await compact_embeddings(db, job)
                if preview:
                    continue
                current = await one(
                    db,
                    """SELECT count(*) FILTER (WHERE status='accepted') AS accepted,
                    count(*) AS generated FROM images WHERE stage_run_id=:id""",
                    id=run["id"],
                )
                rate = current["accepted"] / max(1, current["generated"])
                if stage["checkpoint_after"] or rate < stage["gates"].get("min_accept_rate", 0.35):
                    await change_state(
                        db, job, "awaiting_checkpoint", reason="Review outputs before continuing"
                    )
                    await query(
                        db,
                        "UPDATE jobs SET stage_cursor=:stage WHERE id=:id",
                        stage=stage["stage_index"] + 1,
                        id=jid,
                    )
                    return
        async with factory()() as db, db.begin():
            await set_tenant(db, wid)
            job = await locked_job(db, jid)
            if preview:
                await settle_hold(db, job)
                await change_state(db, job, "preview_ready", reason="Preview ready for inspection")
            else:
                await finalize(db, job)
    except Exception as error:
        async with factory()() as db, db.begin():
            await set_tenant(db, wid)
            job = await locked_job(db, jid)
            if job["state"] in {"running", "preview_running", "finalizing"}:
                await change_state(db, job, "failed", reason="Worker error")
                await settle_hold(db, job)
                await query(
                    db,
                    """UPDATE stage_runs SET status='failed',finished_at=now()
                    WHERE job_id=:id AND status='running'""",
                    id=jid,
                )
                await query(
                    db,
                    "UPDATE jobs SET error=CAST(:error AS jsonb) WHERE id=:id",
                    error=json.dumps(
                        {
                            "code": "adapter_error",
                            "message": str(error)[:600],
                            **(
                                {"provider_details": error.details}
                                if hasattr(error, "details")
                                else {}
                            ),
                        }
                    ),
                    id=jid,
                )
        raise


async def build_export(workspace_id, job_id, export_id):
    async with factory()() as db, db.begin():
        wid, jid, eid = UUID(workspace_id), UUID(job_id), UUID(export_id)
        await set_tenant(db, wid)
        export = await one(db, "SELECT * FROM exports WHERE id=:id FOR UPDATE", id=eid)
        if not export or export["status"] == "ready":
            return
        await query(db, "UPDATE exports SET status='running' WHERE id=:id", id=eid)
        rows = await export_candidates(db, jid, export["config"].get("include_review", False))
        classes = await all_rows(
            db, "SELECT * FROM job_classes WHERE job_id=:id AND active ORDER BY position", id=jid
        )
        negative_classes = [category for category in classes if category.get("is_negative")]
        if export["format"] != "imagefolder":
            classes = [category for category in classes if not category.get("is_negative")]
        class_map = {cls["id"]: index for index, cls in enumerate(classes)}
        coco_image_ids = {}
        ancestry = await all_rows(
            db,
            """SELECT id,parent_image_id,item_id,origin,sha256
            FROM images WHERE job_id=:id""",
            id=jid,
        )
        group_map = lineage_groups(ancestry)
        groups = sorted({group_map[r["id"]] for r in rows})
        rng = random.Random(export["config"]["seed"])
        rng.shuffle(groups)
        splits = export["config"]["splits"]
        assignments = {
            group: (
                "train"
                if index / max(1, len(groups)) < splits["train"]
                else "val"
                if index / max(1, len(groups)) < splits["train"] + splits["val"]
                else "test"
            )
            for index, group in enumerate(groups)
        }
        manifest = []
        seen = set()
        coco = {
            s: {
                "images": [],
                "annotations": [],
                "categories": [{"id": index, "name": c["name"]} for index, c in enumerate(classes)],
            }
            for s in ["train", "val", "test"]
        }
        data = io.BytesIO()
        try:
            if not rows:
                raise ValueError("No eligible final-stage images")
            if any((await image_acceptance(db, {r["id"] for r in rows})).values()):
                raise ValueError("Export cannot bypass required label, safety or visual evidence")
            if export["format"] == "imagefolder":
                label_counts = Counter(row["id"] for row in rows)
                if (
                    any(row["type"] != "classification" for row in rows)
                    or max(label_counts.values()) > 1
                ):
                    raise ValueError(
                        "ImageFolder requires exactly one classification label per image"
                    )
            yolo_labels = {}
            with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
                for row in rows:
                    split = assignments[group_map[row["id"]]]
                    cls = class_map.get(row["class_id"])
                    fmt = export["format"]
                    path = (
                        f"{split}/{cls}/{row['id']}.png"
                        if fmt == "imagefolder"
                        else f"images/{split}/{row['id']}.png"
                    )
                    if row["id"] not in seen:
                        coco_image_ids[row["id"]] = len(coco_image_ids) + 1
                        raw = storage.get(row["storage_key"])
                        archive.writestr(path, raw)
                        seen.add(row["id"])
                        manifest.append(
                            {
                                "id": str(row["id"]),
                                "path": path,
                                "is_synthetic": True,
                                "sha256": hashlib.sha256(raw).hexdigest(),
                                "adapter": row["adapter_id"],
                                "adapter_version": row["adapter_version"],
                                "seed": row["seed"],
                                "parent_image_id": str(row["parent_image_id"])
                                if row["parent_image_id"]
                                else None,
                                "params": row["params"],
                                "group_id": group_map[row["id"]],
                                "item_id": str(row["item_id"]) if row["item_id"] else None,
                                "view_name": row["view_name"],
                                "review_status": row["status"],
                                "negative_example": bool(row.get("is_negative")),
                                "negative_class_id": str(row["class_id"])
                                if row.get("is_negative")
                                else None,
                            }
                        )
                        coco[split]["images"].append(
                            {
                                "id": coco_image_ids[row["id"]],
                                "file_name": path,
                                "width": row["width"],
                                "height": row["height"],
                            }
                        )
                    if row.get("is_negative") and fmt in {"yolo", "coco"}:
                        if row["type"] != "classification":
                            raise ValueError(
                                "Negative spatial examples cannot have object geometry"
                            )
                        if fmt == "yolo":
                            yolo_labels.setdefault(f"labels/{split}/{row['id']}.txt", [])
                        continue
                    if cls is None:
                        raise ValueError("Annotation class is not active in this dataset")
                    if fmt == "yolo":
                        if row["type"] == "mask":
                            polygon = mask_polygon(storage.get(row["label_mask"]))
                            text = (
                                str(cls)
                                + " "
                                + " ".join(str(v) for point in polygon for v in point)
                                + "\n"
                            )
                        elif row["type"] == "bbox":
                            center_x = row["bbox_x"] + row["bbox_w"] / 2
                            center_y = row["bbox_y"] + row["bbox_h"] / 2
                            text = f"{cls} {center_x} {center_y} {row['bbox_w']} {row['bbox_h']}\n"
                        else:
                            raise ValueError("YOLO requires bounding-box or mask labels")
                        yolo_labels.setdefault(f"labels/{split}/{row['id']}.txt", []).append(text)
                    if fmt == "coco":
                        if row["type"] not in {"bbox", "mask"}:
                            raise ValueError("COCO requires bounding-box or mask labels")
                        box = [
                            row["bbox_x"] * row["width"],
                            row["bbox_y"] * row["height"],
                            row["bbox_w"] * row["width"],
                            row["bbox_h"] * row["height"],
                        ]
                        annotation = {
                            "id": len(coco[split]["annotations"]) + 1,
                            "image_id": coco_image_ids[row["id"]],
                            "category_id": cls,
                            "bbox": box,
                            "area": box[2] * box[3],
                            "iscrowd": 0,
                        }
                        if row["type"] == "mask":
                            annotation["segmentation"] = mask_rle(storage.get(row["label_mask"]))
                            annotation["area"] = sum(annotation["segmentation"]["counts"][1::2])
                        coco[split]["annotations"].append(annotation)
                for path, lines in yolo_labels.items():
                    archive.writestr(path, "".join(lines))
                if export["format"] == "coco":
                    for split, document in coco.items():
                        archive.writestr(f"annotations/{split}.json", json.dumps(document))
                if export["format"] == "yolo":
                    archive.writestr(
                        "data.yaml",
                        "train: images/train\nval: images/val\ntest: images/test\nnames: "
                        + json.dumps([c["name"] for c in classes]),
                    )
                document = {
                    "schema_version": "1.0",
                    "job_id": job_id,
                    "is_synthetic": True,
                    "images": manifest,
                    "classes": [
                        {"id": index, "name": c["name"]} for index, c in enumerate(classes)
                    ],
                    "splits": splits,
                    "negative_categories": [
                        {"id": str(c["id"]), "name": c["name"], "description": c["description"]}
                        for c in negative_classes
                    ],
                    "seed": export["config"]["seed"],
                }
                archive.writestr("manifest.json", json.dumps(document))
            key = f"{wid}/jobs/{jid}/exports/{eid}/dataset.zip"
            storage.put(key, data.getvalue(), "application/zip")
            await query(
                db,
                """UPDATE exports SET status='ready',storage_key=:key,
                byte_size=:size,image_count=:count,manifest=CAST(:manifest AS jsonb),
                ready_at=now(),expires_at=:expires WHERE id=:id""",
                key=key,
                size=len(data.getvalue()),
                count=len(seen),
                manifest=json.dumps(document),
                expires=datetime.now(UTC) + timedelta(days=7),
                id=eid,
            )
        except Exception as error:
            await query(
                db,
                "UPDATE exports SET status='failed',error=:error WHERE id=:id",
                id=eid,
                error=str(error)[:300],
            )
