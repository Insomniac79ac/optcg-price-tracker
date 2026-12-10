#!/usr/bin/env python3
"""Run one allowlisted staging runbook (GitHub Actions ops-readonly / ops-write only).

    python scripts/ops/run.py <runbook> --out ops-out [options]
    python scripts/ops/run.py <runbook> --preflight [options]   # inputs and quiet windows only

Every runbook is in RUNBOOKS with its kind (read or write) and whether it affects collectors.
Before it starts: the quiet windows (no collector-affecting runbook 02:00-06:00 UTC, no write
runbook 19:30-20:30 UTC), and for a write runbook no staging delivery in progress. After it
finishes: no known secret value in any output file. The summary is printed as JSON, written to
summary.json and the job summary, and emitted as `ops-summary` notice annotations, which an
agent can read over the REST API (docs/agent/OPS_RUNBOOKS.md). Exit 0 ok, 1 runbook reported a
problem, 2 refused.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ops import common  # noqa: E402

REPOSITORY = "Insomniac79ac/optcg-price-tracker"
# Workflows and CI jobs that deliver to staging (docs/agent/STAGING_DELIVERY.md).
# staging-delivery.yml is workflow_call only: it runs inside its caller's run and has no runs
# endpoint of its own (404, which would refuse every write); a caller's job belongs here instead.
DELIVERY_WORKFLOWS = {"ci.yml": {"staging-credential-presence", "staging-automerge"},
                      "staging-verify.yml": None}


def _staging_state(args, out):
    from ops import staging_state
    return staging_state.run(out)


def _lossless(args, out):
    from ops import lossless
    if args.ledger_floor is None:
        raise common.Refused("verify-lossless needs --ledger-floor (exclusive ledger id, or sample)")
    if args.ledger_floor == "sample":
        # The sibling-encoding gate (scripts/ops/encoding_sample.py), read-only like the check.
        from ops import encoding_sample
        return encoding_sample.run(out)
    try:
        floor = int(args.ledger_floor)
    except ValueError:
        raise common.Refused("ledger floor must be a non-negative integer or sample") from None
    return lossless.run(out, floor)


def _storage(args, out):
    from ops import storage_rates
    names = [n for n in (args.transients or "").split(",") if n] or None
    return storage_rates.run(out, names)


def _fleet(args, out):
    from ops import fleet
    return fleet.run(out, args.receipt)


def _official(args, out):
    from ops import official_images
    return official_images.run(out)


def _diagnostic(args, out):
    from ops import diagnostic
    return diagnostic.run(out, args.diagnostic, args.print_ids if isinstance(getattr(args, "print_ids", None), str) else "")


def _official_series(args, out):
    from ops import official_series
    return official_series.run(out)


def _snkr_owner_requeue(args, out):
    from ops import snkr_owner_requeue
    if args.count is not None:
        raise common.Refused("snkr-owner-requeue takes no count: it reopens every confirmed item")
    return snkr_owner_requeue.run(out, apply=args.apply, expected_sha256=args.expected_sha256)


def _snkr_refused_photos(args, out):
    from ops import snkr_refused_photos
    return snkr_refused_photos.run(out)


def _bandai_label_evidence(args, out):
    from ops import bandai_label_evidence
    return bandai_label_evidence.run(out)


def _snkr_page_check(args, out):
    from ops import snkr_page_check
    return snkr_page_check.run(out)


def _identity_proof_check(args, out):
    from ops import identity_proof_check
    return identity_proof_check.run(out)


def _connection_check(args, out):
    from ops import connection_check
    return connection_check.run(out)


def _web_smoke(args, out):
    receipt = Path(out) / "web-smoke.json"
    status = subprocess.run([sys.executable, str(common.ROOT / "scripts/staging_web_smoke.py"), "--output", str(receipt)],
                            capture_output=True, text=True, timeout=900).returncode
    result = json.loads(receipt.read_text())
    return {"ok": result.get("ok") and status == 0, "problems": result.get("problems", [])[:20]}


def _enqueue(args, out):
    from ops import enqueue_remaining
    count = 50 if args.count is None else args.count
    return enqueue_remaining.run(out, apply=args.apply, count=count, expected_sha256=args.expected_sha256)


def _capture(args, out):
    from ops import capture_batch
    return capture_batch.run(out, apply=args.apply, count=args.count, expected_sha256=args.expected_sha256)


def _capture_preview(args, out):
    from ops import capture_batch
    return capture_batch.preview(out, count=args.count)


def _approve_f1(args, out):
    from ops import f1_approve
    return f1_approve.run(out, apply=args.apply, count=args.count, expected_sha256=args.expected_sha256)


def _approve_snkr(args, out):
    from ops import f1_approve
    return f1_approve.run(out, apply=args.apply, count=args.count, expected_sha256=args.expected_sha256,
                          source="snkrdunk")


def _refresh_backfill(args, out):
    from ops import refresh_backfill
    return refresh_backfill.run(out, apply=args.apply, count=args.count, expected_sha256=args.expected_sha256)


def _collector_redeploy(args, out):
    from ops import collector_redeploy
    if args.count is not None:
        raise common.Refused("collector-redeploy takes no count: it covers all 10 collectors")
    return collector_redeploy.run(out, apply=args.apply, expected_sha256=args.expected_sha256)


def _collector_sibling(value):
    def handler(args, out):
        from ops import collector_flag
        if args.count is not None:
            raise common.Refused("collector-sibling takes no count: it covers all 10 collectors")
        return collector_flag.run(out, value=value, apply=args.apply, expected_sha256=args.expected_sha256)
    return handler


def _apply_migration(args, out):
    from ops import apply_migration
    return apply_migration.run(out, apply=args.apply, revision=args.revision, parent=args.parent,
                               expected_sha256=args.expected_sha256)


def _yuyu_probe(args, out):
    from ops import yuyu_probe
    if args.count is not None:
        raise common.Refused("yuyu-source-probe takes no count: it plans exactly one probe")
    return yuyu_probe.run(out, apply=args.apply, expected_sha256=args.expected_sha256)


def _snkr_requeue(args, out):
    from ops import snkr_requeue
    return snkr_requeue.run(out, apply=args.apply, count=args.count, work_id=getattr(args, "work_id", None),
                            expected_sha256=args.expected_sha256)


def _proposal_refresh(args, out):
    from ops import proposal_refresh
    if args.count is not None:
        raise common.Refused("proposal-refresh takes no count: it plans every group a review now resolves")
    return proposal_refresh.run(out, apply=args.apply, expected_sha256=args.expected_sha256)


def _snkr_candidate_refresh(args, out):
    from ops import snkr_candidate_refresh
    if args.count is not None:
        raise common.Refused("snkr-candidate-refresh takes no count: it plans every listing that needs it")
    return snkr_candidate_refresh.run(out, apply=args.apply, expected_sha256=args.expected_sha256)


def _mv_freeze_legacy(args, out):
    from ops import mv_freeze_legacy
    if args.count is not None:
        raise common.Refused("market-value-freeze-legacy takes no count: it plans every unfrozen revision")
    return mv_freeze_legacy.run(out, apply=args.apply, expected_sha256=args.expected_sha256)


def _catalogue_import(args, out):
    from ops import catalogue_import
    if args.count is not None:
        raise common.Refused("catalogue-import takes no count: --scope names what it plans")
    return catalogue_import.run(out, apply=args.apply, scope=args.scope, expected_sha256=args.expected_sha256)


def _role_proof(args, out):
    from ops import role_proof
    return role_proof.run(out)


def _readonly_role(args, out):
    from ops import readonly_role
    if args.count is not None:
        raise common.Refused("readonly-role takes no count: --scope is the mode (create, disable, drop)")
    return readonly_role.run(out, mode=args.scope, apply=args.apply, expected_sha256=args.expected_sha256)


# name: (kind, collector_affecting, handler). A write runbook runs only in ops-write.
RUNBOOKS = {
    "staging-state": ("read", False, _staging_state),
    "verify-lossless": ("read", False, _lossless),
    "storage-rates": ("read", False, _storage),
    "fleet-vs-receipt": ("read", False, _fleet),
    "official-images-status": ("read", False, _official),
    "db-diagnostic": ("read", False, _diagnostic),
    "web-smoke": ("read", False, _web_smoke),
    "capture-batch-preview": ("read", False, _capture_preview),
    "official-series-index": ("read", False, _official_series),
    "snkr-page-check": ("read", False, _snkr_page_check),
    # Why each registered physical artwork review resolves or is refused (no source request).
    "identity-proof-check": ("read", False, _identity_proof_check),
    # Fresh Bandai JP/Asia-EN series titles and memberships against stored SNKRDUNK labels
    # (owner 2026-11-03): evidence for label rows; no DB write, no price-source request.
    "bandai-label-evidence": ("read", False, _bandai_label_evidence),
    # The stored photo behind each quarantined SNKRDUNK artwork refusal (owner 2026-11-04, plan B):
    # the input owner photo confirmations are bound to. Stored pages only; no source request.
    "snkr-refused-photos": ("read", False, _snkr_refused_photos),
    # Whether the staging database session is encrypted (protocol and cipher) and, separately,
    # whether the read-only fingerprint passes (owner t792u item 4). No host, user or password.
    "connection-check": ("read", False, _connection_check),
    # Proof that the SELECT-only ops role reads no user data (mode post): always the role,
    # output is test ids, booleans, counts and SQLSTATEs only.
    "role-proof": ("read", False, _role_proof),
    "enqueue-remaining-50": ("write", True, _enqueue),
    "approve-f1-batch": ("write", True, _approve_f1),
    "enqueue-capture-batch": ("write", True, _capture),
    "plan-refresh-backfill": ("write", True, _refresh_backfill),
    # Schema step: collectors read these tables, so it keeps the collector quiet windows.
    "apply-migration": ("write", True, _apply_migration),
    # Same verified image, new deployment (picks up rotated shared variables); no build.
    "collector-redeploy": ("write", True, _collector_redeploy),
    # RAW_DICTIONARY_SIBLING on every collector, applied by re-uploading its pinned commit.
    "collector-sibling-on": ("write", True, _collector_sibling("true")),
    "collector-sibling-off": ("write", True, _collector_sibling("false")),
    # New catalogue prints: collectors match listings against card_prints, so an apply keeps the
    # collector quiet windows like apply-migration. Scopes: docs/agent/CATALOGUE_IMPORT_SCOPES.json.
    "catalogue-import": ("write", True, _catalogue_import),
    # One owner-approved Yuyu-Tei probe after a source denial pause; the collectors serve it.
    "yuyu-source-probe": ("write", True, _yuyu_probe),
    # SNKRDUNK refresh work refused by the 2026-10-26 class-name parser bug, back to the queue
    # (canary with count 1, then the rest); the collectors serve it.
    "snkr-parser-requeue": ("write", True, _snkr_requeue),
    "market-value-freeze-legacy": ("write", False, _mv_freeze_legacy),
    # Stored Yuyu-Tei proposal groups a physical artwork review now resolves, refreshed through
    # discovery's own path (owner 2026-10-31). Proposals only; mappings come from approve-f1-batch.
    "proposal-refresh": ("write", False, _proposal_refresh),
    # SNKRDUNK proposals the title-kind rule resolved become mappings through the admin guard, in
    # owner-approved batches like approve-f1-batch (owner 2026-11-01). New mappings are priced.
    "approve-snkr-batch": ("write", True, _approve_snkr),
    # SNKRDUNK listings stored with no set code or no proposal (owner 2026-11-03): set codes from
    # the Bandai-proven label rows and proposals through discovery's own path. No mapping.
    "snkr-candidate-refresh": ("write", False, _snkr_candidate_refresh),
    # Reopen SNKRDUNK artwork refusals the owner confirmed by photo (owner 2026-11-04, plan B):
    # collector-affecting (the collector re-checks every reopened item).
    "snkr-owner-requeue": ("write", True, _snkr_owner_requeue),
    # The SELECT-only ops role (route B): create, disable or drop with fixed SQL, pre-flight facts
    # in the dry run, apply locked to the plan SHA-256. No collector reads roles.
    "readonly-role": ("write", False, _readonly_role),
}


def kind_of(name, apply):
    """(writes, collector_affecting) for this invocation. A write runbook's dry run writes nothing."""
    kind, collector, _ = RUNBOOKS[name]
    writes = kind == "write" and bool(apply)
    return writes, collector and writes


