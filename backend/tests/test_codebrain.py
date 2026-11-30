"""The Code Brain port: the project's provider, the "none" provider that keeps today's behaviour, and the boundary
that lets a provider be swapped or removed (the Studio reaches a Code Brain only through app.codebrain)."""

import ast
from pathlib import Path

import pytest
import yaml

from app import codebrain, projects, settings_store
from app.codebrain import CodeBrain, NullCodeBrain, get_codebrain
from app.codebrain.models import Citation, DomainAnchor, FeatureAnchor, FeatureRef, FileRef

APP = Path(__file__).resolve().parents[1] / "app"
CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "codebrain" / "v1" / "openapi.yaml"
FEATURE = FeatureRef(domain="loan", key="create-loan")


@pytest.fixture(autouse=True)
def no_provider(client):
    settings_store.update_project(projects.DEFAULT, {"codebrain_provider": "none", "codebrain_url": ""})
    yield
    settings_store.update_project(projects.DEFAULT, {"codebrain_provider": "none", "codebrain_url": ""})


def test_projects_have_no_code_graph_by_default():
    brain = get_codebrain()
    assert isinstance(brain, NullCodeBrain) and isinstance(brain, CodeBrain)
    assert brain.name == "none"


def test_without_a_graph_every_answer_says_none_is_available():
    brain = get_codebrain(projects.DEFAULT)
    p = projects.DEFAULT
    results = [brain.feature_context(p, FEATURE), brain.task_pack(p, "run-1", "modular_monolith", FEATURE),
               brain.impact(p, feature=FEATURE), brain.reuse_check(p, "create a loan"),
               brain.sync(p, "monolith", "abc123"), brain.status(p),
               brain.register_anchors(p, [DomainAnchor(key="loan")], [FeatureAnchor(feature=FEATURE)])]
    for r in results:
        assert r.provider == "none" and r.available is False and r.message
    pack = results[0]
    assert pack.feature == FEATURE and pack.facts == []
    assert results[4].accepted is False


def test_impact_without_a_graph_keeps_the_files_named():
    files = [FileRef(repo="monolith", path="src/main/java/LoanService.java", reason="carved out")]
    result = get_codebrain().impact(projects.DEFAULT, files=files)
    assert result.files == files and result.callers == [] and result.hotspots == []


def test_provider_must_be_a_known_one():
    with pytest.raises(KeyError, match="codebrain_provider must be one of"):
        settings_store.update_project(projects.DEFAULT, {"codebrain_provider": "cogito"})
    with pytest.raises(KeyError, match="http"):
        settings_store.update_project(projects.DEFAULT, {"codebrain_url": "codebrain:8080"})
    settings_store.update_project(projects.DEFAULT, {"codebrain_url": "http://codebrain:8080"})


def test_an_unknown_or_failing_provider_falls_back_to_none(monkeypatch):
    monkeypatch.setattr(settings_store, "get_project", lambda project: {"codebrain_provider": "gone"})
    brain = get_codebrain(projects.DEFAULT)
    assert isinstance(brain, NullCodeBrain) and "gone" in brain.message

    def broken(settings):
        raise RuntimeError("no URL")

    monkeypatch.setitem(codebrain.PROVIDERS, "broken", broken)
    monkeypatch.setattr(settings_store, "get_project", lambda project: {"codebrain_provider": "broken"})
    brain = get_codebrain(projects.DEFAULT)
    assert isinstance(brain, NullCodeBrain) and "no URL" in brain.message


def test_a_registered_provider_is_used(monkeypatch):
    class Fake(NullCodeBrain):
        name = "fake"

    monkeypatch.setitem(codebrain.PROVIDERS, "fake", lambda settings: Fake())
    settings_store.update_project(projects.DEFAULT, {"codebrain_provider": "fake"})
    assert get_codebrain().name == "fake"


def test_citation_label():
    c = Citation(repo="monolith", sha="0123456789abcdef", path="a/B.java", start_line=10, end_line=24)
    assert c.label() == "a/B.java:10-24@0123456789"
    assert Citation(repo="m", sha="0123456789abcdef", path="x.xml").label() == "x.xml@0123456789"


def test_the_contract_covers_every_port_method():
    """contracts/codebrain/v1/openapi.yaml is the port over HTTP: each method has its operation."""
    spec = yaml.safe_load(CONTRACT.read_text())
    operations = {op["operationId"] for path in spec["paths"].values() for op in path.values()}
    methods = {"feature_context": "featureContext", "task_pack": "taskPack", "impact": "impact",
               "reuse_check": "reuseCheck", "sync": "sync", "status": "status", "register_anchors": "registerAnchors",
               "parity": "parity", "set_module_state": "setModuleState", "search": "search",
               "neighbors": "neighbors", "subgraph": "subgraph", "path": "path", "diff": "diff",
               "domain_map": "domainMap", "source": "source", "resolve": "resolve",
               "register_repos": "registerRepos", "coverage": "coverage",
               "code_map": "codeMap", "entry_points": "entryPoints",
               "drift": "drift", "cluster_members": "clusterMembers", "owners": "owners"}
    port = {n for n in vars(CodeBrain) if not n.startswith("_") and callable(getattr(CodeBrain, n))}
    assert port == set(methods)
    assert set(methods.values()) <= operations


def test_the_studio_reaches_a_code_brain_only_through_its_port():
    """A Code Brain's own code (services/codebrain, or a vendor's client) is never imported by the Studio outside
    app/codebrain, so it can be swapped or deleted without touching stages, gates or tools."""
    forbidden = ("services", "codebrain_local", "codebrain_service", "cogito")
    offenders = []
    for path in APP.rglob("*.py"):
        if "codebrain" in path.relative_to(APP).parts[:1]:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            for name in names:
                top = name.split(".")[0]
                inner = name.split(".")[1] if name.startswith("app.") and "." in name else ""
                if top in forbidden or (inner == "codebrain" and name.count(".") > 1
                                        and name.split(".")[2] not in ("models", "port")):
                    offenders.append(f"{path.relative_to(APP)}: {name}")
    assert not offenders, "Import the Code Brain through app.codebrain (get_codebrain, port, models) only:\n" + \
        "\n".join(offenders)
