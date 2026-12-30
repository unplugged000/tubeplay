"""Tests for the diff-aware mutation testing runner."""

import json
from pathlib import Path

from tools import mutate_check


def test_parse_hunk_lines_covers_additions_and_deletions() -> None:
    diff = """\
diff --git a/x.py b/x.py
--- a/x.py
+++ b/x.py
@@ -10,0 +11,3 @@ def foo():
@@ -20,2 +23,0 @@ def bar():
@@ -30 +31 @@ def baz():
"""
    assert mutate_check.parse_hunk_lines(diff) == {11, 12, 13, 23, 24, 31}


def test_selectors_for_lines_scopes_to_touched_functions_and_methods() -> None:
    source = """\
LIMIT = 10


def helper(x: int) -> int:
    def inner(y: int) -> int:
        return y + 1
    return inner(x)


class Box:
    @property
    def size(self) -> int:
        return LIMIT

    def grow(self, n: int) -> int:
        return n + 1
"""
    # Touching inside a nested function selects the enclosing top-level function.
    assert mutate_check.selectors_for_lines("tubeplay/crt/helper.py", source, {6}) == [
        "tubeplay.crt.helper.x_helper__mutmut_*"
    ]
    # Touching a decorated method and another method selects both class-mangled names.
    assert mutate_check.selectors_for_lines("tubeplay/crt/helper.py", source, {11, 16}) == [
        "tubeplay.crt.helper.xǁBoxǁsize__mutmut_*",
        "tubeplay.crt.helper.xǁBoxǁgrow__mutmut_*",
    ]
    # Touching a module-level constant falls back to the entire module.
    assert mutate_check.selectors_for_lines("tubeplay/crt/helper.py", source, {1, 6}) == [
        "tubeplay.crt.helper.*"
    ]


def test_format_mutant_diff_and_summarize_file(tmp_path: Path) -> None:
    mutated_file = tmp_path / "mutants/tubeplay/crt/helper.py"
    mutated_file.parent.mkdir(parents=True)
    mutated_file.write_text(
        """\
def x_check__mutmut_orig(x: int) -> bool:
    return x > 0 # type: ignore # mutmut generated

def x_check__mutmut_1(x: int) -> bool:
    return x >= 0 # type: ignore # mutmut generated
""",
        encoding="utf-8",
    )
    meta_file = tmp_path / "mutants/tubeplay/crt/helper.py.meta"
    meta_file.write_text(
        json.dumps(
            {
                "exit_code_by_key": {
                    "tubeplay.crt.helper.x_check__mutmut_1": 0,
                    "tubeplay.crt.helper.x_check__mutmut_2": 1,
                    "tubeplay.crt.helper.x_check__mutmut_3": 33,
                    "tubeplay.crt.helper.x_other__mutmut_1": 0,
                }
            }
        ),
        encoding="utf-8",
    )
    summary = mutate_check.summarize_file(
        "tubeplay/crt/helper.py",
        ["tubeplay.crt.helper.x_check__mutmut_*"],
        root=tmp_path,
    )
    assert summary.killed == 1
    assert summary.survived == ["tubeplay.crt.helper.x_check__mutmut_1"]
    assert summary.no_tests == ["tubeplay.crt.helper.x_check__mutmut_3"]
    assert summary.checked == 3

    functions = mutate_check._extract_functions(mutated_file.read_text(encoding="utf-8"))
    diff = mutate_check.format_mutant_diff("tubeplay.crt.helper.x_check__mutmut_1", functions)
    assert diff == "  check__mutmut_1: return x > 0  ==>  return x >= 0"


def test_configured_hotspots_all_exist() -> None:
    hotspots = mutate_check.load_hotspots()
    assert hotspots
    for relpath in hotspots:
        assert (mutate_check.ROOT / relpath).is_file(), relpath