def gh_json(path):
    out = subprocess.run(["gh", "api", path], capture_output=True, text=True, timeout=60)
    if out.returncode:
        raise common.Refused("GitHub read failed: " + path.split("?")[0])
    return json.loads(out.stdout)


def deliveries_in_progress(read=gh_json, repo=REPOSITORY):
    """Names of staging delivery runs/jobs that are queued or running (fail closed on read errors)."""
    busy = []
    for workflow, jobs in DELIVERY_WORKFLOWS.items():
        for status in ("in_progress", "queued", "waiting"):
            runs = read(f"repos/{repo}/actions/workflows/{workflow}/runs?status={status}&per_page=20")["workflow_runs"]
            for run in runs:
                if jobs is None:
                    busy.append(f"{workflow} run {run['id']}")
                    continue
                for job in read(f"repos/{repo}/actions/runs/{run['id']}/jobs?per_page=100")["jobs"]:
                    if job["name"] in jobs and job["status"] in ("in_progress", "queued", "waiting", "pending"):
                        busy.append(f"{workflow} {job['name']} run {run['id']}")
    return sorted(set(busy))


def preflight(args, now=None, read=gh_json):
    if args.runbook not in RUNBOOKS:
        raise common.Refused(f"unknown runbook {args.runbook!r}; allowed: {', '.join(RUNBOOKS)}")
    kind = RUNBOOKS[args.runbook][0]
    if kind == "write" and args.workflow != "ops-write":
        raise common.Refused("write runbooks run only in the owner-gated ops-write workflow")
    if kind == "read" and args.apply:
        raise common.Refused("--apply is only for write runbooks")
    if args.runbook == "apply-migration":
        from ops import apply_migration
        apply_migration.check_pair(args.revision, args.parent)
    if isinstance(getattr(args, "work_id", None), int) and args.runbook != "snkr-parser-requeue":
        raise common.Refused("--work-id is only for snkr-parser-requeue")
    print_ids = getattr(args, "print_ids", "")
    if isinstance(print_ids, str) and print_ids:
        if args.runbook != "db-diagnostic":
            raise common.Refused("--print-ids is only for db-diagnostic")
        from ops import diagnostic
        diagnostic.parse_print_ids(print_ids)
    if args.runbook == "readonly-role":
        from ops import readonly_role
        readonly_role.plan_text(args.scope)
    if args.runbook == "catalogue-import":
        from ops import catalogue_import
        catalogue_import.resolve_scope(args.scope, catalogue_import.load_scopes())
    writes, collector = kind_of(args.runbook, args.apply)
    reason = common.quiet_window_refusal(now or common.now_utc(), collector_affecting=collector, write=writes)
    if reason:
        raise common.Refused(reason)
    if kind == "write":
        busy = deliveries_in_progress(read)
        if busy:
            raise common.Refused("a staging delivery is in progress: " + "; ".join(busy))


