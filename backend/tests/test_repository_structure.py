"""Offline import/entrypoint contracts for the responsibility-based package layout."""

import ast
import importlib
from pathlib import Path

import pytest
from celery.app.utils import find_app
from uvicorn.importer import import_from_string

PLATFORM = Path(__file__).parents[1] / "app/platform"


def test_platform_root_contains_only_public_facades():
    assert {path.name for path in PLATFORM.glob("*.py")} == {"__init__.py", "api.py", "views.py"}
    assert not (PLATFORM / "execution.py").exists()
    assert not (PLATFORM / "verification.py").exists()


@pytest.mark.parametrize(
    "path",
    sorted(
        str(path.relative_to(PLATFORM)).replace("\\", "/")
        for path in PLATFORM.rglob("*.py")
        if path.name != "__init__.py"
    ),
)
def test_every_authoritative_platform_module_imports(path):
    name = "app.platform." + path[:-3].replace("/", ".")
    module = importlib.import_module(name)
    assert Path(module.__file__).resolve() == (PLATFORM / path).resolve()


def test_imports_do_not_depend_on_removed_root_aliases():
    removed = {
        "acceptance",
        "admin",
        "annotations",
        "auth",
        "cloudflare_images",
        "contracts",
        "database",
        "dataset_artifacts",
        "embeddings",
        "errors",
        "events",
        "gpu",
        "gpu_relay",
        "inference_budget",
        "oauth",
        "planner",
        "planning_evidence",
        "planning_graph",
        "planning_intelligence",
        "quality",
        "rate_limits",
        "registry",
        "results",
        "security",
        "storage",
        "verification_tools",
        "webhooks",
        "workers",
    }
    for path in PLATFORM.parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                if node.module == "app.platform":
                    assert not removed.intersection(a.name for a in node.names), path
                if node.module:
                    assert node.module not in {"app.platform." + name for name in removed}, path


def test_runtime_entrypoints_and_queued_task_names_are_preserved():
    assert import_from_string("app.main:app").title
    assert import_from_string("app.platform.generation.gpu_relay:app").routes
    celery = find_app("app.platform.execution.workers:celery")
    assert {name for name in celery.tasks if name.startswith("fablis.")} == {
        "fablis.dispatch",
        "fablis.prune_caches",
        "fablis.plan",
        "fablis.run",
        "fablis.export",
        "fablis.webhook",
    }


def test_openapi_resolves_nested_runtime_routers_without_startup_io():
    app = import_from_string("app.main:app")
    paths = app.openapi()["paths"]
    expected = {
        "/api/v1/auth/login": "post",
        "/api/v1/jobs/{jid}/plans/{version}/approve": "post",
        "/api/v1/jobs/{jid}/preview": "post",
        "/api/v1/jobs/{jid}/exports": "post",
        "/api/v1/internal/gpu/enroll": "post",
        "/api/v1/internal/gpu/claim": "post",
        "/api/v1/internal/gpu/tasks/{task_id}/complete": "post",
    }
    for path, method in expected.items():
        assert method in paths[path]


def test_quality_hashes_read_relocated_sources_and_standalone_implementations():
    from app.platform.verification.quality import implementation_signatures, pipeline_signature

    implementations = implementation_signatures()
    assert implementations["worker"] and implementations["verifier"]
    assert len(pipeline_signature()) == 64
