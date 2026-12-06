"""Every context key our own log calls write must survive sanitize_context.

REDACT_KEY_SUBSTRINGS matches on substrings, so a counter named like
``distinct_keys`` or ``cache_key`` would be stored as [REDACTED] and silently
vanish from app_log_events. This test reads every record_app_log,
log_exception and cache._log_throttled call under app/ that passes a literal
context dict, plus the rate_limit_summary row built in code, and fails if any
key would be redacted. A key that really holds a secret must not be logged at
all; rename the field instead of adding it here.
"""

import ast
from pathlib import Path

from app.core.rate_limit import BlockedRequestCounts
from app.services.app_logging import _is_secret_key, sanitize_context

APP_DIR = Path(__file__).resolve().parents[1] / "app"
LOG_CALLS = {"record_app_log", "log_exception", "_log_throttled"}


def _literal_context_keys():
    keys: dict[str, set[str]] = {}
    calls = 0
    for path in sorted(APP_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if name not in LOG_CALLS:
                continue
            for keyword in node.keywords:
                if keyword.arg != "context" or not isinstance(keyword.value, ast.Dict):
                    continue
                calls += 1
                for sub in ast.walk(keyword.value):
                    if isinstance(sub, ast.Dict):
                        for key in sub.keys:
                            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                                keys.setdefault(key.value, set()).add(
                                    f"{path.relative_to(APP_DIR.parent)}:{key.lineno}"
                                )
    return calls, keys


def test_literal_log_context_keys_are_not_redacted():
    calls, keys = _literal_context_keys()
    # Guards the scanner itself: 45 literal context dicts under app/ on 2026-12-03.
    assert calls >= 30, calls
    redacted = {key: sorted(where) for key, where in keys.items() if _is_secret_key(key)}
    assert redacted == {}


def test_rate_limit_summary_row_survives_sanitize_context(monkeypatch):
    import app.core.rate_limit as rate_limit

    monkeypatch.setattr(rate_limit, "_emit_rate_limit_summaries", lambda summaries: None)
    counts = BlockedRequestCounts(clock=lambda: 120.0)
    counts.record("public_read", "ip:203.0.113.7")
    counts.record("public_read", "ip:203.0.113.7")
    summaries = counts.flush_window()
    assert summaries
    for summary in summaries:
        assert sanitize_context(summary) == summary
