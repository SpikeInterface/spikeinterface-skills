"""A/B a SpikeInterface PR against its base: same case script, two worktrees, compare outputs + time + memory.

Case file contract (see SKILL.md):
    def setup() -> state            # untimed: load data, cache to binary, etc.
    def run(state) -> dict          # timed: return {name: np.ndarray} to compare

Usage:
    python ab.py --pr 4853 --case case.py --out OUT [--base merge-base|main|<ref>] [--repeats 1]
    python ab.py --refs <refA> <refB> --case case.py --out OUT     # any two refs/SHAs
"""

import argparse
import ast
import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

# the spikeinterface clone: --repo, else $SI_REPOS_PATH/spikeinterface
DEFAULT_REPO = Path(os.environ["SI_REPOS_PATH"]) / "spikeinterface" if os.environ.get("SI_REPOS_PATH") else None


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def si_remote(repo):
    """Name of the remote pointing at SpikeInterface/spikeinterface (`upstream` in a fork, often `origin` in a clone)."""
    for line in git(repo, "remote", "-v").splitlines():
        name, url = line.split()[:2]
        if re.search(r"[:/]SpikeInterface/spikeinterface(\.git)?$", url, re.I):
            return name
    sys.exit(f"no remote for SpikeInterface/spikeinterface in {repo}: "
             f"git -C {repo} remote add upstream https://github.com/SpikeInterface/spikeinterface.git")


def resolve_refs(args):
    repo = args.repo
    remote = si_remote(repo)
    if args.refs:
        a, b = args.refs
        git(repo, "fetch", "-q", remote)
        return {"base": git(repo, "rev-parse", a), "pr": git(repo, "rev-parse", b)}
    git(repo, "fetch", "-q", remote, "main", f"pull/{args.pr}/head:ab-pr-{args.pr}", "--force")
    pr = git(repo, "rev-parse", f"ab-pr-{args.pr}")
    if args.base == "merge-base":
        # the PR's own base: main may have moved and would mix unrelated changes into the diff
        base = git(repo, "merge-base", f"{remote}/main", pr)
    elif args.base == "main":
        base = git(repo, "rev-parse", f"{remote}/main")
    else:
        base = git(repo, "rev-parse", args.base)
    return {"base": base, "pr": pr}


def ensure_worktree(repo, path, sha):
    if path.exists():
        git(path, "checkout", "-q", "--detach", sha)
    else:
        git(repo, "worktree", "add", "-q", "--detach", str(path), sha)


def tree_rss(proc):
    import psutil

    try:
        p = psutil.Process(proc.pid)
        # PSS, not RSS: forked workers share pages, summing RSS would double-count them
        return sum(c.memory_full_info().pss for c in [p, *p.children(recursive=True)])
    except psutil.Error:
        return 0


def run_one(label, wt, args, out):
    env = {**os.environ, "PYTHONPATH": str(wt / "src")}
    cmd = [args.python, __file__, "--_run", "--case", str(args.case), "--out", str(out), "--_wt", str(wt)]
    proc = subprocess.Popen(cmd, env=env)
    peak = [0]

    def sample():  # whole process tree: n_jobs workers are separate processes
        while proc.poll() is None:
            peak[0] = max(peak[0], tree_rss(proc))
            time.sleep(0.2)

    t = threading.Thread(target=sample, daemon=True)
    t.start()
    proc.wait()
    t.join()
    if proc.returncode:
        sys.exit(f"[{label}] case failed (exit {proc.returncode})")
    timing = json.loads((out / "timing.json").read_text())
    timing["peak_pss_gb"] = peak[0] / 1e9
    (out / "timing.json").write_text(json.dumps(timing))
    print(f"[{label}] run {timing['run_s']:.2f} s, setup {timing['setup_s']:.2f} s, peak {timing['peak_pss_gb']:.2f} GB")
    return timing


def check_hits(args, shas, wt):
    """Run the case once (AB_SMOKE=1) under coverage on the PR side; fail if it never executes the changed lines."""
    import coverage

    from scope import changed_lines

    lines = {p: v for p, v in changed_lines(args.repo, shas["base"], shas["pr"]).items() if "/tests/" not in p}
    data = args.out / ".coverage_hits"
    env = {**os.environ, "PYTHONPATH": str(wt / "src"), "AB_SMOKE": "1"}
    # shortcut: worker processes are not traced, so smoke mode must use n_jobs=1; add --concurrency if a case can't
    cmd = [args.python, "-m", "coverage", "run", f"--data-file={data}", f"--include={wt / 'src'}/*",
           __file__, "--_run", "--case", str(args.case), "--out", str(args.out / "hits"), "--_wt", str(wt)]
    if subprocess.run(cmd, env=env).returncode:
        sys.exit("case failed in smoke mode (traceback above): fix the case first")
    cov = coverage.Coverage(data_file=str(data))
    cov.load()
    total_hit = 0
    print("\nChanged executable lines hit by the case (PR side, smoke run):")
    for path, nums in lines.items():
        _, stmts, _, missing, _ = cov.analysis2(str(wt / path))
        # only lines inside function bodies: module-level and `def` lines run on import, so they'd always "hit"
        tree = ast.parse((wt / path).read_text())
        body = {n for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
                for n in range(f.body[0].lineno, f.end_lineno + 1)}
        exe = sorted(set(nums) & set(stmts) & body)
        hit = [n for n in exe if n not in set(missing)]
        total_hit += len(hit)
        miss = [n for n in exe if n in set(missing)]
        print(f"  {path}: {len(hit)}/{len(exe)}" + (f"  missed lines {miss[:15]}" if miss else ""))
    if not total_hit:
        sys.exit("case never executes the changed code: fix the case (method/params/guard) before benchmarking")


