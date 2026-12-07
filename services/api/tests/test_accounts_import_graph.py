"""Collector v1 S3 must not be a collector release (PLAN section A).

Uses the same import-graph tool the staging delivery continuity check uses
(scripts/collector_runtime_inputs.py), at the committed HEAD tree. It proves:

* no collector can reach any module of ``app/accounts/`` or any other file this
  session adds or edits, so ``counts()`` is false for each of them;
* files whose change is always a collector input (``app/models/**``,
  ``app/settings.py``, ``app/db.py``, API packaging and requirements) are
  unchanged relative to the merge base with ``origin/staging`` when that ref is
  available, except the listed shared API files named in this module, and only
  when the added mission names the affected collectors.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
API = REPO / "services" / "api"

# Every path this session adds or edits under services/api (besides tests).
SESSION_PATHS = [
    "services/api/app/main.py",
    "services/api/alembic/env.py",
    "services/api/alembic/versions/3b7d9c1a5e20_add_collector_account_tables.py",
    *sorted(
        str(path.relative_to(REPO))
        for path in (API / "app" / "accounts").glob("*.py")
    ),
]
FORBIDDEN_PREFIXES = ("services/api/app/models/",)
FORBIDDEN_FILES = {
    "services/api/app/settings.py",
    "services/api/app/db.py",
    "services/api/app/env.py",
    "services/api/requirements.txt",
    "services/api/pyproject.toml",
    "services/api/setup.py",
    "services/api/setup.cfg",
    "services/api/MANIFEST.in",
}
# listed shared API files that this check may accept, only with the mission below
DECLARED_ALWAYS_INPUTS = frozenset({"services/api/app/db.py"})
DECLARED_MESSAGE = (
    "listed shared API files may change only when the added mission names the affected collectors"
)


def _git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=REPO, text=True).strip()


def collector_service_names() -> frozenset[str]:
    scripts = str(REPO / "scripts")
    added = scripts not in sys.path
    if added:
        sys.path.insert(0, scripts)
    try:
        import deploy_staging_collectors as rollout

        return frozenset(rollout.NAMES)
    finally:
        if added:
            sys.path.remove(scripts)


def assert_always_input_changes_are_declared(offenders, added_mission_paths, load_mission):
    """listed shared API files may change only when the added mission names the affected collectors"""
    if not offenders:
        return
    assert len(list(added_mission_paths)) == 1, DECLARED_MESSAGE
    path = list(added_mission_paths)[0]
    try:
        manifest = load_mission(path)
    except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise AssertionError("added mission file is not readable JSON") from exc
    assert isinstance(manifest, dict), "added mission file is not readable JSON"
    assert manifest.get("target") == "staging", DECLARED_MESSAGE
    assert manifest.get("classification") == "AMBER", DECLARED_MESSAGE
    services = (manifest.get("deployment_verification") or {}).get("collector_services")
    assert isinstance(services, list), DECLARED_MESSAGE
    names = []
    for row in services:
        assert isinstance(row, dict) and isinstance(row.get("name"), str), DECLARED_MESSAGE
        names.append(row["name"])
    required = collector_service_names()
    assert len(names) == len(set(names)) and set(names) == required, DECLARED_MESSAGE
    assert set(offenders) <= DECLARED_ALWAYS_INPUTS, DECLARED_MESSAGE


@pytest.fixture(scope="module")
def graph():
    try:
        head = _git("rev-parse", "HEAD")
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("git checkout unavailable")
    sys.path.insert(0, str(REPO / "scripts"))
    try:
        import collector_runtime_inputs as tool
    finally:
        sys.path.remove(str(REPO / "scripts"))
    return tool, {name: tool.runtime_inputs(head, name) for name in tool.COLLECTORS}


def test_session_files_are_known():
    assert len(SESSION_PATHS) >= 9, SESSION_PATHS
    for path in SESSION_PATHS:
        assert (REPO / path).is_file(), path


@pytest.mark.parametrize("collector", ["snkrdunk", "yuyutei"])
def test_no_collector_reaches_any_session_file(graph, collector):
    tool, inputs = graph
    reached = inputs[collector]
    # The tool really sees the collector graph (models and settings included).
    assert "services/api/app/models/__init__.py" in reached
    assert "services/api/app/settings.py" in reached
    assert not [p for p in reached if p.startswith("services/api/app/accounts/")]
    for path in SESSION_PATHS:
        assert not tool.counts(path, reached), f"{path} would be a {collector} release"


def _load_mission(path: str):
    return json.loads((REPO / path).read_text())


def test_no_always_collector_input_changed_against_staging():
    try:
        base = _git("merge-base", "HEAD", "origin/staging")
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("origin/staging not available in this checkout")
    changed = set(_git("diff", "--name-only", base, "--", "services/api").split())
    changed |= set(_git("diff", "--name-only", "--", "services/api").split())
    offenders = sorted(
        path
        for path in changed
        if path in FORBIDDEN_FILES or path.startswith(FORBIDDEN_PREFIXES)
        or (path.startswith("services/api/app/") and not path.endswith(".py"))
    )
    added = [
        path
        for path in _git("diff", "--name-only", "--diff-filter=A", base, "--", "docs/agent/missions").split()
        if path
    ]
    assert_always_input_changes_are_declared(offenders, added, _load_mission)


def test_accounts_package_is_not_imported_by_shared_modules():
    """Nothing in app.models, app.settings or app.services imports the package."""
    for folder in ("models", "services"):
        for path in (API / "app" / folder).rglob("*.py"):
            assert "app.accounts" not in path.read_text(), path
    assert "app.accounts" not in (API / "app" / "settings.py").read_text()


def _ten_services():
    return [{"name": name} for name in sorted(collector_service_names())]


def _amber_mission(**overrides):
    manifest = {
        "target": "staging",
        "classification": "AMBER",
        "deployment_verification": {"collector_services": _ten_services()},
    }
    manifest.update(overrides)
    return manifest


def _load(manifest):
    return lambda path: manifest


def test_declared_changes_pass_when_no_listed_files_changed():
    assert_always_input_changes_are_declared([], [], lambda path: None)


def test_declared_changes_fail_when_db_changed_and_no_mission_is_added():
    with pytest.raises(AssertionError):
        assert_always_input_changes_are_declared(
            ["services/api/app/db.py"], [], lambda path: None
        )


def test_declared_changes_fail_when_mission_is_not_amber():
    with pytest.raises(AssertionError):
        assert_always_input_changes_are_declared(
            ["services/api/app/db.py"],
            ["docs/agent/missions/example.json"],
            _load(_amber_mission(classification="RED")),
        )


def test_declared_changes_fail_when_collector_services_are_missing():
    with pytest.raises(AssertionError):
        assert_always_input_changes_are_declared(
            ["services/api/app/db.py"],
            ["docs/agent/missions/example.json"],
            _load(_amber_mission(deployment_verification={})),
        )


def test_declared_changes_fail_when_a_collector_is_missing():
    with pytest.raises(AssertionError):
        assert_always_input_changes_are_declared(
            ["services/api/app/db.py"],
            ["docs/agent/missions/example.json"],
            _load(_amber_mission(deployment_verification={
                "collector_services": [{"name": "snkrdunk-collector"}]
            })),
        )


def test_declared_changes_fail_when_a_second_listed_file_also_changed():
    with pytest.raises(AssertionError):
        assert_always_input_changes_are_declared(
            ["services/api/app/db.py", "services/api/app/settings.py"],
            ["docs/agent/missions/example.json"],
            _load(_amber_mission()),
        )


def test_declared_changes_pass_when_only_db_changed_and_mission_names_all_collectors():
    assert_always_input_changes_are_declared(
        ["services/api/app/db.py"],
        ["docs/agent/missions/example.json"],
        _load(_amber_mission()),
    )
