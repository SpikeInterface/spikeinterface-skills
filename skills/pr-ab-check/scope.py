"""Find what a SpikeInterface PR touches: changed symbols, the `if` guarding them, and the public entry points calling them.

Usage:
    python scope.py --pr 4904 [--out OUT] [--depth 3]

Prints a summary and, with --out, writes OUT/scope.json (changed lines per file, used by `ab.py --check-hits`).
"""

import argparse
import ast
import json
import re
import subprocess
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

from ab import DEFAULT_REPO, git, resolve_refs

ENTRY_ATTRS = ("extension_name", "name")  # AnalyzerExtension / sortingcomponents method / sorter names


def changed_lines(repo, base, pr):
    """{path: sorted new-side line numbers} for .py files under src/, from a -U0 diff."""
    out = defaultdict(set)
    path = None
    for line in git(repo, "diff", "-U0", f"{base}..{pr}", "--", "src").splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else None
        elif line.startswith("@@") and path and path.endswith(".py"):
            m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", line)
            start, n = int(m[1]), int(m[2] if m[2] is not None else 1)
            # pure deletion (n == 0): blame the line where code was removed
            out[path].update(range(start, start + n) if n else [max(start, 1)])
    return {p: sorted(v) for p, v in out.items()}


def symbol_map(tree):
    """[(start, end, qualname, node)] for every def/class, plus module-level assignments (e.g. method dicts)."""
    spans = []

    def walk(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                q = f"{prefix}{child.name}"
                spans.append((child.lineno, child.end_lineno, q, child))
                walk(child, q + ".")

    walk(tree, "")
    for stmt in tree.body:
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
            for t in targets:
                if isinstance(t, ast.Name):
                    spans.append((stmt.lineno, stmt.end_lineno, t.id, stmt))
    return spans


def enclosing(spans, line):
    inside = [s for s in spans if s[0] <= line <= s[1]]
    return min(inside, key=lambda s: s[1] - s[0]) if inside else None


def guard(node, line):
    """Source of the innermost `if` test whose body contains `line`: the condition a case must satisfy."""
    best = None
    for n in ast.walk(node):
        if isinstance(n, ast.If) and n.body[0].lineno <= line <= n.end_lineno:
            in_else = n.orelse and n.orelse[0].lineno <= line
            cond = f"not ({ast.unparse(n.test)})" if in_else else ast.unparse(n.test)
            if best is None or n.lineno > best[0]:
                best = (n.lineno, cond)
    return best[1] if best else None


def parse_at(repo, sha, path, cache={}):
    if (sha, path) not in cache:
        try:
            cache[(sha, path)] = ast.parse(git(repo, "show", f"{sha}:{path}"))
        except (subprocess.CalledProcessError, SyntaxError):
            cache[(sha, path)] = None
    return cache[(sha, path)]


def exported(repo, sha, name, cache={}):
    """True if `name` is re-exported by a package __init__ (i.e. it's public API, e.g. `si.apply_merges_to_sorting`)."""
    if (sha, name) not in cache:
        try:
            git(repo, "grep", "-q", "-w", name, sha, "--", ":(glob)src/spikeinterface/**/__init__.py")
            cache[(sha, name)] = True
        except subprocess.CalledProcessError:
            cache[(sha, name)] = False
    return cache[(sha, name)]


def public_entry(repo, sha, qualname):
    """`public f()` for an exported top-level function/class, `method Cls.m()` for a public method of an exported class."""
    parts = qualname.split(".")
    if parts[0].startswith("_") or not exported(repo, sha, parts[0]):
        return []
    if len(parts) == 1:
        return [f"public {parts[0]}"]
    if len(parts) == 2 and not parts[1].startswith("_"):
        return [f"method {qualname}()"]
    return []


def entry_names(repo, sha, path, qualname):
    """Public names for a class: `extension_name = ...`/`name = ...` in its body, or `define_function_*(source_class=X, name=...)`."""
    return class_entries(repo, sha, path, qualname) + public_entry(repo, sha, qualname)


def class_entries(repo, sha, path, qualname):
    tree = parse_at(repo, sha, path)
    cls = qualname.split(".")[0]
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == cls:
            for stmt in node.body:
                if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                    for t in stmt.targets:
                        if isinstance(t, ast.Name) and t.id in ENTRY_ATTRS:
                            names.append(f"{t.id}={stmt.value.value!r}")
        if isinstance(node, ast.Call) and getattr(node.func, "id", "").startswith("define_function"):
            kw = {k.arg: k.value for k in node.keywords}
            if getattr(kw.get("source_class"), "id", None) == cls and isinstance(kw.get("name"), ast.Constant):
                names.append(f"function {kw['name'].value}()")
    return names


def callers(repo, sha, name, only_path=None):
    """{(path, qualname)} of non-test code in src/ (or only `only_path`) referencing `name`."""
    where = [only_path] if only_path else ["src/spikeinterface", ":!*/tests/*", ":!*/benchmark/*"]
    try:
        hits = git(repo, "grep", "-n", "-w", name, sha, "--", *where)
    except subprocess.CalledProcessError:  # no match
        return set()
    found = set()
    for h in hits.splitlines():
        _, path, line, text = h.split(":", 3)
        if re.match(rf"\s*(def|class)\s+{re.escape(name)}\b", text) or "import" in text:
            continue
        tree = parse_at(repo, sha, path)
        enc = tree and enclosing(symbol_map(tree), int(line))
        if enc and enc[2].split(".")[-1] != name:
            found.add((path, enc[2]))
    return found


def print_string_refs(repo, sha, entry, indent):
    """Methods chosen by string (`method="monopolar_triangulation"` in motion presets) are invisible to name grep."""
    if not entry.startswith("name="):
        return
    try:
        hits = git(repo, "grep", "-n", "-F", entry[5:].replace("'", '"'), sha, "--", "src/spikeinterface", ":!*/tests/*")
    except subprocess.CalledProcessError:
        return
    for h in hits.splitlines():
        _, path, line, text = h.split(":", 3)
        if not re.match(r"\s*name\s*=", text):
            print(f"{indent}<- by string: {path}:{line}  {text.strip()[:100]}")


def area(path):
    parts = Path(path).parts  # src/spikeinterface/<area>/...
    return parts[2] if len(parts) > 3 else "core"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pr", type=int, required=True)
    ap.add_argument("--repo", type=Path, default=DEFAULT_REPO, required=DEFAULT_REPO is None,
                    help="spikeinterface clone (default: $SI_REPOS_PATH/spikeinterface)")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--depth", type=int, default=3)
    ap.add_argument("--max-lines", type=int, default=20, help="callers printed per depth level")
    args = ap.parse_args()
    shas = resolve_refs(SimpleNamespace(pr=args.pr, refs=None, base="merge-base", repo=args.repo))
    sha = shas["pr"]
    title = subprocess.run(
        ["gh", "pr", "view", str(args.pr), "-R", "SpikeInterface/spikeinterface", "--json", "title", "-q", ".title"],
        capture_output=True, text=True,
    ).stdout.strip()
    lines = changed_lines(args.repo, shas["base"], sha)
    src = {p: v for p, v in lines.items() if "/tests/" not in p}

    print(f"# PR #{args.pr}: {title}\nbase {shas['base'][:10]}  pr {sha[:10]}\n")
    print("## Changed (non-test)")
    changed = {}  # (path, qualname) -> set of guards
    for path, nums in src.items():
        tree = parse_at(args.repo, sha, path)
        if tree is None:
            continue
        spans = symbol_map(tree)
        for n in nums:
            enc = enclosing(spans, n)
            key = (path, enc[2] if enc else "<module>")
            g = guard(enc[3], n) if enc else None
            changed.setdefault(key, set()).update([g] if g else [])
    for (path, q), guards in sorted(changed.items()):
        print(f"- [{area(path)}] {path}::{q}")
        for g in sorted(guards):
            print(f"    guarded by: if {g}")
    tests = [p for p in lines if "/tests/" in p]
    if tests:
        print("\n## Changed tests (read them: they show how the author exercises the change)")
        print("\n".join(f"- {p}" for p in tests))

    print("\n## Call chain to entry points")
    seen = set(changed)
    # changed symbols always expand, even public ones: the author usually times a caller (`merge_units` for a sorting tool)
    frontier = list(changed)
    for depth in range(1, args.depth + 1):
        nxt, printed = [], []
        for path, q in frontier:
            if q == "<module>":
                continue
            parts = q.split(".")
            if len(parts) > 1 and parts[-1].startswith("_") and not parts[-1].startswith("__"):
                # private method: called as self._x() from its own file; grepping its class would hit everything
                name, hits = parts[-1], callers(args.repo, sha, parts[-1], only_path=path)
            else:
                # public/dunder methods are reached through their class: `get_traces`/`__init__` match everything
                name, hits = parts[0], callers(args.repo, sha, parts[0])
            for c in sorted(hits):
                if class_entries(args.repo, sha, *c):
                    c = (c[0], c[1].split(".")[0])  # one line per extension/preprocessor class, not per method
                if c in seen:
                    continue
                seen.add(c)
                entries = entry_names(args.repo, sha, *c)
                if not entries:  # stop at entry points: callers of `phase_shift()` are the whole library
                    nxt.append(c)
                printed.append((entries, f"{'  ' * depth}<- [{area(c[0])}] {c[0]}::{c[1]}  (via {name}){'  ENTRY: ' + ', '.join(entries) if entries else ''}"))
        # entries first, then cap: core helpers have hundreds of callers
        printed.sort(key=lambda e: not e[0])
        for entries, line in printed[: args.max_lines]:
            print(line)
            for e in entries:
                print_string_refs(args.repo, sha, e, "  " * (depth + 1))
        if len(printed) > args.max_lines:
            print(f"{'  ' * depth}... {len(printed) - args.max_lines} more at depth {depth} (--max-lines to show)")
        frontier = nxt
    for path, q in sorted(changed):
        entries = entry_names(args.repo, sha, path, q)
        if entries:
            print(f"  (changed symbol is itself an entry point) {q}: {', '.join(entries)}")

    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "scope.json").write_text(json.dumps({"pr": args.pr, "shas": shas, "changed_lines": src}, indent=1))
        print(f"\nwrote {args.out / 'scope.json'}")


if __name__ == "__main__":
    main()
