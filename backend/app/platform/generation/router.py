"""Deterministic strategy resolution against the authoritative capability registry."""

from app.platform.generation import cloudflare_images
from app.platform.planning.planning_intelligence import OPERATIONS


class StrategyUnavailable(ValueError):
    """Semantic intent has no permitted, compatible execution route."""


def resolve_generation_strategy(spec, registry, change_extent="moderate", pixel_required=False):
    """Prefer compatible direct conditioning; approximate ordinary creation when unavailable."""
    try:
        return _resolve_generation_strategy(spec, registry, change_extent, pixel_required)
    except StrategyUnavailable as original:
        if (
            (spec.operation or "create") not in {"create", "vary"}
            or spec.reference_purpose == "source_edit"
            or spec.edit_region
            or spec.mask_asset_id
        ):
            raise
        if (
            len(spec.references) == 1
            and not spec.reference_region
            and spec.reference_purpose == "source_variation"
        ):
            source = spec.model_copy(
                update={
                    "operation": "vary",
                    "reference_transfer": "direct",
                    "reference_purpose": "source_variation",
                    "reference_role": "source",
                    "reference_region": None,
                }
            )
            try:
                return _resolve_generation_strategy(source, registry, "moderate")
            except StrategyUnavailable:
                pass
        projection = spec.model_copy(
            update={
                "operation": "create",
                "reference_transfer": "direct",
                "reference_purpose": None,
                "reference_role": "none",
                "references": [],
                "reference_region": None,
            }
        )
        try:
            return _resolve_generation_strategy(projection, registry)
        except StrategyUnavailable:
            raise original from None