def runner(args):
    import spikeinterface

    wt = Path(args._wt).resolve()
    # self-check: PYTHONPATH must beat the editable install, or we'd test the wrong code
    assert Path(spikeinterface.__file__).resolve().is_relative_to(wt), f"imported {spikeinterface.__file__}, expected {wt}"
    sys.path.append(str(Path(__file__).parent / "cases"))  # cases copied elsewhere still `from _data import ...`
    spec = importlib.util.spec_from_file_location("ab_case", args.case)
    case = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(case)
    t0 = time.perf_counter()
    state = case.setup() if hasattr(case, "setup") else None
    t1 = time.perf_counter()
    result = case.run(state)
    t2 = time.perf_counter()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    # object arrays (e.g. pandas Series of str unit ids) can't be loaded without pickle: store them as str
    arrays = {k: np.asarray(v) for k, v in result.items()}
    np.savez(out / "result.npz", **{k: a.astype(str) if a.dtype == object else a for k, a in arrays.items()})
    # experiment details for the PR comment: `describe(state)` (data-dependent numbers) or a module-level DESCRIPTION
    desc = case.describe(state) if hasattr(case, "describe") else getattr(case, "DESCRIPTION", "")
    (out / "timing.json").write_text(json.dumps({"setup_s": t1 - t0, "run_s": t2 - t1, "description": desc}))


