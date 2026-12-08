"""Every staging database connect site under scripts/ checks the connected identity.

A structural scan: any psycopg.connect( or create_engine( outside scripts/tests must sit in a file
on the allowlist below, and every allowlisted file (other than the exempt one) must call
assert_expected_user. Also: only ops-readonly's Run step and ops-write's readonly-role runbook
receive the read role's secrets; CI, staging-verify and staging-delivery never do.
"""
from pathlib import Path
import re
import sys
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from ops import catalogue_import, common, db  # noqa: E402

CONNECT = re.compile(r"psycopg\.connect\(|create_engine\(")
# file: number of connect calls in it. Each file calls assert_expected_user on what it opens.
ALLOWLIST = {
    "scripts/apply_staging_raw_dependency.py": 1,
    "scripts/deploy_staging_collectors.py": 1,
    "scripts/generate_staging_state.py": 1,
    "scripts/snkr_storage_canary.py": 1,
    "scripts/staging_db_read_check.py": 1,
    "scripts/verify_staging_delivery.py": 1,
    "scripts/yuyu_identity_capture_enqueue.py": 2,
    "scripts/ops/apply_migration.py": 2,
    "scripts/ops/connection_check.py": 1,
    "scripts/ops/db.py": 2,
    "scripts/ops/readonly_role.py": 1,
    "scripts/ops/role_proof.py": 1,
}
# Not the staging ops path: an engine from a caller-supplied URL for a local maintenance script.
EXEMPT = {"scripts/canonicalize_snkrdunk_mapping_urls.py": 1}
# The catalogue importer connects inside services/api from the URL proxy_url() builds; proxy_url()
# runs check_identity() on that URL first (tested below).
URL_HANDOFF = {"scripts/ops/catalogue_import.py"}
ROLE_SECRETS = ("STAGING_READONLY_PGUSER", "STAGING_READONLY_PGPASSWORD")


def sites():
    found = {}
    for path in (ROOT / "scripts").rglob("*.py"):
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith("scripts/tests/"):
            continue
        count = len(CONNECT.findall(path.read_text()))
        if count:
            found[rel] = count
    return found


class ConnectSiteTests(unittest.TestCase):
    def test_every_connect_site_is_listed(self):
        self.assertEqual(sites(), {**ALLOWLIST, **EXEMPT})

    def test_every_listed_file_checks_identity(self):
        for rel in sorted(ALLOWLIST) + sorted(URL_HANDOFF):
            self.assertIn("assert_expected_user", (ROOT / rel).read_text(), rel)

    def test_resolve_and_connect_kwargs_callers_are_known(self):
        callers = set()
        for path in (ROOT / "scripts").rglob("*.py"):
            rel = path.relative_to(ROOT).as_posix()
            if rel.startswith("scripts/tests/"):
                continue
            text = path.read_text()
            if re.search(r"ops_db\.resolve\(|ops_db\.connect_kwargs\(|\(resolve or ops_db\.resolve\)\(", text):
                callers.add(rel)
        self.assertEqual(callers, {
            "scripts/deploy_staging_collectors.py", "scripts/generate_staging_state.py",
            "scripts/snkr_storage_canary.py", "scripts/verify_staging_delivery.py",
            "scripts/yuyu_identity_capture_enqueue.py", "scripts/ops/apply_migration.py",
            "scripts/ops/catalogue_import.py", "scripts/ops/connection_check.py",
            "scripts/ops/enqueue_remaining.py", "scripts/ops/f1_approve.py",
            "scripts/ops/readonly_role.py", "scripts/ops/refresh_backfill.py",
            "scripts/ops/role_proof.py", "scripts/ops/staging_state.py",
        })

    def test_catalogue_url_identity_is_checked_and_refusal_names_no_role(self):
        conn = mock.Mock()
        conn.execute.return_value.fetchone.return_value = ("someone_else", "someone_else", "d")
        with self.assertRaises(common.Refused) as caught:
            catalogue_import.check_identity("postgresql://x", db.Expected("owner", "owner_user"),
                                            connect=lambda *a, **k: conn)
        self.assertEqual(str(caught.exception), db.IDENTITY_REFUSAL)
        conn.close.assert_called_once()


class WorkflowSecretTests(unittest.TestCase):
    def workflow(self, name):
        return yaml.safe_load((ROOT / ".github/workflows" / name).read_text())

    def test_ops_readonly_passes_role_secrets_to_the_run_step_only(self):
        job = self.workflow("ops-readonly.yml")["jobs"]["runbook"]
        holders = [s.get("name") for s in job["steps"]
                   if any(k in (s.get("env") or {}) for k in ROLE_SECRETS)]
        self.assertEqual(holders, ["Run runbook"])
        self.assertFalse(any(k in (job.get("env") or {}) for k in ROLE_SECRETS))

    def test_ops_write_passes_role_secrets_only_for_readonly_role(self):
        jobs = self.workflow("ops-write.yml")["jobs"]
        self.assertFalse(any(k in str(jobs["owner-approval"]) for k in ROLE_SECRETS))
        for step in jobs["runbook"]["steps"]:
            for key in ROLE_SECRETS:
                value = (step.get("env") or {}).get(key)
                if value is not None:
                    self.assertEqual(value, "${{ inputs.runbook == 'readonly-role' && secrets.%s || '' }}" % key)

    def test_other_workflows_never_receive_role_secrets(self):
        for path in (ROOT / ".github/workflows").glob("*.yml"):
            if path.name in ("ops-readonly.yml", "ops-write.yml"):
                continue
            text = path.read_text()
            for key in ROLE_SECRETS:
                self.assertNotIn(key, text, path.name)


if __name__ == "__main__":
    unittest.main()
