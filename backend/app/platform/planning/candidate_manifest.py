"""Compile one approved candidate using existing assignment and prompt utilities."""

from app.platform.planning.planning_intelligence import (
    candidate_class,
    candidate_parameters,
    compile_generation,
)


def compile_candidate(stage, index, feedback=None):
    params = candidate_parameters(stage["params"], index)
    if params.get("classes"):
        params["target_class"] = candidate_class(params["classes"], index, params)
        if (
            not params.get("views")
            and feedback
            and feedback.get("target_class") in params["classes"]
        ):
            params["target_class"] = feedback["target_class"]
    if params.get("visual_requirements"):
        params = compile_generation(
            {**stage, "params": params},
            params["visual_requirements"],
            params.get("reference_analysis", []),
            feedback,
        )
    return params
