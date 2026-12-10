"""Offline tests for the read-only staging database connection check."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from ops import common  # noqa: E402
from ops import connection_check  # noqa: E402
from ops import db as ops_db  # noqa: E402


# The real builder, captured before any patch: the check must get the sslmode floor from it.
_connect_kwargs = ops_db.connect_kwargs


class ConnectionCheck(unittest.TestCase):
    def _run(self, connect, row=(True, "TLSv1.3", "TLS_AES_256_GCM_SHA384"), verify=None):
        variables = {"PGUSER": "u", "PGPASSWORD": "secret-password", "PGDATABASE": "d"}
        proxy = {"domain": "example.invalid", "proxyPort": 1}
        conn = mock.Mock()
        conn.execute.return_value.fetchone.return_value = row
        opened = {}
        def _open(kwargs):
            opened.update(kwargs)
            return conn
        connect.side_effect = _open
        resolve = mock.patch.object(ops_db, "resolve", return_value=(proxy, variables))
        kwargs = mock.patch.object(ops_db, "connect_kwargs", side_effect=_connect_kwargs)
        fingerprint = mock.patch.object(ops_db, "verify", side_effect=verify)
        expected = ops_db.Expected("owner", "u")
        identity = mock.patch.object(ops_db, "expected_identity", return_value=expected)
        self.asserted = mock.patch.object(ops_db, "assert_expected_user")
        with tempfile.TemporaryDirectory() as tmp, resolve, kwargs, fingerprint, identity, \
                self.asserted as asserted, mock.patch.object(connection_check, "_open", connect):
            result = connection_check.run(Path(tmp))
            # Every connect is identity-checked against what resolve() expects.
            asserted.assert_called_once_with(conn, expected)
            written = json.loads((Path(tmp) / "connection-check.json").read_text())
        return result, written, opened, conn, variables

    def test_reports_encryption_separately_from_a_passing_fingerprint(self):
        connect = mock.Mock()
        result, written, opened, conn, variables = self._run(connect)
        self.assertEqual(result["tls"], {
            "negotiated": True, "protocol": "TLSv1.3", "cipher": "TLS_AES_256_GCM_SHA384",
        })
        self.assertEqual(result["fingerprint"], {"ok": True})
        self.assertEqual(written, result)
        self.assertEqual(opened["sslmode"], "require")
        self.assertNotIn("example.invalid", json.dumps({"tls": result["tls"], "fingerprint": result["fingerprint"]}))
        conn.close.assert_called()
        self.assertEqual(variables, {})  # cleared

    def test_fingerprint_failure_does_not_hide_encryption(self):
        connect = mock.Mock()
        result, written, opened, conn, _ = self._run(
            connect, verify=common.Refused("staging database fingerprint failed: tables"))
        self.assertEqual(result["tls"]["negotiated"], True)
        self.assertEqual(result["fingerprint"], {
            "ok": False, "reason": "staging database fingerprint failed: tables",
        })
        self.assertEqual(written, result)
        conn.close.assert_called()

    def test_output_has_no_host_port_user_password_or_connection_string(self):
        connect = mock.Mock()
        result, written, opened, conn, _ = self._run(connect)
        blob = json.dumps(result) + json.dumps(written)
        for forbidden in ("example.invalid", "secret-password", "PGPASSWORD", "://", ":1", "user=u"):
            self.assertNotIn(forbidden, blob)
        self.assertNotIn("host", result)
        self.assertNotIn("port", result)
        self.assertNotIn("user", result)
        self.assertNotIn("password", result)
        self.assertNotIn("dsn", result)
        self.assertNotIn("connection_string", result)

    def test_connection_errors_are_class_only(self):
        class FakeError(Exception):
            sqlstate = "08001"

        connect = mock.Mock(side_effect=FakeError("could not connect to server at example.invalid port 1"))
        variables = {"PGUSER": "u", "PGPASSWORD": "secret-password", "PGDATABASE": "d"}
        proxy = {"domain": "example.invalid", "proxyPort": 1}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(ops_db, "resolve", return_value=(proxy, variables)), \
                mock.patch.object(ops_db, "expected_identity", return_value=ops_db.Expected("owner", "u")), \
                mock.patch.object(ops_db, "connect_kwargs", side_effect=_connect_kwargs), \
                mock.patch.object(connection_check, "_open", connect):
            with self.assertRaises(common.Refused) as raised:
                connection_check.run(Path(tmp))
        text = str(raised.exception)
        self.assertIn("staging database connection failed", text)
        self.assertNotIn("example.invalid", text)
        self.assertNotIn("secret-password", text)
        self.assertNotIn("port 1", text)
        # class-only: type and bucket, not the driver message
        self.assertIn("FakeError", text)
        self.assertNotIn("could not connect", text)
        self.assertEqual(variables, {})

    def test_unencrypted_session_is_reported_without_failing_the_check_itself(self):
        connect = mock.Mock()
        result, written, opened, conn, _ = self._run(connect, row=(False, None, None))
        self.assertEqual(result["tls"], {"negotiated": False})
        self.assertEqual(result["fingerprint"], {"ok": True})
        self.assertEqual(written, result)
        self.assertEqual(opened["sslmode"], "require")


class Registered(unittest.TestCase):
    def test_registered_as_read_runbook_that_runs_the_check(self):
        from ops import run
        kind, collector, handler = run.RUNBOOKS["connection-check"]
        self.assertEqual((kind, collector), ("read", False))
        with mock.patch.object(connection_check, "run", return_value={"tls": {}}) as check:
            self.assertEqual(handler(mock.Mock(), "out-dir"), {"tls": {}})
        check.assert_called_once_with("out-dir")
