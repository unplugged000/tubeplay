"""Diff-aware mutation testing runner for tubeplay's pure-logic hotspot modules.

Reads the hotspot allowlist from `[tool.mutmut].only_mutate` in `pyproject.toml`,
maps git diff hunks to touched functions via `ast`, runs `mutmut` on only those
functions (or on explicit files / `--all`), and prints compact surviving diffs.
"""

from __future__ import annotations

import argparse
import ast
import difflib
import fnmatch
import json
import re
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLASS_SEP = "ǁ"
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)
_GENERATED_MARK = " # type: ignore # mutmut generated"

_EXIT_STATUS: dict[int | None, str] = {
    1: "killed",
    3: "killed",
    0: "survived",
    5: "no tests",
    33: "no tests",
    34: "skipped",
    35: "suspicious",
    36: "timeout",
    37: "type check",
    -24: "timeout",
    24: "timeout",
    152: "timeout",
    255: "timeout",
    -11: "segfault",
    -9: "segfault",
    None: "not checked",
}


@dataclass(frozen=True)
class FileSummary:
    path: str
    killed: int
    survived: list[str]
    no_tests: list[str]
    timeout: int
    other: int

    @property
    def checked(self) -> int:
        return self.killed + len(self.survived) + len(self.no_tests) + self.timeout + self.other

    @property
    def score(self) -> float:
        return (self.killed + self.timeout) / self.checked * 100.0 if self.checked else 100.0


def load_hotspots(root: Path = ROOT) -> list[str]:
    """Return `[tool.mutmut].only_mutate` paths from `pyproject.toml`."""
    data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    raw = data.get("tool", {}).get("mutmut", {}).get("only_mutate", [])
    return [str(entry) for entry in raw]


def module_name(relpath: str) -> str:
    """Convert `tubeplay/crt/helper.py` to `tubeplay.crt.helper`."""
    return relpath.removesuffix(".py").replace("/", ".")


def mangle_function(name: str, class_name: str | None = None) -> str:
    """Match mutmut 3.x function mangling (`x_fn` or `xǁClsǁmethod`)."""
    if class_name is not None:
        return f"x{CLASS_SEP}{class_name}{CLASS_SEP}{name}"
    return f"x_{name}"


def parse_hunk_lines(diff_text: str) -> set[int]:
    """Return 1-based new-file line numbers touched by unified `-U0` diff hunks."""
    lines: set[int] = set()
    for match in _HUNK.finditer(diff_text):
        start = int(match[1])
        count = 1 if match[2] is None else int(match[2])
        if count == 0:
            # Pure deletion: anchor on the surrounding lines so its enclosing function is selected.
            if start > 0:
                lines.add(start)
            lines.add(start + 1)
        else:
            lines.update(range(start, start + count))
    return lines


def selectors_for_lines(relpath: str, source: str, changed_lines: set[int]) -> list[str]:
    """Map changed line numbers in `relpath` to mutmut selector globs.

    Returns function-scoped selectors when every changed line sits inside a
    top-level function or class method, or the whole module selector when
    module-level code (such as constants or class fields) changed.
    """
    mod = module_name(relpath)
    if not changed_lines:
        return []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return [f"{mod}.*"]

    scopes: list[tuple[int, int, str]] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.end_lineno:
            start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            scopes.append((start, node.end_lineno, mangle_function(node.name)))
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.end_lineno:
                    start = min([item.lineno, *(d.lineno for d in item.decorator_list)])
                    scopes.append((start, item.end_lineno, mangle_function(item.name, node.name)))

    matched: list[str] = []
    for line in sorted(changed_lines):
        enclosing = next((mangled for lo, hi, mangled in scopes if lo <= line <= hi), None)
        if enclosing is None:
            return [f"{mod}.*"]
        selector = f"{mod}.{enclosing}__mutmut_*"
        if selector not in matched:
            matched.append(selector)
    return matched


