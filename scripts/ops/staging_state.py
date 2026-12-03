"""Staging state runbook: one live read feeds both generate_staging_state and check_raw_health.

Writes CURRENT_STATE.yaml and its staging-state-*.json evidence into the output directory
(never the committed docs/agent/CURRENT_STATE.yaml) and raw-health.json. Read-only: pinned
Railway/Vercel/GitHub reads and one fingerprinted read-only database transaction.
"""
from __future__ import annotations

from pathlib import Path

from ops import common


def run(out_dir):
    import check_raw_health
    import generate_staging_state as state

    # Mask the database password before the generator reads it again for its snapshot.
    from ops import db as ops_db
    ops_db.resolve()[1].clear()
    evidence = state.collect_live()
    output = Path(out_dir) / "CURRENT_STATE.yaml"
    if output.resolve() == state.CANONICAL_OUTPUT.resolve():
        raise common.Refused("ops runbooks never overwrite the committed CURRENT_STATE.yaml")
    snapshot = state.write_snapshot(evidence, output)
    health = check_raw_health.decision(evidence)
    common.write_json(Path(out_dir) / "raw-health.json", health)
    return summary(snapshot, evidence, health)


def summary(snapshot, evidence, health):
    """The ops-summary: blocker ids, plus the quarantine count and age so REST readers see them."""
    quarantined = next((b for b in snapshot["blockers"] if b["id"] == "quarantined-refresh-work"), None)
    return {"verified_at": snapshot["verified_at"], "staging_head": evidence["repository"]["sha"],
            "blockers": [b["id"] for b in snapshot["blockers"]],
            "quarantined_refresh_work": quarantined and {
                "count": quarantined["count"], "oldest_blocked_since": quarantined["oldest_blocked_since"]},
            "first_collection_pending": {
                alias: ((snapshot.get("operational_health") or {}).get(alias) or {}).get("due_work", {}).get(
                    "first_collection_pending") or 0
                for alias in ("yuyu", "snkrdunk")
                if alias in (snapshot.get("operational_health") or {})
            },
            "operational_health": {k: snapshot["operational_health"][k]["status"]
                                   for k in ("yuyu", "snkrdunk") if k in snapshot["operational_health"]},
            "operational_detail": operational_detail(snapshot),
            "raw_health_actions": len(health["mission_actions"]),
            "evidence_sha256": snapshot["evidence"]["sha256"]}


# Outcomes that count as a successful check; everything else in the 24 h attempt list is a failure class.
_SUCCESS_OUTCOMES = frozenset({"captured", "no_listing"})


def operational_detail(snapshot):
    """Why each source has the status it has, next to the status (CEO 2026-11-28 10:55 MYT).

    One item in backoff turns SNKRDUNK DEGRADED, and the bare status read twice as "SNKRDUNK
    broken". This copies, per source, the snapshot's own reasons, the backoff and overdue counts,
    and the 24 h refresh attempts by failed outcome (latest attempt time with each). Reporting
    only: every value is already in CURRENT_STATE.yaml; no threshold or status rule changes. The
    failure classes are the source's failed refresh attempts in 24 h, not a per-item reason for
    the items now in backoff, which the snapshot does not carry.
    """
    health = snapshot.get("operational_health") or {}
    detail = {}
    for alias in ("yuyu", "snkrdunk"):
        section = health.get(alias)
        if not isinstance(section, dict):
            continue
        due = section.get("due_work") or {}
        outcomes = ((snapshot.get(alias) or {}).get("due_work") or {}).get("outcomes") or []
        failures = {
            row["outcome"]: {"attempts": row.get("attempts"), "latest": row.get("latest")}
            for row in outcomes
            if isinstance(row, dict) and row.get("kind") == "refresh"
            and row.get("outcome") and row["outcome"] not in _SUCCESS_OUTCOMES
        }
        source_due = (snapshot.get(alias) or {}).get("due_work") or {}
        detail[alias] = {
            "reasons": list(section.get("reasons") or []),
            "backoff": due.get("backoff", 0) or 0,
            "overdue": due.get("overdue", 0) or 0,
            "refresh_failures_24h": failures,
            # Failed refresh work by failure class (exception class or price-load status,
            # allowlisted in generate_staging_state.refresh_failure_class) and executions by
            # stopped_reason, e.g. repeated_local_error. Counts only.
            "failure_classes_24h": {
                name: (row or {}).get("items", 0)
                for name, row in (source_due.get("failure_classes_24h") or {}).items()
            },
            "execution_stops_24h": dict(source_due.get("execution_stops_24h") or {}),
        }
    return detail
