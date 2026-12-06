"""A green run only verifies lines the tests executed: patched lines the suite never runs make a patch unverified."""
from pathlib import Path

from prbot.agents.tester import DockerRunner, LocalRunner, Tester
from prbot.coverage_gate import changed_lines, describe
from prbot.models import PatchProposal
from prbot.offline import N1_FIX, N1_OLD, make_diff
from prbot.workspace import Workspace

DEAD_CODE = '''

def export_totals_csv(totals):
    """Never called by any test."""
    rows = ["name,total"]
    for name, total in totals.items():
        rows.append(f"{name},{total}")
    return "\\n".join(rows)
'''


def _dead_code_patch(root):
    ws = Workspace(root)
    return PatchProposal(diff=make_diff(ws, {"app/reports.py": [(N1_OLD, N1_FIX.rstrip("\n") + "\n" + DEAD_CODE)]}))


def test_changed_lines_come_from_the_applied_result():
    before = {"a.py": "x = 1\ny = 2\nz = 3\n", "notes.md": "old\n", "gone.py": "q = 1\n"}
    after = {"a.py": "x = 1\ny = 20\nnew = 4\nz = 3\n", "notes.md": "new\n", "gone.py": None, "fresh.py": "a = 1\nb = 2\n"}
    assert changed_lines(before, after) == {"a.py": [2, 3], "fresh.py": [1, 2]}


def test_describe_compacts_ranges():
    assert describe({"app/x.py": [3, 4, 5, 9], "app/a.py": [1]}) == "app/a.py:1, app/x.py:3-5,9"


def test_covered_fix_is_verified_and_counted(demo_copy):
    tester = Tester(LocalRunner(), timeout=60)
    base = tester.baseline(str(demo_copy))
    r = tester.verify(str(demo_copy), PatchProposal(diff=make_diff(Workspace(demo_copy), {"app/reports.py": [(N1_OLD, N1_FIX)]})), base)
    assert r.passed, r.log
    assert r.coverage_checked > 0 and r.uncovered_lines == {} and r.coverage_error == ""


def test_green_run_with_unexecuted_patch_lines_is_not_verified(demo_copy):
    tester = Tester(LocalRunner(), timeout=60)
    base = tester.baseline(str(demo_copy))
    r = tester.verify(str(demo_copy), _dead_code_patch(demo_copy), base)
    assert r.exit_code == 0 and r.missing_ids == [], r.log
    assert not r.passed
    assert list(r.uncovered_lines) == ["app/reports.py"] and len(r.uncovered_lines["app/reports.py"]) >= 4
    assert "never ran under the test suite" in r.log and "app/reports.py:" in r.log


def test_gate_can_be_turned_off(demo_copy):
    tester = Tester(LocalRunner(), timeout=60, coverage_gate=False)
    r = tester.verify(str(demo_copy), _dead_code_patch(demo_copy), tester.baseline(str(demo_copy)))
    assert r.passed, r.log
    assert r.coverage_checked == 0 and r.uncovered_lines == {}


def test_docker_coverage_run_adds_only_a_report_mount():
    cmd = DockerRunner("img:tag").build_cmd(Path("/tmp/x"), "c1", cov_dir=Path("/tmp/cov"))
    joined = " ".join(cmd)
    for flag in ["--network none", "--read-only", "--cap-drop ALL", "/tmp/x:/workspace:ro", "/tmp/cov:/prbot-cov:rw"]:
        assert flag in joined
    assert cmd[cmd.index("img:tag") + 1:] == ["python", "/prbot-cov/_prbot_cov.py", "-p", "no:cacheprovider", "-rA"]
    plain = DockerRunner("img:tag").build_cmd(Path("/tmp/x"), "c1")
    assert "/prbot-cov" not in " ".join(plain)