def _resolve_generation_strategy(spec, registry, change_extent="moderate", pixel_required=False):
    """Resolve intent against existing live registry entries, never by reference presence alone."""
    purpose = spec.reference_purpose or {
        "structure": "structure",
        "identity": "identity",
        "source": "source_variation",
    }.get(
        spec.reference_role,
        "appearance" if pixel_required else "descriptive" if spec.references else "none",
    )
    if getattr(spec, "reference_transfer", "direct") == "semantic":
        if purpose not in {"attribute", "appearance"} or spec.operation != "create":
            raise StrategyUnavailable(
                "Semantic transfer cannot replace identity, structure or source editing"
            )
        if spec.edit_region or spec.mask_asset_id or spec.edit_target:
            raise StrategyUnavailable("Semantic transfer cannot perform localized source editing")
        descriptive = spec.model_copy(
            update={
                "references": [],
                "reference_purpose": None,
                "reference_role": "none",
                "reference_region": None,
                "reference_transfer": "direct",
            }
        )
        return _resolve_generation_strategy(descriptive, registry)
    if purpose == "identity":
        raise StrategyUnavailable(
            "Exact identity preservation is not guaranteed by the configured models. "
            "An appearance-only request requires your explicit revised request and approval."
        )
    localized = bool(spec.edit_region or spec.mask_asset_id or spec.edit_target)
    if purpose == "structure":
        candidates = [("diffusers_controlnet", "create")]
    elif spec.operation == "edit" or purpose == "source_edit":
        candidates = [("diffusers_inpaint", "edit")]
        if not localized:
            candidates.append(("diffusers_img2img", "vary"))
    elif purpose in {"appearance", "attribute"} or (pixel_required and purpose == "descriptive"):
        candidates = [("diffusers_ip_adapter", "create")]
    elif purpose == "source_variation":
        candidates = (
            [("diffusers_ip_adapter", "create")]
            if change_extent == "substantial"
            else [("diffusers_img2img", "vary")]
        )
    else:
        candidates = [("diffusers_t2i", "create")]
    reasons = []
    for identifier, mode in candidates:
        row = registry.get(identifier, {})
        provider = row.get("execution_provider", row.get("fallback_provider", "gpu"))
        operation = OPERATIONS[identifier]
        if row.get("enabled") is False or row.get("available") is False or not row:
            reasons.extend(
                row.get("runtime_blockers") or [identifier + " is unavailable or disabled"]
            )
            continue
        if any(value is False for value in row.get("permission", {}).values()):
            reasons.append(identifier + " is disabled by administrator/workspace permission")
            continue
        if mode not in row.get("capabilities", {}).get("modes", []):
            reasons.append(identifier + " does not support " + mode)
            continue
        labels = row.get("operation_contract", {}).get("output_label_types")
        if labels is not None and spec.label_type not in labels:
            reasons.append(
                identifier + " has no configured " + spec.label_type + " annotation pipeline"
            )
            continue
        profile = row.get("capabilities", {}).get("model_profile", {})
        if profile.get("operations") is not None and operation not in profile["operations"]:
            reasons.append("Selected model does not support " + operation)
            continue
        if provider == cloudflare_images.PROVIDER:
            model = row.get("execution_model")
            if model and operation not in cloudflare_images.MODEL_CAPABILITIES.get(model, {}).get(
                "operations", []
            ):
                reasons.append(
                    "Selected Cloudflare model does not implement source editing"
                    if operation == "image_to_image"
                    else "Configured Cloudflare model does not support " + operation
                )
                continue
            expected = "source_edit" if spec.operation == "edit" else purpose
            supported = row.get("operation_contract", {}).get(
                "reference_semantics",
                ["none"] if operation == "text_to_image" else ["source_variation", "source_edit"],
            )
            if operation not in {"text_to_image", "image_to_image"} or expected not in supported:
                reasons.append("Cloudflare fallback cannot satisfy " + purpose + " conditioning")
                continue
            if (
                spec.label_type
                not in row.get("operation_contract", {}).get(
                    "output_label_types", ["classification"]
                )
                or len(spec.references) > 1
                or localized
                or spec.reference_region
            ):
                reasons.append(
                    "Cloudflare requires an available annotation pipeline with text "
                    "or one whole source image only"
                )
                continue
            model = row.get("execution_model")
            if (
                model
                and operation == "image_to_image"
                and model != "@cf/black-forest-labs/flux-2-klein-4b"
            ):
                reasons.append("Selected Cloudflare model does not implement source editing")
                continue
        # Whole-source editing is not an equivalent replacement for local masked editing.
        if (
            identifier == "diffusers_img2img"
            and spec.operation == "edit"
            and provider != cloudflare_images.PROVIDER
        ):
            continue
        return identifier, mode, provider
    hosted = {
        identifier: r
        for identifier, r in registry.items()
        if r.get("fallback_provider") == cloudflare_images.PROVIDER
        or r.get("execution_provider") == cloudflare_images.PROVIDER
    }
    alternatives = " No reference requirement was removed."
    if hosted:
        supported = []
        for identifier, description in (
            ("diffusers_t2i", "classification text generation (no exact reference preservation)"),
            (
                "diffusers_img2img",
                "classification whole-source edit (not attribute/structure/identity preservation)",
            ),
        ):
            row = hosted.get(identifier, {})
            model = row.get("execution_model")
            if (
                row.get("enabled")
                and row.get("available") is not False
                and not any(v is False for v in row.get("permission", {}).values())
                and (
                    not model
                    or OPERATIONS[identifier]
                    in cloudflare_images.MODEL_CAPABILITIES.get(model, {}).get("operations", [])
                )
            ):
                supported.append(description)
        alternatives += (
            (
                " Cloudflare alternatives require your revised request and approval: "
                + "; ".join(supported)
                + "."
            )
            if supported
            else (" No Cloudflare alternative is currently permitted/configured.")
        )
    else:
        alternatives += (
            " Connect/configure a compatible permitted worker, or explicitly "
            "revise the reference requirements and approve a new plan."
        )
    raise StrategyUnavailable(
        "No compatible strategy for "
        + purpose
        + ": "
        + "; ".join(dict.fromkeys(reasons))
        + "."
        + alternatives
    )