def _git(args: Sequence[str], root: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    return result.stdout if result.returncode == 0 else None


def changed_hotspots(
    hotspots: Sequence[str],
    *,
    root: Path = ROOT,
    staged: bool = False,
    since: str | None = None,
) -> list[str]:
    """Return hotspot files modified in git, preserving allowlist order."""
    if since is not None:
        raw = _git(["diff", "--name-only", since, "--", *hotspots], root)
    elif staged:
        raw = _git(["diff", "--cached", "--name-only", "--", *hotspots], root)
    else:
        # Both unstaged and staged changes against HEAD (falling back to working tree).
        raw = _git(["diff", "--name-only", "HEAD", "--", *hotspots], root)
        if raw is None:
            raw = _git(["diff", "--name-only", "--", *hotspots], root)
    if not raw:
        return []
    found = {line.strip() for line in raw.splitlines() if line.strip()}
    return [path for path in hotspots if path in found and (root / path).is_file()]


def selectors_for_changed(
    files: Sequence[str],
    *,
    root: Path = ROOT,
    staged: bool = False,
    since: str | None = None,
) -> dict[str, list[str]]:
    """Return `{relpath: [mutmut selectors]}` for changed hotspot files."""
    by_file: dict[str, list[str]] = {}
    for relpath in files:
        if since is not None:
            diff_args = ["diff", "-U0", since, "--", relpath]
        elif staged:
            diff_args = ["diff", "--cached", "-U0", "--", relpath]
        else:
            diff_args = ["diff", "-U0", "HEAD", "--", relpath]
        diff_text = _git(diff_args, root)
        if not diff_text:
            by_file[relpath] = [f"{module_name(relpath)}.*"]
            continue
        lines = parse_hunk_lines(diff_text)
        source = (root / relpath).read_text(encoding="utf-8")
        selectors = selectors_for_lines(relpath, source, lines)
        by_file[relpath] = selectors or [f"{module_name(relpath)}.*"]
    return by_file


def _extract_functions(mutated_source: str) -> dict[str, list[str]]:
    """Index generated mutmut functions by their mangled name."""
    tree = ast.parse(mutated_source)
    raw_lines = mutated_source.splitlines()
    functions: dict[str, list[str]] = {}

    def record(node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        if node.end_lineno is None:
            return
        start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
        chunk = [
            line.removesuffix(_GENERATED_MARK) for line in raw_lines[start - 1 : node.end_lineno]
        ]
        functions[node.name] = chunk

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            record(node)
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    record(item)
    return functions


def format_mutant_diff(mutant_key: str, functions: dict[str, list[str]]) -> str:
    """Return a compact one-line/multi-line diff between `__mutmut_orig` and `mutant_key`."""
    short = mutant_key.rsplit(".", 1)[-1]
    base = short.partition("__mutmut_")[0]
    orig = functions.get(f"{base}__mutmut_orig")
    mutated = functions.get(short)
    if orig is None or mutated is None:
        return f"  {short} (diff unavailable)"
    # Normalize the def line so the rename from __mutmut_orig to __mutmut_N is hidden.
    orig_norm = [line.replace(f"{base}__mutmut_orig", base, 1) for line in orig]
    mut_norm = [line.replace(short, base, 1) for line in mutated]
    changes = [
        line
        for line in difflib.unified_diff(orig_norm, mut_norm, lineterm="", n=0)
        if (line.startswith(("+", "-")) and not line.startswith(("+++", "---")))
    ]
    if not changes:
        return f"  {short}"
    minus = " | ".join(line[1:].strip() for line in changes if line.startswith("-"))
    plus = " | ".join(line[1:].strip() for line in changes if line.startswith("+"))
    display = short.removeprefix("x_").removeprefix(f"x{CLASS_SEP}").replace(CLASS_SEP, ".")
    return f"  {display}: {minus}  ==>  {plus}"


def summarize_file(
    relpath: str,
    selectors: Sequence[str],
    *,
    root: Path = ROOT,
) -> FileSummary:
    """Read mutmut's `.meta` file for `relpath` filtered to `selectors`."""
    meta_path = root / "mutants" / f"{relpath}.meta"
    if not meta_path.is_file():
        return FileSummary(relpath, 0, [], [], 0, 0)
    data = json.loads(meta_path.read_text(encoding="utf-8"))
    codes: dict[str, int | None] = data.get("exit_code_by_key", {})
    killed = timeout = other = 0
    survived: list[str] = []
    no_tests: list[str] = []
    for key, code in sorted(codes.items()):
        if not any(fnmatch.fnmatchcase(key, pattern) for pattern in selectors):
            continue
        status = _EXIT_STATUS.get(code, "suspicious")
        if status == "not checked":
            continue
        if status == "killed":
            killed += 1
        elif status == "survived":
            survived.append(key)
        elif status == "no tests":
            no_tests.append(key)
        elif status == "timeout":
            timeout += 1
        else:
            other += 1
    return FileSummary(relpath, killed, survived, no_tests, timeout, other)


def _normalize_target(arg: str, hotspots: Sequence[str], root: Path) -> str:
    path = Path(arg)
    rel = str(path.relative_to(root)) if path.is_absolute() else str(path)
    if rel not in hotspots:
        raise SystemExit(f"{rel} is not in [tool.mutmut].only_mutate in pyproject.toml")
    return rel


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run diff-scoped or full mutation testing on tubeplay hotspot files."
    )
    parser.add_argument(
        "files",
        nargs="*",
        help="Specific hotspot files to mutate (defaults to git-changed hotspots).",
    )
    parser.add_argument(
        "--all", action="store_true", help="Mutate every hotspot in pyproject.toml."
    )
    parser.add_argument("--staged", action="store_true", help="Inspect only staged git changes.")
    parser.add_argument("--since", metavar="REF", help="Inspect changes relative to a git ref.")
    parser.add_argument(
        "--list-changed",
        action="store_true",
        help="Print modified hotspot files and exit without running mutmut.",
    )
    parser.add_argument(
        "--max-children",
        type=int,
        help="Pass through to `mutmut run --max-children`.",
    )
    parser.add_argument(
        "--fail-on-survivors",
        action="store_true",
        help="Exit with status 1 if any targeted mutants survive or have no tests.",
    )
    args = parser.parse_args(argv)

    hotspots = load_hotspots(ROOT)
    if args.list_changed:
        for path in changed_hotspots(hotspots, root=ROOT, staged=args.staged, since=args.since):
            print(path)
        return 0

    if args.all:
        targets = {path: [f"{module_name(path)}.*"] for path in hotspots}
    elif args.files:
        chosen = [_normalize_target(item, hotspots, ROOT) for item in args.files]
        targets = {path: [f"{module_name(path)}.*"] for path in chosen}
    else:
        changed = changed_hotspots(hotspots, root=ROOT, staged=args.staged, since=args.since)
        if not changed:
            print("No mutation-testing hotspot files changed.")
            return 0
        targets = selectors_for_changed(changed, root=ROOT, staged=args.staged, since=args.since)

    selectors = [selector for group in targets.values() for selector in group]
    print(f"Mutating {len(targets)} hotspot file(s) ({len(selectors)} selector(s)):")
    for relpath, group in targets.items():
        print(f"  {relpath}: {', '.join(group)}")

    command = [sys.executable, "-m", "mutmut", "run"]
    if args.max_children is not None:
        command += ["--max-children", str(args.max_children)]
    command += selectors
    result = subprocess.run(command, cwd=ROOT, check=False)
    if result.returncode not in (0, 2):
        return result.returncode

    print("\nMutation summary:")
    total_survived = 0
    total_no_tests = 0
    for relpath, group in targets.items():
        summary = summarize_file(relpath, group, root=ROOT)
        total_survived += len(summary.survived)
        total_no_tests += len(summary.no_tests)
        print(
            f"  {relpath:32s} {summary.score:5.1f}%  "
            f"(killed={summary.killed}, survived={len(summary.survived)}, "
            f"no_tests={len(summary.no_tests)}, timeout={summary.timeout})"
        )
        if summary.survived:
            mutated_path = ROOT / "mutants" / relpath
            functions = (
                _extract_functions(mutated_path.read_text(encoding="utf-8"))
                if mutated_path.is_file()
                else {}
            )
            for key in summary.survived:
                print(format_mutant_diff(key, functions))
        if summary.no_tests:
            untested = sorted(
                {
                    key.rsplit(".", 1)[-1]
                    .partition("__mutmut_")[0]
                    .removeprefix("x_")
                    .removeprefix(f"x{CLASS_SEP}")
                    .replace(CLASS_SEP, ".")
                    for key in summary.no_tests
                }
            )
            print(f"  [no tests] {', '.join(untested)}")

    if args.fail_on_survivors and (total_survived or total_no_tests):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