def compare(a, b, rtol, atol, top=5):
    rows = []
    for k in sorted(set(a) | set(b)):
        if k not in a or k not in b:
            rows.append(f"| `{k}` | missing in {'base' if k not in a else 'pr'} | | | |")
            continue
        x, y = a[k], b[k]
        if x.shape != y.shape or x.dtype.names != y.dtype.names:
            rows.append(f"| `{k}` | shape/dtype {x.shape} {x.dtype} vs {y.shape} {y.dtype} | | | |")
            continue
        if x.dtype.names:  # structured (e.g. spike vector): compare field by field, exact
            bad = np.zeros(x.shape, bool)
            for f in x.dtype.names:
                bad |= x[f] != y[f]
            maxdiff = ""
        elif np.issubdtype(x.dtype, np.number) and not np.issubdtype(x.dtype, np.integer):
            bad = ~np.isclose(x, y, rtol=rtol, atol=atol, equal_nan=True)
            d = np.abs(x.astype("float64") - y.astype("float64"))
            maxdiff = f"{np.nanmax(d):.3g}" if d.size else "0"
        else:
            bad = x != y
            maxdiff = ""
        n = int(bad.sum())
        idx = np.argwhere(bad)[:top].tolist() if n else []
        status = "equal" if n == 0 else "**DIFF**"
        rows.append(f"| `{k}` | {status} | {n}/{bad.size} ({100 * n / max(bad.size, 1):.3g}%) | {maxdiff} | {idx} |")
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pr", type=int)
    ap.add_argument("--refs", nargs=2, metavar=("BASE", "PR"))
    ap.add_argument("--base", default="merge-base")
    ap.add_argument("--case", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--repo", type=Path, default=DEFAULT_REPO, required=DEFAULT_REPO is None,
                    help="spikeinterface clone (default: $SI_REPOS_PATH/spikeinterface)")
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--rtol", type=float, default=1e-5)
    ap.add_argument("--atol", type=float, default=1e-6)
    ap.add_argument("--check-hits", action="store_true", help="only verify the case runs the changed lines, then exit")
    ap.add_argument("--_run", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--_wt", help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args._run:
        return runner(args)
    if not (args.pr or args.refs):
        ap.error("give --pr or --refs")
    args.case = args.case.resolve()
    args.out = args.out.resolve()

    shas = resolve_refs(args)
    wts = {k: args.out / f"wt_{k}" for k in shas}
    for k in shas:
        ensure_worktree(args.repo, wts[k], shas[k])

    if args.check_hits:
        return check_hits(args, shas, wts["pr"])

    timings = {"base": [], "pr": []}
    for i in range(args.repeats):  # alternate base/pr so disk/thermal drift hits both equally
        for k in ("base", "pr"):
            timings[k].append(run_one(k, wts[k], args, args.out / f"{k}_{i}"))

    res = {k: [dict(np.load(args.out / f"{k}_{i}/result.npz")) for i in range(args.repeats)] for k in ("base", "pr")}
    a, b = res["base"][0], res["pr"][0]
    med = {k: {m: float(np.median([t[m] for t in v])) for m in ("run_s", "peak_pss_gb")} for k, v in timings.items()}
    rows = [
        perf_row("`run()` wall time, whole timed call (s)", med["base"]["run_s"], med["pr"]["run_s"]),
        perf_row("peak memory, PSS of process tree (GB)", med["base"]["peak_pss_gb"], med["pr"]["peak_pss_gb"]),
    ]
    # `metric_*` scalars (timings per variant, tracemalloc peaks) are measurements: tabulate, don't diff.
    # Union of both sides: a PR adding a param (e.g. n_jobs=2) has metrics base can't produce.
    for k in sorted({k for r in (a, b) for k in r if k.startswith("metric_")}):
        vals = [float(np.median([r[k] for r in res[side]])) if k in res[side][0] else None for side in ("base", "pr")]
        name = k[7:]
        rows.append(perf_row(f"`{name[:-2]}`, time (s)" if name.endswith("_s") else f"`{name}`", *vals))
    a = {k: v for k, v in a.items() if not k.startswith("metric_")}
    b = {k: v for k, v in b.items() if not k.startswith("metric_")}
    diff_rows = compare(a, b, args.rtol, args.atol)
    n_diff = sum("equal |" not in r for r in diff_rows)
    outputs_line = (
        f"Outputs identical to `main` for all {len(diff_rows)} compared arrays (floats within rtol={args.rtol:g}, atol={args.atol:g})."
        if not n_diff
        else f"**{n_diff} of {len(diff_rows)} compared arrays differ from `main`** (floats: rtol={args.rtol:g}, atol={args.atol:g})."
    )
    ref = f"PR #{args.pr}" if args.pr else f"`{args.refs[1]}`"
    desc = json.loads((args.out / "pr_0/timing.json").read_text()).get("description", "")
    if not desc:
        print("WARNING: the case defines no DESCRIPTION/describe(state): the comment will lack experiment details")
    perf = [
        f"**A/B vs `main`**: {ref} head `{shas['pr'][:10]}` vs its base on main `{shas['base'][:10]}`, "
        f"{args.repeats} alternating run(s) per side, values are medians"
        + (f" (the base is {behind} commits behind current main)." if (behind := commits_behind(args.repo, shas['base'])) else "."),
        "",
        "| | `main` | this PR | change |",
        "|---|---:|---:|---:|",
        *rows,
        "",
        f"**Timed `run()` and setup:** {desc}" if desc else "**Timed `run()`:** <!-- DESCRIBE: what the case runs, data, params, repeats -->",
        "",
        outputs_line,
        "",
        "<details><summary>System</summary>",
        "",
        *system_info(args.python),
        "",
        "</details>",
    ]
    comment = ["<!-- VERDICT: 1-3 sentences, claim confirmed / partly / not, plus a short comment on the change -->", "", *perf]
    (args.out / "pr_comment.md").write_text("\n".join(comment) + "\n")
    report = [f"# A/B: {ref}", "", f"Case `{args.case.name}`.", "", *perf, "", "## Output diff", "",
              "| key | status | mismatched | max abs diff | first indices |", "|---|---|---|---|---|", *diff_rows]
    (args.out / "report.md").write_text("\n".join(report) + "\n")
    print("\n".join(report))
    print(f"\nwrote {args.out / 'report.md'} and {args.out / 'pr_comment.md'}")


def commits_behind(repo, sha):
    return int(git(repo, "rev-list", "--count", f"{sha}..{si_remote(repo)}/main"))


def perf_row(label, base, pr):
    fmt = lambda v: "–" if v is None else f"{v:.4g}"
    if base is None or pr is None:
        change = "new in PR" if base is None else "removed"
    else:
        pct = 100 * (pr - base) / base if base else None
        change = "–" if pct is None else f"**{pct:+.1f}%**" if abs(pct) >= 5 else f"{pct:+.1f}%"  # bold = beyond noise
    return f"| {label} | {fmt(base)} | {fmt(pr)} | {change} |"


def system_info(python):
    """Machine + library versions of the interpreter that ran the cases (not the driver's)."""
    snippet = (
        "import platform, os, importlib.metadata as m\n"
        "cpu = next((l.split(':', 1)[1].strip() for l in open('/proc/cpuinfo') if l.startswith('model name')), platform.processor())\n"
        "ram = os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES') / 2**30\n"
        "print(f'- CPU: {cpu}, {os.cpu_count()} logical cores, {ram:.0f} GiB RAM')\n"
        "print(f'- OS: {platform.platform()}, Python {platform.python_version()}')\n"
        "libs = []\n"
        "for p in ('numpy', 'scipy', 'numba', 'zarr', 'numcodecs', 'probeinterface', 'neo', 'torch'):\n"
        "    try: libs.append(f'{p} {m.version(p)}')\n"
        "    except m.PackageNotFoundError: pass\n"
        "print('- ' + ', '.join(libs))\n"
    )
    return subprocess.run([python, "-c", snippet], capture_output=True, text=True, check=True).stdout.splitlines()


if __name__ == "__main__":
    main()
