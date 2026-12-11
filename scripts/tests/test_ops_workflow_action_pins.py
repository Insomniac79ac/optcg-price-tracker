"""Every GitHub Actions `uses:` in .github is pinned to a full commit SHA.

A tag such as actions/checkout@v4 can be moved to other code at any time; a 40-hex commit SHA
cannot. This test reads every workflow (and any local action under .github/actions) and fails on
a `uses:` that is not pinned, so the pins cannot drift at the next edit. It needs no network:
the tag comment is only checked for presence; whether it still matches the SHA is checked when
a pin is changed.

Rules:
- `owner/repo[/path]@<ref>`: ref must be exactly 40 lowercase hex and the line must carry a
  trailing `# vX.Y.Z` comment naming the tag it was resolved from.
- `./local/path`: allowed (code from this repository at the same commit).
- `docker://image`: allowed only with an `@sha256:<64 hex>` digest.
"""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCAN_DIRS = (ROOT / ".github" / "workflows", ROOT / ".github" / "actions")

USES_LINE = re.compile(r"^\s*(?:-\s+)?uses\s*:\s*(?P<value>.*?)\s*$")
SHA = re.compile(r"[0-9a-f]{40}")
TAG_COMMENT = re.compile(r"#\s*v\d+(?:\.\d+){0,2}\b")
DOCKER_DIGEST = re.compile(r"^docker://[^@\s]+@sha256:[0-9a-f]{64}$")


def split_value(raw):
    """Return (reference, comment) for the text after `uses:`."""
    raw = raw.strip()
    comment = ""
    if raw[:1] in ("'", '"'):
        quote = raw[0]
        end = raw.find(quote, 1)
        if end == -1:
            return raw, ""
        ref, rest = raw[1:end], raw[end + 1:].strip()
        if rest.startswith("#"):
            comment = rest
        return ref.strip(), comment
    if " #" in raw or "\t#" in raw:
        idx = min(i for i in (raw.find(" #"), raw.find("\t#")) if i != -1)
        return raw[:idx].strip(), raw[idx:].strip()
    return raw, comment


def problem(raw):
    """Why one `uses:` value is not acceptable, or None when it is."""
    ref, comment = split_value(raw)
    if not ref:
        return "empty uses"
    if ref.startswith("./"):
        return None
    if ref.startswith("docker://"):
        return None if DOCKER_DIGEST.match(ref) else "docker image without an @sha256 digest"
    if "@" not in ref:
        return "no @ref"
    _, version = ref.rsplit("@", 1)
    if not SHA.fullmatch(version):
        return f"ref {version!r} is not a 40-hex commit SHA"
    if not TAG_COMMENT.search(comment):
        return "pinned SHA without a '# vX.Y.Z' tag comment"
    return None


def scan_text(text):
    out = []
    for number, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith("#"):
            continue
        match = USES_LINE.match(line)
        if not match:
            continue
        reason = problem(match.group("value"))
        if reason:
            out.append((number, line.strip(), reason))
    return out


def workflow_files():
    files = []
    for base in SCAN_DIRS:
        if base.is_dir():
            files.extend(sorted(p for p in base.rglob("*") if p.suffix in (".yml", ".yaml")))
    return files


class WorkflowActionPins(unittest.TestCase):
    def test_workflows_exist(self):
        self.assertTrue(workflow_files(), "no workflow files found; the guard would be a no-op")

    def test_every_uses_is_pinned(self):
        failures, seen = [], 0
        for path in workflow_files():
            text = path.read_text(encoding="utf-8")
            seen += sum(1 for line in text.splitlines()
                        if USES_LINE.match(line) and not line.lstrip().startswith("#"))
            for number, line, reason in scan_text(text):
                failures.append(f"{path.relative_to(ROOT)}:{number}: {reason}: {line}")
        self.assertGreater(seen, 0, "no uses: lines found; the guard would be a no-op")
        self.assertEqual(failures, [], "unpinned actions:\n" + "\n".join(failures))


class GuardRefusesUnpinned(unittest.TestCase):
    """Planted mutations: the guard must fail on these, so it is not a no-op."""

    SHA_OK = "11d5960a326750d5838078e36cf38b85af677262"

    def assertRefused(self, line):
        self.assertTrue(scan_text(line), f"guard accepted {line!r}")

    def assertAccepted(self, line):
        self.assertEqual(scan_text(line), [], f"guard refused {line!r}")

    def test_major_tag_refused(self):
        self.assertRefused("      - uses: actions/checkout@v4")

    def test_short_sha_refused(self):
        self.assertRefused("      - uses: actions/checkout@11d5960a3267 # v4.4.0")
        self.assertRefused(f"      - uses: actions/checkout@{self.SHA_OK[:39]} # v4.4.0")

    def test_branch_refused(self):
        self.assertRefused("      - uses: actions/checkout@main")

    def test_uppercase_or_long_sha_refused(self):
        self.assertRefused(f"      - uses: actions/checkout@{self.SHA_OK.upper()} # v4.4.0")
        self.assertRefused(f"      - uses: actions/checkout@{self.SHA_OK}0 # v4.4.0")

    def test_missing_ref_refused(self):
        self.assertRefused("    uses: actions/checkout")

    def test_quoted_forms(self):
        self.assertRefused('      - uses: "actions/checkout@v4"')
        self.assertRefused("      - uses: 'actions/checkout@v4'")
        self.assertAccepted(f'      - uses: "actions/checkout@{self.SHA_OK}" # v4.4.0')
        self.assertAccepted(f"      - uses: 'actions/checkout@{self.SHA_OK}' # v4.4.0")

    def test_tag_comment_required(self):
        self.assertRefused(f"      - uses: actions/checkout@{self.SHA_OK}")
        self.assertRefused(f"      - uses: actions/checkout@{self.SHA_OK} # pinned")
        self.assertAccepted(f"      - uses: actions/checkout@{self.SHA_OK} # v4.4.0")
        self.assertAccepted(f"    uses: actions/checkout@{self.SHA_OK}  #  v4.4.0")

    def test_reusable_workflow_and_subpath(self):
        self.assertRefused("    uses: octo/repo/.github/workflows/x.yml@v1")
        self.assertAccepted(f"    uses: octo/repo/.github/workflows/x.yml@{self.SHA_OK} # v1.2.3")

    def test_local_path_allowed(self):
        self.assertAccepted("    uses: ./.github/workflows/staging-delivery.yml")
        self.assertAccepted("      - uses: ./.github/actions/setup")

    def test_docker_needs_digest(self):
        self.assertRefused("      - uses: docker://alpine:3.20")
        self.assertAccepted("      - uses: docker://alpine@sha256:" + "a" * 64)

    def test_commented_out_line_ignored(self):
        self.assertAccepted("      # - uses: actions/checkout@v4")


if __name__ == "__main__":
    unittest.main()