def _escape(text):
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def annotations(summary, title="ops-summary", chunk=4000, limit=9):
    """Workflow-command lines carrying the compact JSON summary (readable over REST).

    GitHub keeps at most 4096 UTF-8 bytes of an annotation message and drops the rest silently
    (2026-10-25: Japanese product names, 3 bytes each, lost about 500 characters per chunk). So
    chunks are measured in bytes after escaping, and an escape (%25) or a character is never split.
    ensure_ascii=False: a Japanese character costs 3 bytes instead of 6 as \\uXXXX."""
    text = json.dumps(summary, separators=(",", ":"), default=common.json_default, ensure_ascii=False)
    parts, current, size = [], [], 0
    for char in text:
        piece = _escape(char)
        cost = len(piece.encode("utf-8"))
        if current and size + cost > chunk:
            parts.append("".join(current))
            current, size = [], 0
        current.append(piece)
        size += cost
    parts.append("".join(current))
    if len(parts) > limit:
        parts = parts[:limit - 1] + ["(truncated; see summary.json in the artifact)"]
    return [f"::notice title={title} {i + 1}/{len(parts)}::{p}" for i, p in enumerate(parts)]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("runbook")
    parser.add_argument("--out", type=Path, default=Path("ops-out"))
    parser.add_argument("--preflight", action="store_true", help="validate inputs and windows only")
    parser.add_argument("--workflow", choices=["ops-readonly", "ops-write"], default="ops-readonly")
    parser.add_argument("--ledger-floor", help="verify-lossless: exclusive ledger id, or sample")
    parser.add_argument("--diagnostic")
    parser.add_argument("--print-ids", default="", help="db-diagnostic: up to 50 comma-separated print ids")
    parser.add_argument("--transients")
    parser.add_argument("--receipt")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--count", type=int, help="batch size (runbook default when omitted)")
    parser.add_argument("--expected-sha256", default="")
    parser.add_argument("--revision", default="", help="apply-migration: Alembic revision to apply")
    parser.add_argument("--parent", default="", help="apply-migration: live revision it must apply on")
    parser.add_argument("--scope", default="", help="catalogue-import: scope name in docs/agent/CATALOGUE_IMPORT_SCOPES.json")
    parser.add_argument("--work-id", type=int, help="snkr-parser-requeue canary: the one refused item to reopen")
    args = parser.parse_args(argv)
    summary = {"runbook": args.runbook, "workflow": args.workflow, "apply": args.apply,
               "started_at": common.now_utc().isoformat()}
    if args.scope:
        summary["scope"] = args.scope
    code = 0
    try:
        preflight(args)
        if args.preflight:
            summary["status"] = "preflight-ok"
        else:
            args.out.mkdir(parents=True, exist_ok=True)
            from ops import db as ops_db
            ops_db.set_runbook(args.runbook if args.workflow == "ops-readonly" else None)
            result = RUNBOOKS[args.runbook][2](args, args.out)
            summary.update(status="ok", result=result)
            if isinstance(result, dict) and (result.get("ok") is False or result.get("all_match") is False
                                             or result.get("all_lossless") is False or result.get("healthy") is False
                                             or result.get("status") == "REFUSED"):
                summary["status"] = "problem"
                code = 1
    except common.Refused as error:
        summary.update(status="refused", reason=str(error))
        code = 2
    except Exception as error:  # noqa: BLE001 - provider/driver text may carry hosts or users
        # Where it failed (file:line), never the message: driver text can carry hosts and users.
        frames = [f"{Path(f.filename).name}:{f.lineno}" for f in traceback.extract_tb(error.__traceback__)][-6:]
        # VerificationError text is written to be safe (generate_staging_state); nothing else is.
        detail = f": {error}" if type(error).__name__ == "VerificationError" else ""
        summary.update(status="error", reason=f"{type(error).__name__}{detail} at {' < '.join(reversed(frames))}")
        code = 1
    try:
        from ops import db as ops_db
        if ops_db.credential_used():
            # From the identity check that passed on the connection, never from configuration.
            summary["credential"] = ops_db.credential_used()
    except Exception:  # noqa: BLE001 - the summary must still be written
        pass
    summary["finished_at"] = common.now_utc().isoformat()
    if not args.preflight:
        common.write_json(args.out / "summary.json", summary)
        try:
            common.assert_clean(args.out)
        except common.Refused as error:
            summary = {"runbook": args.runbook, "status": "refused", "reason": str(error)}
            code = 2
    print(json.dumps(summary, indent=1, default=common.json_default))
    for line in annotations(summary):
        print(line)
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as fh:
            fh.write(f"### {args.runbook}: {summary['status']}\n\n```json\n"
                     + json.dumps(summary, indent=1, default=common.json_default) + "\n```\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
