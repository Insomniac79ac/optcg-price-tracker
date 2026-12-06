"""The collector engine gives up on a connect that is accepted and never answered."""
from __future__ import annotations

import socket
import threading
import time
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine, text

from snkrdunk_collector import db


class ConnectArgsTestCase(unittest.TestCase):
    def test_postgresql_url_gets_the_timeout(self):
        self.assertEqual(
            db.connect_args("postgresql+psycopg://u:p@db.example:5432/opcg"),
            {"connect_timeout": db.CONNECT_TIMEOUT_SECONDS},
        )

    def test_timeout_in_the_url_wins(self):
        self.assertEqual(
            db.connect_args("postgresql+psycopg://u:p@db.example:5432/opcg?connect_timeout=3"),
            {},
        )

    def test_other_backends_get_nothing(self):
        self.assertEqual(db.connect_args("sqlite:///:memory:"), {})


class SilentServerTestCase(unittest.TestCase):
    """A local socket that accepts and never speaks: the box-network hang."""

    def setUp(self):
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(8)
        self.port = self.server.getsockname()[1]
        self.accepted = []
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._accept, daemon=True)
        self.thread.start()

    def _accept(self):
        self.server.settimeout(0.2)
        while not self.stop.is_set():
            try:
                conn, _ = self.server.accept()
                self.accepted.append(conn)
            except OSError:
                continue

    def tearDown(self):
        self.stop.set()
        self.thread.join(timeout=2)
        for conn in self.accepted:
            conn.close()
        self.server.close()

    def test_connect_fails_within_the_timeout(self):
        url = f"postgresql+psycopg://opcg:opcg@127.0.0.1:{self.port}/opcg"
        with patch.object(db, "CONNECT_TIMEOUT_SECONDS", 2):
            args = db.connect_args(url)
        self.assertEqual(args, {"connect_timeout": 2})
        engine = create_engine(url, future=True, connect_args=args)
        started = time.monotonic()
        with self.assertRaises(Exception):
            with engine.connect() as connection:
                connection.execute(text("select 1"))
        elapsed = time.monotonic() - started
        engine.dispose()
        self.assertGreaterEqual(len(self.accepted), 1)
        self.assertGreaterEqual(elapsed, 1.5)
        self.assertLess(elapsed, 10.0)
