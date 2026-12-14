import json

from app.platform.generation import cloudflare_images
from app.platform.generation.gpu import available
from app.platform.persistence.database import all_rows
from app.platform.planning.planning_intelligence import MODEL_PROFILES, OPERATIONS, SDXL
from app.platform.verification.quality import quality_signature


def operation_contract(adapter_id):
    operation = OPERATIONS.get(adapter_id)
    local = operation in {"procedural", "composite"}
    return {
        "schema_version": "1.0",
        "operation": operation,
        "implemented": operation is not None,
        "input_required": operation not in {None, "text_to_image"},
        "output_label_types": ["classification"],
        "conditioning": "pixels"
        if operation in {"image_to_image", "inpaint", "ip_adapter", "controlnet_canny", "composite"}
        else "none",
        "mask_required": operation in {"inpaint", "composite"},
        "auxiliary_models": ["h94/IP-Adapter"]
        if operation == "ip_adapter"
        else ["diffusers/controlnet-canny-sdxl-1.0"]
        if operation == "controlnet_canny"
        else [],
        "parameter_keys": MODEL_PROFILES[SDXL]["parameter_keys"]
        if not local
        else ["source_asset_id", "background_asset_id", "mask_asset_id", "placement_region"]
        if operation == "composite"
        else ["brightness", "contrast"],
        "max_side": 1024 if not local else 2048,
        "vram_gb": None,
        "vram_basis": "not_benchmarked",
        "license": "CreativeML Open RAIL++-M" if not local else "project-code",
        "license_status": "commercial_review_required" if not local else "local",
        "worker_protocol": 2
        if operation in {"image_to_image", "inpaint", "ip_adapter", "controlnet_canny"}
        else 1,
        "quality_validated": False,
        "validation_status": "pending_live_quality",
        "experimental": True,
        "limitations": MODEL_PROFILES[SDXL]["limitations"]
        if not local
        else [
            "Supplied binary cutout and background required; no relighting or occlusion synthesis"
        ]
        if operation == "composite"
        else ["Photometric variation only; no semantic synthesis"],
    }


