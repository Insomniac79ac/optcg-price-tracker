"""The capture-text helper is copied, not shared, so that a change to one
collector does not release the other (see the Yuyu-Tei capture-text mission).
This test keeps the two copies identical: functions and the constants they use
are compared by AST, so a comment edit does not trip it, and a copy that drops
one of them fails."""

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COPIES = (
    ROOT / "services/snkrdunk_collector/snkrdunk_collector/browser.py",
    ROOT / "services/yuyutei_collector/yuyutei_collector/browser.py",
)
FUNCTIONS = ("normalize_capture_text", "log_text")
CONSTANTS = ("LONE_SURROGATE", "NORMALIZED_OFFSETS_MAX", "LOG_TEXT_MAX")


def definitions(path):
    found = {}
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.FunctionDef) and node.name in FUNCTIONS:
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant):
                body = body[1:]  # docstring wording may differ; the code may not
            found[node.name] = ast.dump(ast.Module(body=body, type_ignores=[])) + ast.dump(node.args)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in CONSTANTS:
                    found[target.id] = ast.dump(node.value)
    return found


class CaptureTextHelperParityTest(unittest.TestCase):
    def test_both_copies_define_every_helper_and_constant(self):
        for path in COPIES:
            missing = sorted(set(FUNCTIONS + CONSTANTS) - set(definitions(path)))
            self.assertEqual(missing, [], f"{path.relative_to(ROOT)} is missing {missing}")

    def test_the_two_copies_are_identical(self):
        snkrdunk, yuyutei = (definitions(path) for path in COPIES)
        for name in FUNCTIONS + CONSTANTS:
            self.assertEqual(snkrdunk.get(name), yuyutei.get(name), f"{name} differs between the collectors")


if __name__ == "__main__":
    unittest.main()
