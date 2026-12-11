"""Offline regression coverage for fail-closed state collection and publication."""

import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
import unittest.mock
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import generate_staging_state as generator
import yaml


def fixture():
    recorded = json.loads(
        (ROOT / "docs/agent/evidence/2026-10-04-staging.json").read_text()
    )
    return {
        "environment": "staging",
        "mode": "fixture",
        "collected_at": "2026-10-04T08:42:38+00:00",
        "database": recorded["database"],
        "repository": {
            "name": generator.REPOSITORY,
            "branch": "staging",
            "sha": "a" * 40,
        },
        "railway": {
            "project_id": generator.PROJECT,
            "environment_id": generator.ENVIRONMENT,
            "services": [
                {
                    "name": "snkrdunk-collector",
                    "service_id": "test-id",
                    "due_work_configured": True,
                    "schedule_utc": "27,57 * * * *",
                    "deployment_id": "test-deployment",
                    "status": "SUCCESS",
                    "git_sha": "a" * 40,
                    "reported_sha": "unknown",
                }
            ],
        },
        "frontend": {
            "project_id": generator.VERCEL,
            "deployment_id": "dpl_test",
            "status": "READY",
            "sha": "b" * 40,
        },
        "errors": [],
    }


class StateTests(unittest.TestCase):
    def test_snapshot_keeps_eligibility_distinct_from_health(self):
        state = generator.build_state(generator.sanitize(fixture()))
        self.assertEqual(state["coverage"]["canonical_variants"], 4316)
        self.assertEqual(state["coverage"]["one_or_more_sources_pct"], 52.2243)
        self.assertEqual(state["snkrdunk"]["quarantined_identity"], 22)
        self.assertEqual(state["freshness"]["deadline_compliance_status"], "not_met")
        self.assertEqual(
            state["freshness"]["by_source"]["snkrdunk"]["price_older_than_24h"], 1
        )
        self.assertEqual(
            state["coverage"]["duplicate_active_exact_print_source_groups"], 0
        )
        self.assertEqual(state["features"]["psa10"]["live_activation"], "unknown")
        self.assertFalse(any(state["hard_invariants"].values()))

    def test_clean_instant_does_not_claim_sustained_compliance(self):
        evidence = fixture()
        for row in evidence["database"]["freshness"]:
            row["never_successfully_checked"] = row["check_older_than_24h"] = 0
        state = generator.build_state(generator.sanitize(evidence))
        self.assertEqual(state["freshness"]["deadline_compliance_status"], "unknown")

    def test_discovery_and_validation_are_not_confused(self):
        state = generator.build_state(generator.sanitize(fixture()))
        self.assertEqual(state["yuyu"]["discovery"]["attempts_24h"], 66)
        self.assertEqual(state["features"]["discovery"]["snkrdunk"], "unknown")

    def test_changed_counts_are_derived_not_copied_from_baseline(self):
        evidence = fixture()
        counts = evidence["database"]["coverage"][0]
        counts.update(canonical_variants=4320, zero_sources=2066)
        state = generator.build_state(generator.sanitize(evidence))
        self.assertEqual(
            state["coverage"]["one_or_more_sources_pct"], round(2254 / 4320 * 100, 4)
        )

    def test_failure_classes_are_allowlisted_counts_without_message_text(self):
        evidence = fixture()
        evidence["database"]["failure_classes_24h"] = [
            {"name": "snkrdunk", "failure_class": "homepage_error:UnicodeEncodeError", "items": 3,
             "latest": "2026-12-01T00:30:00+00:00", "last_failure": "secret message text"},
            {"name": "snkrdunk", "failure_class": "classification=navigation_error", "items": 2,
             "latest": "2026-12-01T00:20:00+00:00"},
            {"name": "snkrdunk", "failure_class": "homepage_error:Bad Name: leaked text", "items": 1,
             "latest": None},
            {"name": "snkrdunk", "failure_class": "other", "items": 4, "latest": None},
            {"name": "yuyutei", "failure_class": "watchdog_triggered", "items": 5, "latest": None},
        ]
        evidence["database"]["execution_stops_24h"] = [
            {"service": "snkrdunk-collector", "stopped_reason": "repeated_local_error", "executions": 1},
            {"service": "snkrdunk-collector", "stopped_reason": "Some Text: x", "executions": 2},
            {"service": "snkrdunk-collector", "stopped_reason": None, "executions": 1},
            {"service": "yuyutei-collector-1", "stopped_reason": "work_bound", "executions": 6},
        ]
        state = generator.build_state(generator.sanitize(evidence))
        snkr = state["snkrdunk"]["due_work"]
        self.assertEqual(snkr["failure_classes_24h"], {
            "homepage_error:UnicodeEncodeError": {"items": 3, "latest": "2026-12-01T00:30:00+00:00"},
            "navigation_error": {"items": 2, "latest": "2026-12-01T00:20:00+00:00"},
            "other": {"items": 5, "latest": None}})
        self.assertEqual(snkr["execution_stops_24h"], {"repeated_local_error": 1, "other": 2, "none": 1})
        self.assertEqual(state["yuyu"]["due_work"]["failure_classes_24h"],
                         {"watchdog_triggered": {"items": 5, "latest": None}})
        self.assertEqual(state["yuyu"]["due_work"]["execution_stops_24h"], {"work_bound": 6})
        self.assertNotIn("secret message text", json.dumps(state, default=str))
        self.assertNotIn("leaked text", json.dumps(state, default=str))

    def test_evidence_without_failure_classes_still_builds(self):
        state = generator.build_state(generator.sanitize(fixture()))
        self.assertEqual(state["snkrdunk"]["due_work"]["failure_classes_24h"], {})
        self.assertEqual(state["snkrdunk"]["due_work"]["execution_stops_24h"], {})

    def test_the_failure_class_queries_are_reviewed_selects(self):
        queries = generator.load_queries()
        for name in ("failure_classes_24h", "execution_stops_24h"):
            self.assertTrue(queries[name].lstrip().lower().startswith("select "))
        self.assertNotIn("last_failure,", queries["failure_classes_24h"].split("from")[0])

    def test_work_counts_sum_across_policy_versions(self):
        evidence = fixture()
        evidence["database"]["work"] = [
            {
                "name": "yuyutei",
                "kind": "refresh",
                "state": "pending",
                "policy_version": version,
                "count": count,
            }
            for version, count in [("v1", 5), ("v2", 8)]
        ]
        state = generator.build_state(generator.sanitize(evidence))
        self.assertEqual(state["yuyu"]["due_work"]["pending"], 13)

    def test_wrong_live_environment_refused_before_credentials(self):
        response = {
            "id": generator.PROJECT,
            "environments": {
                "edges": [
                    {
                        "node": {
                            "id": generator.ENVIRONMENT,
                            "name": "production",
                            "projectId": generator.PROJECT,
                        }
                    }
                ]
            },
        }
        with patch.object(
            generator, "command_json", return_value=response
        ) as command, patch.object(generator, "database_snapshot") as database:
            with self.assertRaises(generator.VerificationError):
                generator.collect_live()
            database.assert_not_called()
            command.assert_called_once()

    def test_atomic_publication_failure_preserves_previous_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "snapshot.yaml"
            output.write_text("old snapshot")
            real_replace = generator.os.replace

            def fail_snapshot(source, destination):
                if destination == output:
                    raise OSError("disk failure")
                return real_replace(source, destination)

            with patch.object(generator.os, "replace", side_effect=fail_snapshot):
                with self.assertRaises(OSError):
                    generator.write_snapshot(fixture(), output)
            self.assertEqual(output.read_text(), "old snapshot")
            self.assertEqual(list(output.parent.glob(".agent-state-*")), [])

    def test_bad_arithmetic_refuses_publication(self):
        evidence = fixture()
        evidence["database"]["coverage"][0]["zero_sources"] += 1
        with self.assertRaises(generator.VerificationError):
            generator.build_state(generator.sanitize(evidence))

    def test_production_and_unverified_database_refused(self):
        for mutate in [
            lambda e: e.update(environment="production"),
            lambda e: e["database"]["fingerprint"][0].update(ok=False),
            lambda e: e["database"]["as_of"][0].update(read_only="off"),
        ]:
            evidence = fixture()
            mutate(evidence)
            with self.assertRaises(generator.VerificationError):
                generator.sanitize(evidence)

    def test_cli_production_refused_before_any_io(self):
        with patch.object(
            generator, "collect_live"
        ) as collect, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                generator.main(["--live", "--environment", "production"])
            collect.assert_not_called()

    def test_failed_verification_preserves_last_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "state.yaml"
            output.write_text("old snapshot")
            with patch.object(
                generator,
                "collect_live",
                side_effect=generator.VerificationError("bad fingerprint"),
            ), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(generator.main(["--live", "--output", str(output)]), 1)
            self.assertEqual(output.read_text(), "old snapshot")
            self.assertFalse((output.parent / "evidence").exists())

    def test_fixture_cannot_replace_canonical_state(self):
        with self.assertRaisesRegex(generator.VerificationError, "Fixture replay"):
            generator.write_snapshot(fixture(), generator.CANONICAL_OUTPUT)

    def test_secret_fields_are_never_persisted(self):
        evidence = fixture()
        evidence["token"] = "SECRET-MARKER"
        evidence["database"]["budgets"][0]["pause_reason"] = "SECRET-MARKER"
        evidence["railway"]["services"][0]["command"] = "SECRET-MARKER"
        evidence["frontend"]["env"] = {"password": "SECRET-MARKER"}
        self.assertNotIn("SECRET-MARKER", json.dumps(generator.sanitize(evidence)))

    def test_replay_retains_identity_quarantine_and_evidence_digest(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "snapshot.yaml"
            state = generator.write_snapshot(fixture(), output)
            artifact = output.parent / state["evidence"]["artifact"]
            clean = json.loads(artifact.read_text())
            self.assertEqual(generator.sanitize(clean), clean)
            replay = generator.write_snapshot(clean, output)
            self.assertEqual(replay, state)
            self.assertEqual(yaml.safe_load(output.read_text()), state)
            self.assertEqual(state["snkrdunk"]["quarantined_identity"], 22)

    def test_unavailable_frontend_is_unknown_and_reported(self):
        evidence = fixture()
        evidence["frontend"] = "unknown"
        evidence["errors"] = ["frontend_metadata_unavailable"]
        state = generator.build_state(generator.sanitize(evidence))
        self.assertEqual(state["staging"]["frontend"], "unknown")
        self.assertIn(
            "frontend_metadata_unavailable", [b["id"] for b in state["blockers"]]
        )

    def test_integrity_conflicts_are_visible_not_repaired(self):
        evidence = fixture()
        evidence["database"]["market_value"][0]["intentional_gap_rows"] = 1
        evidence["database"]["duplicate_detail"].append({"card_print_id": 42})
        state = generator.build_state(generator.sanitize(evidence))
        blockers = [b["id"] for b in state["blockers"]]
        self.assertIn("intentional-history-gap-populated", blockers)
        self.assertIn("duplicate-active-exact-mapping", blockers)
        self.assertIn("deployment-provenance-divergence", blockers)

    def _official_images(self, status):
        evidence = fixture()
        evidence["railway"]["services"].append(
            {
                "name": "official-images-mirror",
                "service_id": "test-official",
                "due_work_configured": False,
                "schedule_utc": "15 7 * * *",
                "deployment_id": "test-official-deployment",
                "status": status,
                "git_sha": "a" * 40,
                "reported_sha": "unknown",
            }
        )
        state = generator.build_state(generator.sanitize(evidence))
        return [b for b in state["blockers"] if b["id"] == "official-images-check-failed"]

    def test_failed_official_images_run_is_a_blocker(self):
        for status in ("CRASHED", "FAILED"):
            self.assertEqual(
                self._official_images(status),
                [
                    {
                        "id": "official-images-check-failed",
                        "scope": "self-hosted official card images",
                        "deployment_id": "test-official-deployment",
                    }
                ],
            )

    def test_healthy_or_absent_official_images_run_is_silent(self):
        self.assertEqual(self._official_images("SUCCESS"), [])
        state = generator.build_state(generator.sanitize(fixture()))
        self.assertNotIn(
            "official-images-check-failed", [b["id"] for b in state["blockers"]]
        )

    def test_query_file_contains_only_expected_reads(self):
        queries = generator.load_queries()
        self.assertEqual(len(queries), 18)  # 16 plus failure_classes_24h and execution_stops_24h
        self.assertIn("coverage", queries)
        for query in queries.values():
            self.assertTrue(query.strip().lower().startswith(("select ", "with ")))
            self.assertNotIn(";", query)


class ProvenanceTests(unittest.TestCase):
    """deployment-provenance-divergence follows what each service runs, not the head."""

    HEAD, RELEASE, OLDER = "c" * 40, "a" * 40, "d" * 40

    @staticmethod
    def git(ancestors):
        def run(*args):
            result = unittest.mock.Mock(stdout="", returncode=0)
            if args[:2] == ("merge-base", "--is-ancestor"):
                result.returncode = 0 if args[2] in ancestors else 1
            elif args[0] == "diff":
                result.stdout = ancestors[args[3]]
            return result
        return run

    def provenance(self, name, deployed, *, changed=(), diff="", patterns=None, ancestor=True):
        git = self.git({deployed: diff} if ancestor else {})
        return generator.commit_provenance(
            name, deployed, self.HEAD, git=git,
            runtime_changes=lambda component, head, key: (list(changed), "import-graph"),
            watch_patterns=patterns,
        )

    def test_collector_on_release_commit_after_docs_and_web_merges_is_current(self):
        result = self.provenance("yuyutei-collector-shard-3", self.RELEASE, changed=[])
        self.assertTrue(result["current"])
        self.assertIn("collector runtime inputs", result["basis"])

    def test_collector_behind_a_runtime_input_change_diverges(self):
        result = self.provenance(
            "snkrdunk-collector", self.RELEASE,
            changed=["services/snkrdunk_collector/snkrdunk_collector/due.py"],
        )
        self.assertFalse(result["current"])
        self.assertEqual(result["changed"], ["services/snkrdunk_collector/snkrdunk_collector/due.py"])

    def test_commit_outside_staging_history_diverges_even_with_identical_inputs(self):
        result = self.provenance("yuyutei-collector-shard-0", self.OLDER, changed=[], ancestor=False)
        self.assertFalse(result["current"])
        self.assertEqual(result["basis"], "not on the staging history")

    def test_undeterminable_collector_inputs_fail_closed(self):
        def boom(*_):
            raise RuntimeError("git cat-file failed")
        git = self.git({self.RELEASE: ""})
        with patch.dict(sys.modules, {"collector_runtime_inputs": unittest.mock.Mock(changed_runtime_inputs=boom)}):
            result = generator.commit_provenance("snkrdunk-collector", self.RELEASE, self.HEAD, git=git)
        self.assertFalse(result["current"])

    def test_api_skipped_for_docs_only_merge_is_current(self):
        result = self.provenance(
            "optcg-price-tracker", self.RELEASE,
            diff="docs/agent/handoff/x/HANDOFF.md\napps/web/src/app/page.tsx\n",
            patterns=["services/api/**", "deploy/railway/api.Dockerfile"],
        )
        self.assertTrue(result["current"])

    def test_api_behind_a_watched_change_diverges(self):
        result = self.provenance(
            "market-index-snapshot", self.RELEASE,
            diff="docs/x.md\nservices/api/app/main.py\n",
            patterns=["services/api/**", "deploy/railway/api.Dockerfile"],
        )
        self.assertFalse(result["current"])
        self.assertEqual(result["changed"], ["services/api/app/main.py"])

    def test_api_without_watch_patterns_fails_closed(self):
        for patterns in ([], ["services/api/**", "!docs/**"]):
            self.assertFalse(self.provenance("optcg-price-tracker", self.RELEASE, patterns=patterns)["current"])

    def test_platform_sha_and_exact_commit_marker_must_agree(self):
        service = {"name": "snkrdunk-collector", "git_sha": self.RELEASE, "reported_sha": self.OLDER}
        self.assertFalse(generator.service_provenance(service, self.HEAD)["current"])
        self.assertEqual(generator.service_provenance({"name": "x", "git_sha": "unknown", "reported_sha": "unknown"}, self.HEAD), "unknown")

    def _state(self, provenance, frontend_sha=None):
        evidence = fixture()
        evidence["frontend"]["sha"] = frontend_sha or evidence["repository"]["sha"]
        evidence["railway"]["services"][0]["git_sha"] = self.RELEASE
        evidence["railway"]["services"][0]["provenance"] = provenance
        return generator.build_state(generator.sanitize(evidence))

    def test_no_blocker_when_every_service_is_current_although_head_moved(self):
        state = self._state({"current": True, "basis": "collector runtime inputs (import-graph)", "changed": []})
        self.assertNotIn("deployment-provenance-divergence", [b["id"] for b in state["blockers"]])

    def test_real_collector_divergence_still_blocks_and_names_the_service(self):
        state = self._state({"current": False, "basis": "collector runtime inputs (import-graph)",
                             "changed": ["services/api/app/settings.py"]})
        blocker = next(b for b in state["blockers"] if b["id"] == "deployment-provenance-divergence")
        self.assertEqual(blocker["services"], ["snkrdunk-collector"])

    def test_frontend_must_still_equal_the_head(self):
        state = self._state({"current": True, "basis": "head", "changed": []}, frontend_sha="b" * 40)
        blocker = next(b for b in state["blockers"] if b["id"] == "deployment-provenance-divergence")
        self.assertEqual(blocker["services"], ["frontend"])

    def test_sanitize_keeps_only_decision_basis_and_paths(self):
        evidence = fixture()
        evidence["railway"]["services"][0]["provenance"] = {
            "current": True, "basis": "watch patterns", "changed": ["services/api/x.py", "bad path; rm -rf"],
            "secret": "value",
        }
        clean = generator.sanitize(evidence)["railway"]["services"][0]["provenance"]
        self.assertEqual(clean, {"current": True, "basis": "watch patterns", "changed": ["services/api/x.py"]})
        evidence["railway"]["services"][0]["provenance"] = {"current": "yes"}
        self.assertEqual(generator.sanitize(evidence)["railway"]["services"][0]["provenance"], "unknown")


class VariableReadTests(unittest.TestCase):
    """2026-10-21: `railway variable list` on Postgres failed while `railway api` worked."""

    SECRET = "pg-secret-value"

    def completed(self, code, stdout="", stderr=""):
        return unittest.mock.Mock(returncode=code, stdout=stdout, stderr=stderr)

    def test_cli_failure_reports_exit_and_class_never_output(self):
        failed = self.completed(1, stderr=f"Unauthorized. password={self.SECRET}")
        with patch.object(generator.subprocess, "run", return_value=failed):
            with self.assertRaises(generator.VerificationError) as caught:
                generator.command_json(["railway", "variable", "list", "--json"])
        message = str(caught.exception)
        self.assertIn("exit 1, unauthorized", message)
        self.assertIn("railway variable read failed", message)
        self.assertNotIn(self.SECRET, message)

    def test_failure_classes(self):
        self.assertEqual(generator.failure_class("Too Many Requests"), "rate_limited")
        self.assertEqual(generator.failure_class("Service not found"), "not_found")
        self.assertEqual(generator.failure_class("error: unexpected argument '-s'"), "usage")
        self.assertEqual(generator.failure_class("502 Bad Gateway"), "server")
        self.assertEqual(generator.failure_class("something else"), "unclassified")
        self.assertEqual(generator.failure_class(""), "silent")

    def test_db_failure_class_never_echoes_the_message(self):
        class OperationalError(Exception):
            sqlstate = None

        class AuthError(OperationalError):
            sqlstate = "28P01"

        host = "secret-host.proxy.example:12345"
        cases = [
            (AuthError(f'connection to server at "{host}" failed: FATAL:  password authentication failed for user "u"'),
             "auth, AuthError, sqlstate 28P01"),
            (OperationalError(f'connection to server at "{host}" failed: timeout expired'), "timeout, OperationalError"),
            (OperationalError(f'connection to server at "{host}" failed: Connection refused'), "refused, OperationalError"),
            (OperationalError(f'could not translate host name "{host}"'), "dns, OperationalError"),
            (OperationalError("SSL SYSCALL error: EOF detected"), "tls, OperationalError"),
            (OperationalError("server closed the connection unexpectedly"), "closed, OperationalError"),
            (OperationalError("odd"), "unclassified, OperationalError"),
        ]
        for error, expected in cases:
            label = generator.db_failure_class(error)
            self.assertEqual(label, expected)
            self.assertNotIn("secret-host", label)
        bad = OperationalError("x")
        bad.sqlstate = "not a code"
        self.assertEqual(generator.db_failure_class(bad), "unclassified, OperationalError")

    def test_cli_success_is_used_directly(self):
        ok = self.completed(0, stdout=json.dumps({"PGUSER": "u"}))
        with patch.object(generator.subprocess, "run", return_value=ok) as run:
            self.assertEqual(generator.service_variables("svc"), {"PGUSER": "u"})
        self.assertEqual(run.call_args[0][0][:3], ["railway", "variable", "list"])

    def test_cli_failure_falls_back_to_api_query(self):
        api = {"data": {"variables": {"PGUSER": "u", "PGPASSWORD": self.SECRET}}}
        calls = []

        def run(args, **kwargs):
            calls.append(args)
            if args[1] == "variable":
                return self.completed(1, stderr="boom")
            return self.completed(0, stdout=json.dumps(api))

        stderr = io.StringIO()
        with patch.object(generator.subprocess, "run", side_effect=run), contextlib.redirect_stderr(stderr):
            values = generator.service_variables("svc")
        self.assertEqual(values["PGUSER"], "u")
        self.assertEqual(calls[1][:2], ["railway", "api"])
        self.assertIn('serviceId:"svc"', calls[1][2])
        self.assertIn(f'projectId:"{generator.PROJECT}"', calls[1][2])
        self.assertIn("exit 1, unclassified", stderr.getvalue())
        self.assertNotIn(self.SECRET, stderr.getvalue())

    def test_both_paths_failing_raises_classified(self):
        def run(args, **kwargs):
            if args[1] == "variable":
                return self.completed(1, stderr="Unauthorized")
            return self.completed(0, stdout=json.dumps({"errors": [{"message": "Not Authorized"}]}))

        with patch.object(generator.subprocess, "run", side_effect=run), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(generator.VerificationError) as caught:
                generator.service_variables("svc")
        self.assertEqual(str(caught.exception), "Railway query failed (unauthorized)")


class PageShapeReasonTests(unittest.TestCase):
    """page_shape_suspected: a report-only SNKRDUNK reason; status and action never change."""

    NOT_SEEN = "condition_prices:not_seen"

    def _evidence(self, *, as_of, not_seen_items, not_seen_latest, captured_latest, source="snkrdunk"):
        evidence = fixture()
        db = evidence["database"]
        db["as_of"][0]["at"] = as_of
        db["failure_classes_24h"] = [] if not_seen_items is None else [
            {"name": source, "failure_class": self.NOT_SEEN, "items": not_seen_items,
             "latest": not_seen_latest}]
        rows = [{"name": source, "kind": "refresh", "outcome": "transient_failure",
                 "attempts": 26, "latest": not_seen_latest}]
        if captured_latest is not None:
            rows.append({"name": source, "kind": "refresh", "outcome": "captured",
                         "attempts": 213, "latest": captured_latest})
        db["attempts_24h"] = [r for r in db["attempts_24h"] if r["name"] != source] + rows
        return evidence

    def _outage(self, **overrides):
        # Shape of staging-state 48504631244 (2026-12-10 16:27 MYT): not_seen 13, latest
        # 16:04 MYT, last capture 09:32 MYT.
        values = dict(as_of="2026-12-10T08:27:31.020280+00:00", not_seen_items=13,
                      not_seen_latest="2026-12-10T08:04:09.724331+00:00",
                      captured_latest="2026-12-10T01:32:51.449612+00:00")
        values.update(overrides)
        return self._evidence(**values)

    def _health(self, evidence):
        return generator.build_state(generator.sanitize(evidence))["operational_health"]

    def _baseline(self, evidence):
        evidence["database"]["failure_classes_24h"] = []
        return self._health(evidence)

    def test_fires_on_the_outage_shape_and_changes_nothing_else(self):
        health = self._health(self._outage())
        base = self._baseline(self._outage())
        snkr = health["snkrdunk"]
        self.assertIn("page_shape_suspected", snkr["reasons"])
        self.assertEqual(sorted(set(snkr["reasons"]) - {"page_shape_suspected"}), sorted(base["snkrdunk"]["reasons"]))
        self.assertEqual(snkr["status"], base["snkrdunk"]["status"])
        self.assertEqual(snkr["action"], base["snkrdunk"]["action"])
        self.assertEqual(health["yuyu"], base["yuyu"])

    def test_fires_when_nothing_was_captured_in_24h(self):
        # Shape of 48713253376 (2026-12-11 12:27 MYT): 127 not_seen, no capture row at all.
        evidence = self._evidence(as_of="2026-12-11T04:27:17.311202+00:00", not_seen_items=127,
                                  not_seen_latest="2026-12-11T04:07:24.314458+00:00",
                                  captured_latest=None)
        self.assertIn("page_shape_suspected", self._health(evidence)["snkrdunk"]["reasons"])

    def test_silent_after_recovery(self):
        # Shape of 48744900810 (2026-12-11 16:28 MYT): captures resumed after the last not_seen.
        evidence = self._evidence(as_of="2026-12-11T08:28:00.966212+00:00", not_seen_items=124,
                                  not_seen_latest="2026-12-11T07:05:30.554177+00:00",
                                  captured_latest="2026-12-11T08:02:08.018039+00:00")
        self.assertNotIn("page_shape_suspected", self._health(evidence)["snkrdunk"]["reasons"])

    def test_silent_without_not_seen(self):
        self.assertNotIn("page_shape_suspected",
                         self._health(self._outage(not_seen_items=None))["snkrdunk"]["reasons"])

    def test_silent_below_ten_items(self):
        self.assertNotIn("page_shape_suspected",
                         self._health(self._outage(not_seen_items=9))["snkrdunk"]["reasons"])
        self.assertIn("page_shape_suspected",
                      self._health(self._outage(not_seen_items=10))["snkrdunk"]["reasons"])

    def test_silent_when_the_latest_not_seen_is_older_than_two_hours(self):
        evidence = self._outage(not_seen_latest="2026-12-10T06:27:30+00:00")
        self.assertNotIn("page_shape_suspected", self._health(evidence)["snkrdunk"]["reasons"])

    def test_silent_when_a_capture_is_within_two_hours_before_the_not_seen(self):
        evidence = self._outage(captured_latest="2026-12-10T06:04:10+00:00")
        self.assertNotIn("page_shape_suspected", self._health(evidence)["snkrdunk"]["reasons"])

    def test_yuyu_never_gets_the_reason(self):
        evidence = self._outage(source="yuyutei")
        health = self._health(evidence)
        self.assertNotIn("page_shape_suspected", health["yuyu"]["reasons"])
        self.assertNotIn("page_shape_suspected", health["snkrdunk"]["reasons"])

    def test_healthy_snkrdunk_stays_healthy_without_the_reason(self):
        real = generator.quarantine.aggregate

        def healthy(*args, **kwargs):
            result = real(*args, **kwargs)
            result["snkrdunk"].update(status="HEALTHY", reasons=[], action="silent_state_update")
            return result

        with patch.object(generator.quarantine, "aggregate", side_effect=healthy):
            snkr = self._health(self._outage())["snkrdunk"]
        self.assertEqual((snkr["status"], snkr["reasons"]), ("HEALTHY", []))

    def test_unreadable_times_never_fire(self):
        for bad in (None, "not a time", "2026-12-10T08:04:09"):
            with self.subTest(latest=bad):
                evidence = self._outage(not_seen_latest=bad)
                self.assertNotIn("page_shape_suspected", self._health(evidence)["snkrdunk"]["reasons"])

    def test_datetime_values_are_accepted(self):
        from datetime import datetime, timezone
        failure_classes = {self.NOT_SEEN: {"items": 13, "latest": datetime(2026, 12, 10, 8, 4, tzinfo=timezone.utc)}}
        outcomes = [{"kind": "refresh", "outcome": "captured",
                     "latest": datetime(2026, 12, 10, 1, 32, tzinfo=timezone.utc)}]
        self.assertTrue(generator.page_shape_suspected(
            failure_classes, outcomes, datetime(2026, 12, 10, 8, 27, tzinfo=timezone.utc)))


if __name__ == "__main__":
    unittest.main()