async def generator_registry(db, workspace_id):
    from app.core.settings import get_settings
    from app.platform.verification.verification import verifier_status

    status = await verifier_status(db)
    selected_model = getattr(get_settings(), "gpu_model", SDXL)
    provider_choice = getattr(get_settings(), "generation_provider", "auto")
    localization = (
        status.get("localization", {}) if get_settings().verifier_localization_enabled else {}
    )
    workers = await all_rows(
        db,
        """SELECT capabilities FROM gpu_workers WHERE revoked_at IS NULL AND provider=:provider
        AND models @> CAST(:models AS jsonb)
        AND expires_at>now() AND last_seen_at>now()-interval '2 minutes'""",
        provider=get_settings().gpu_provider,
        models=json.dumps([selected_model]),
    )
    reviews = await all_rows(
        db,
        """SELECT id,adapter_id,label_type,signature,expires_at FROM quality_reviews
        WHERE revoked_at IS NULL AND expires_at>now() ORDER BY created_at""",
    )
    rows = await all_rows(
        db,
        """SELECT a.id,a.name,a.kind,a.capabilities,a.cost_model,
        a.enabled,COALESCE(w.enabled,true) AS workspace_enabled
        FROM adapters a LEFT JOIN workspace_adapter_configs w
        ON w.adapter_id=a.id AND w.workspace_id=:wid WHERE a.kind='generator'""",
        wid=workspace_id,
    )
    result = {}
    for row in rows:
        item = dict(row)
        operation = OPERATIONS.get(item["id"])
        globally_enabled = item["enabled"]
        runtime = operation in {"procedural", "composite"}
        if operation and operation not in {"procedural", "composite"}:
            runtime = await available(db, selected_model, operation)
            if provider_choice == cloudflare_images.PROVIDER:
                runtime = False
            if (
                operation in {"text_to_image", "image_to_image"}
                and not runtime
                and provider_choice != "gpu"
                and cloudflare_images.configured(get_settings())
            ):
                runtime = True
                item["fallback_provider"] = cloudflare_images.PROVIDER
            if operation in {"ip_adapter", "controlnet_canny"}:
                runtime = runtime and get_settings().gpu_advanced_enabled
            item["capabilities"] = {
                **item["capabilities"],
                "operation": operation,
                "model": selected_model,
                "model_profile": MODEL_PROFILES[selected_model],
            }
        if (
            operation not in {"procedural", "composite", None}
            and not item.get("fallback_provider")
            and selected_model not in getattr(get_settings(), "gpu_allowed_models", [SDXL])
        ):
            runtime = False
        item["available"] = runtime
        workspace_enabled = item.pop("workspace_enabled")
        item["enabled"] = bool(globally_enabled and runtime and workspace_enabled)
        item["permission"] = {
            "global": bool(globally_enabled),
            "workspace": bool(workspace_enabled),
        }
        item["runtime_blockers"] = []
        if not globally_enabled:
            item["runtime_blockers"].append("Adapter disabled by global configuration")
        if not workspace_enabled:
            item["runtime_blockers"].append("Adapter disabled in this workspace")
        if not runtime:
            item["runtime_blockers"].append("No compatible online worker or operation support")
        if operation not in {"procedural", "composite", None} and selected_model not in getattr(
            get_settings(), "gpu_allowed_models", [SDXL]
        ):
            item["runtime_blockers"].append(
                "Selected checkpoint is outside the configured model allowlist"
            )
        if (
            operation in {"ip_adapter", "controlnet_canny"}
            and not get_settings().gpu_advanced_enabled
        ):
            item["runtime_blockers"].append("Advanced generation disabled in backend settings")
        item["healthy"] = bool(runtime)
        item["operation_contract"] = operation_contract(item["id"])
        item["execution_provider"] = item.get("fallback_provider", get_settings().gpu_provider)
        item["execution_model"] = selected_model
        if item.get("fallback_provider"):
            item["execution_model"] = (
                getattr(get_settings(), "cloudflare_model_id_schnell", "")
                if operation == "text_to_image"
                else ""
            ) or getattr(
                get_settings(), "cloudflare_model_id_klein", "@cf/black-forest-labs/flux-2-klein-4b"
            )
            item["operation_contract"]["reference_semantics"] = (
                ["none"] if operation == "text_to_image" else ["source_variation", "source_edit"]
            )
            item["capabilities"]["model"] = item["execution_model"]
            item["capabilities"]["model_profile"] = {
                **cloudflare_images.MODEL_CAPABILITIES[item["execution_model"]],
                "limitations": [
                    "No IP-Adapter, ControlNet or masked editing contract; "
                    "semantic transfer is text-only and approximate"
                ],
            }
        if (
            provider_choice == cloudflare_images.PROVIDER
            and not item.get("fallback_provider")
            and operation not in {"procedural", "composite", None}
        ):
            item["runtime_blockers"].append(
                "Selected Cloudflare provider does not implement this conditioning operation"
            )
        if operation not in {"procedural", "composite", None}:
            item["operation_contract"]["limitations"] = item["capabilities"]["model_profile"][
                "limitations"
            ]
            if item.get("fallback_provider") or selected_model != SDXL:
                item["operation_contract"]["license"] = (
                    "Selected checkpoint model card; operator review required"
                )
        manifests = {
            json.dumps(
                {
                    "generation_revision": w["capabilities"]["model_revision"],
                    "generation_implementation": w["capabilities"].get(
                        "worker_implementation_sha256"
                    ),
                    "auxiliary": w["capabilities"].get("auxiliary_revisions", {}),
                },
                sort_keys=True,
            )
            for w in workers
            if w["capabilities"].get("model_revision")
            and operation in w["capabilities"].get("operations", [])
        }
        basis = json.loads(next(iter(manifests))) if len(manifests) == 1 else {}
        if operation in {"procedural", "composite"}:
            basis = {"generation_revision": "local-cv-v2", "auxiliary": {}}
        basis.update(
            generation_model=item["execution_model"],
            verification=status.get("models", {}),
            localization=localization.get("revisions", {}),
        )
        item["validation_basis"] = basis
        item["quality_releases"] = {}
        for label_type in ("classification", "bbox", "mask"):
            signature = quality_signature(item["id"], basis, label_type)
            for review in reviews:
                if (
                    signature
                    and review["adapter_id"] == item["id"]
                    and review["label_type"] == label_type
                    and review["signature"] == signature
                ):
                    item["quality_releases"][label_type] = {
                        **dict(review),
                        "id": str(review["id"]),
                        "expires_at": review["expires_at"].isoformat(),
                        "scope": "manual_review_only",
                    }
        if localization.get("enabled") and localization.get("detector_ready"):
            item["operation_contract"]["output_label_types"].append("bbox")
            item["operation_contract"]["auxiliary_models"].append(
                "IDEA-Research/grounding-dino-tiny"
            )
            if localization.get("segmenter_ready"):
                item["operation_contract"]["output_label_types"].append("mask")
                item["operation_contract"]["auxiliary_models"].append("facebook/sam-vit-base")
        if item.get("fallback_provider"):
            item["quality_releases"] = {}
            item["operation_contract"]["limitations"] = [
                *item["operation_contract"]["limitations"],
                "Cloudflare dataset labels require the configured annotation and review pipeline.",
            ]
        result[item["id"]] = item
    return result
