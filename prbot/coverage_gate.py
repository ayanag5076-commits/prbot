"""Changed-line coverage gate: a green run only verifies the lines the tests actually executed.

Locking the tests (guard.py) closes half the gap. The other half: if the suite never runs the lines a patch
touches, "all tests pass" says nothing about the fix. So the patched run is measured with coverage.py, and
every executable line the patch adds or modifies must have run. Any line that did not makes the patch
unverified: it is fed back to the patcher and, if no attempt fixes it, never pushed.
"""
from __future__ import annotations

import difflib
import json
from pathlib import Path

WRAPPER_NAME = "_prbot_cov.py"
TARGETS_NAME = "targets.json"
RESULT_NAME = "coverage.json"

# Runs inside the sandbox in place of `python -m pytest`. Measures the run, then asks coverage.py which
# statements of each target file never executed. Files the tests never imported count as fully missed.
WRAPPER_SOURCE = '''\
import json, os, sys

here = os.path.dirname(os.path.abspath(__file__))
sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != here]
sys.path.insert(0, os.getcwd())  # same import root as `python -m pytest`
out_dir = os.environ.get("PRBOT_COV_DIR", here)
with open(os.path.join(out_dir, "targets.json")) as fh:
    targets = json.load(fh)

def dump(payload):
    with open(os.path.join(out_dir, "coverage.json"), "w") as fh:
        json.dump(payload, fh)

try:
    import coverage
except ImportError:
    dump({"error": "coverage.py is not installed in the test environment"})
    import pytest
    sys.exit(pytest.main(sys.argv[1:]))

cov = coverage.Coverage(data_file=None, config_file=False)
cov.start()
import pytest
rc = pytest.main(sys.argv[1:])
cov.stop()
files = {}
for rel in targets:
    try:
        _, statements, _, missing, _ = cov.analysis2(os.path.abspath(rel))
        files[rel] = {"statements": sorted(statements), "missing": sorted(missing)}
    except Exception as exc:  # unparsable file: report it, the gate treats it as unverified
        files[rel] = {"error": f"{type(exc).__name__}: {exc}"}
dump({"files": files})
sys.exit(int(rc))
'''


def changed_lines(before: dict[str, str | None], after: dict[str, str | None]) -> dict[str, list[int]]:
    """New-side line numbers each patched .py file adds or modifies, from the real before/after contents.
    Computed from the applied result rather than the hunk headers, which LLM diffs often get wrong."""
    out: dict[str, list[int]] = {}
    for path, new in after.items():
        if new is None or not path.endswith(".py"):
            continue
        old_lines = (before.get(path) or "").splitlines()
        new_lines = new.splitlines()
        lines: list[int] = []
        for tag, _i1, _i2, j1, j2 in difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False).get_opcodes():
            if tag in ("replace", "insert"):
                lines.extend(range(j1 + 1, j2 + 1))
        if lines:
            out[path] = lines
    return out


def prepare(out_dir: Path, targets: dict[str, list[int]]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / WRAPPER_NAME).write_text(WRAPPER_SOURCE)
    (out_dir / TARGETS_NAME).write_text(json.dumps(sorted(targets)))
    for p in (out_dir, out_dir / WRAPPER_NAME, out_dir / TARGETS_NAME):  # sandbox user has no DAC override
        p.chmod(0o777 if p.is_dir() else 0o644)


def evaluate(out_dir: Path, targets: dict[str, list[int]]) -> tuple[dict[str, list[int]], int, str]:
    """(uncovered {file: [lines]}, executable changed lines checked, error or "")."""
    result_file = out_dir / RESULT_NAME
    if not result_file.is_file():
        return {}, 0, "the coverage run produced no report"
    data = json.loads(result_file.read_text())
    if data.get("error"):
        return {}, 0, data["error"]
    uncovered: dict[str, list[int]] = {}
    checked = 0
    for path, lines in targets.items():
        info = data.get("files", {}).get(path)
        if not info or info.get("error"):
            return {}, 0, f"could not measure {path}: {(info or {}).get('error', 'no data')}"
        statements, missing = set(info["statements"]), set(info["missing"])
        executable = [n for n in lines if n in statements]  # comments, blanks, continuation lines don't count
        checked += len(executable)
        miss = [n for n in executable if n in missing]
        if miss:
            uncovered[path] = miss
    return uncovered, checked, ""


def _ranges(lines: list[int]) -> str:
    parts, start, prev = [], lines[0], lines[0]
    for n in lines[1:] + [None]:  # type: ignore[list-item]
        if n is not None and n == prev + 1:
            prev = n
            continue
        parts.append(str(start) if start == prev else f"{start}-{prev}")
        if n is not None:
            start = prev = n
    return ",".join(parts)


def describe(uncovered: dict[str, list[int]]) -> str:
    return ", ".join(f"{p}:{_ranges(ls)}" for p, ls in sorted(uncovered.items()))


def uncovered_message(uncovered: dict[str, list[int]]) -> str:
    n = sum(len(v) for v in uncovered.values())
    return (f"\n\nprbot: tests passed, but {n} changed line(s) never ran under the test suite: {describe(uncovered)}. "
            "A green run says nothing about code the tests don't execute, so this patch is NOT verified. Put the "
            "fix in code the existing tests exercise (tests are read-only), or leave it for human review.")
