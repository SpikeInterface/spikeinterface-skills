---
name: pr-ab-check
description: A/B check of any SpikeInterface pull request that claims a performance or numerical change (speedups, memory reductions, parallelization, refactors that must not change results, fixes that should) against its base on main, on your local data or cached synthetic data. Finds the affected code automatically from the PR (changed functions, the branch guarding them, and the public entry points such as API functions, SortingAnalyzer methods, extensions, preprocessors, sortingcomponents methods), picks a case template, verifies with coverage that the case actually executes the changed lines, runs both sides in git worktrees, and ends with a concise markdown PR comment that confirms or denies the claim with a performance table against main and system details. Use when the user asks to "check a PR gives the same results", "compare main vs PR", "is this PR faster/slower", "verify the claim", "benchmark PR #NNNN", "performance regression", "A/B test this change", or shares a SpikeInterface PR link and wants it verified on data. Also works for any two refs/SHAs of spikeinterface.
---

# SpikeInterface PR A/B check

`SKILL` below means this skill's base directory, which holds the scripts. Run python in the environment that has spikeinterface installed: if `SI_VENV` is set, prefix commands with `source $SI_VENV/bin/activate &&`. `ab.py` and `scope.py` find the spikeinterface clone at `$SI_REPOS_PATH/spikeinterface` (or `--repo`); if neither is set, ask the user where their clone is. `OUT` means `${SI_WORK_PATH:-$SI_REPOS_PATH/skills-report}/ab-reports/prN`: it's persistent, unlike the session scratchpad, so reports and comments survive the session. The worktrees inside it (`OUT/wt_*`) are removed at the end.

Data comes from the `AB_*` environment variables (see **Datasets**). If `AB_DATA_NOTES` is set, read that file before picking data: it describes the user's local datasets.

## 1. Scope: what does the PR touch?

```bash
python SKILL/scope.py --pr N
gh pr view N -R SpikeInterface/spikeinterface      # body: claims, the numbers to reproduce, the author's setup
```

`scope.py` lists:
- **Changed symbols** (non-test), tagged with their area (`preprocessing`, `postprocessing`, `sortingcomponents`, `metrics`, `core`, ...).
- **`guarded by: if ...`**: the condition that must hold for the changed lines to run. The case has to satisfy it. Example: #4871 only changes the `optimizer == 'minimize_with_log_penality'` path. That is the default for the `monopolar_triangulation` peak localizer (and DREDge), but **not** for `unit_locations`, which defaults to `least_square`.
- **Call chain to entry points**: follows callers until it reaches a public name:
  - `public f` (exported from a package `__init__`)
  - `method Cls.m()` (a public method of an exported class, e.g. `SortingAnalyzer.merge_units()`, reached through private helpers)
  - `extension_name='…'`, `function phase_shift()`, or `name='…'` (a sortingcomponents method). For these it also lists string references (`by string:`), which is how presets such as the `motion.py` DREDge presets select them.

  Entry points are listed first, and each depth is capped at `--max-lines` (default 20), because core helpers have hundreds of callers. A changed public function is itself an entry point, but its callers are still listed, because authors usually time a higher-level call.
- **Changed tests**: read them, because they show how the author exercises the change.

From the scope and the PR body, decide:
- **The claim:** faster, less memory, a fix that should change outputs, or a refactor that must not change them. This sets the verdict criteria.
- **The entry point to time.** Prefer the one the author benchmarked: for #4871 the DREDge `localize_peaks` rather than `unit_locations`, for #4848 the full `SortingAnalyzer.merge_units()` rather than `apply_merges_to_sorting`. If there are several entry points and the user didn't say which, pick the one the claim is about and mention the others.
- **Params and variants:** whatever reaches the guarded branch. Reproduce the author's configurations: chunk sizes for block-wise changes (#4904: 1 s and 10 s), and new parameters as variants (#4810: `n_jobs=1` and `n_jobs=2`). Check both "the new option helps" and "the default didn't regress".

## 2. Write the case from a template

Copy the template for the area to `OUT/case.py` and edit only the marked lines (`# edit:`).

| area / entry point | template | default data |
|---|---|---|
| `preprocessing` (any `function xxx()`) | `cases/preprocessing.py`: edit `pipeline()` | `AB_NP1` (NP1 SpikeGLX), else synthetic NP1-like; 60 s slice |
| `sortingcomponents` peak localization / detection | `cases/peak_localization.py`: edit `METHOD`, `METHOD_KWARGS` (for detection, time `detect_peaks` instead) | same, 120 s slice |
| `postprocessing` / `metrics` (`extension_name=`) | `cases/extension.py`: edit `EXTENSIONS`, `PARENTS` | `AB_ANALYZER`, else synthetic NP1-like analyzer (120 s, 200 units) |
| any public call: `core` tools, `comparison`, `curation`, `SortingAnalyzer` methods, `extractors`, ... | `cases/api.py`: edit `VARIANTS`, `setup`, `target`, `call`, `outputs` (default: #4810 `compare_two_sorters`) | `AB_SORTING_PAIR`, else a synthetic pair; or an analyzer |

The contract is the same for every case:
- `setup()` is untimed and returns the state.
- `run(state)` is timed and returns `{name: np.ndarray}` to diff, plus optional 0-d `metric_*` values that are reported but not diffed (e.g. the tracemalloc peak in `preprocessing.py`).
- **Describe the experiment.** Define `DESCRIPTION = "..."` (or `describe(state)` when numbers depend on the data, e.g. peak count) in the case. `ab.py` puts it under the table as "Timed `run()` and setup:". Say exactly what `run()` times and what it does not: entry point and params, data (dataset, duration, channels, dtype, number of spikes/peaks/units), what `setup()` did untimed, `n_jobs`/chunk size, inner repeats and warm-ups, and the process-level `--repeats`. The `run()` wall-time row is everything inside `run()` (all variants, warm-ups and extra saves, not only the claimed call), and peak PSS also includes `setup()`; say so when they differ from the claim, and rely on the `metric_*` rows for the claim.
- **Memory layout: test only the Neuropixels-like one.** Traces returned by filter steps are column-major (Fortran order, each channel contiguous in time), as the author of #4854 benchmarks them. When a case wraps traces in a `NumpyRecording`, use `np.asfortranarray(...)`, and don't add a C-order variant: it isn't a common use case and only adds rows to the comment. Likewise keep the default dtype chain (int16 in, int16 out) as the main variant, and add float32 only when the PR claims to handle it.
- Cases import `_data.py`. In smoke mode (`AB_SMOKE=1`) they must use tiny data and `n_jobs=1`.
- Return a sorting as `to_spike_vector()`.
- **Sub-second or JIT-compiled calls** (numba, torch): time them inside `run` with a warm-up and inner repeats, reported as `metric_<label>_s`, as `api.py` does. Process-level `--repeats` alone would mostly time imports and compilation.
- **Old PR bases vs newer data formats:** a base many commits old may not read current analyzers. Load inputs from version-independent caches built by the installed spikeinterface, as `_data.cached_sorting` does (`.npz` via `python -I`), `_data.cached` does (binary recording), and `_data.cached_analyzer(path)` does (a `binary_folder` copy of an analyzer with all saved extensions). Zarr analyzers saved by recent versions **often can't be opened by older bases** (e.g. pickled object arrays under zarr v3), so for extension and analyzer-method PRs load `si.load_sorting_analyzer(cached_analyzer(path), load_extensions=False)`, plus `set_temporary_recording(load_analyzer(path).recording)` if the extension needs traces.
- If the PR adds a new argument, gate it (`inspect.signature`) so the same case runs on base.

## 3. Verify the case hits the change (always, before benchmarking)

```bash
python SKILL/ab.py --pr N --case OUT/case.py --out OUT --check-hits
```

This runs the case once on the PR side in smoke mode, under coverage, and prints `hit/total` changed lines in function bodies per file. If it hits none it exits 1, and you fix the method or params using the `guarded by:` line. If it misses some lines, check them: missing an error branch is fine, missing the main path is not. Smoke data is synthetic or tiny, so data-dependent branches (collisions, chunk edges) may still be missed. Say so if they are.

## 4. Run the A/B

```bash
python SKILL/ab.py --pr N --case OUT/case.py --out OUT --repeats 3     # in background if > ~2 min
```

- `--base merge-base` (the default) is the commit the PR branched from, so unrelated changes on main are excluded. Use `--base main` only on request. `--refs A B` compares any two refs.
- `--repeats`: use 3 or more when the claimed speedup is under about 1.3x. Use 1 for runs over 5 minutes or for a pure equivalence check.
- `--rtol/--atol` default to 1e-5/1e-6 for floats. Integers, bools and structured arrays are compared exactly.

## 5. Drill down on diffs

Don't stop at "DIFF". The report lists the first mismatching indices. For per-spike data, map index → `spike_vector[i]` (unit, sample) and plot that unit's templates. Look for a shared cause: collisions, chunk or segment edges, a particular channel or unit. Scatter base against PR (`np.load(OUT/"base_0/result.npz")`) to tell a systematic shift from outliers. A float diff just above tolerance in a refactor can be a legitimate change of summation order; say so and quote the max abs diff rather than calling it a bug.

## 6. Finish with the PR comment

`ab.py` writes `OUT/report.md` (everything, including the per-array diff) and `OUT/pr_comment.md` (the comment draft). The draft already contains:
- a performance table against `main` (the PR's base on main, plus how many commits behind current main it is), with medians and % change; changes of 5% or more are bold
- one line on output equivalence
- system details (CPU, cores, RAM, OS, Python, library versions) in a collapsed `<details>` block

Replace the `<!-- VERDICT -->` line with **1-3 sentences**:
1. **Verdict on the claim**, with numbers: "Confirmed: ~37% faster with `n_jobs=2` (claimed 35%), outputs identical" / "Partly: memory drops as claimed, but 10 s chunks are 25% slower" / "Not reproduced: ...".
2. **A short comment on the change itself** (design, risk, a suggestion), only if there's something worth saying: e.g. "the default `n_jobs=1` is unchanged (+3%, within noise)", "the old path is still used for censored merges, which this case didn't cover", "consider making the block size a parameter".

Keep it concise, because it's a PR comment, not the report. Mention what the case did *not* cover (missed lines from `--check-hits`, a different entry point than the author's) in one clause. At the end, print the full final `pr_comment.md` in the reply (verbatim, so it can be copied) and give the paths of `pr_comment.md` and `report.md`. Post it (`gh pr comment N -R SpikeInterface/spikeinterface -F OUT/pr_comment.md`) only after they approve.

## Datasets

All optional. Without them the cases use synthetic data from `generate_ground_truth_recording` / `generate_sorting`, cached on first use so both sides read identical inputs. Synthetic data is fine for equivalence checks and for most speed claims, but say "synthetic" in the verdict, and prefer real data for claims that depend on data statistics (collisions, drift, noise).

- `AB_CACHE`: binary caches of recordings, analyzers and sortings (default `~/.cache/spikeinterface-ab`). Caching a long recording costs its full binary size, and `cached()` refuses when there isn't enough room.
- `AB_NP1`: a SpikeGLX folder of a Neuropixels 1.0 recording. `_data.np1_slice(s)` caches slices, with probe and `inter_sample_shift` attached. Use it for preprocessing, peaks and IO. Synthetic fallback: 384 ch, 30 kHz, int16, 200 units, approximate NP1 `inter_sample_shift`.
- `AB_ANALYZER`: the default analyzer for extension and analyzer-method cases. `_data.load_analyzer(path)` loads any analyzer with its recording replaced by a binary cache in `AB_CACHE`. Synthetic fallback: an in-memory analyzer of the 120 s synthetic recording, built separately by each side.
- `AB_ANALYZERS_ROOT`: the folder holding local analyzers. Cache names are relative to it, and `cases/cache_analyzers.py` pre-caches every analyzer under it, so check `ls $AB_CACHE` before choosing one.
- `AB_SORTING_PAIR`: two analyzer paths separated by `:`, the same session sorted by two sorters. `_data.sorting_pair()` gives the two sortings. Use them for comparison, merge, curation and sorting-tools PRs. Synthetic fallback: 300 units over 30 min, plus a copy with 50 split units and 50 shifted duplicates. For `merge_units`-style PRs load an analyzer with `si.load_sorting_analyzer(path)` (copy it to memory with `.copy()` first if the PR mutates it).
- `AB_DATA_NOTES`: a markdown file describing the local datasets (sizes, which are cached, which to prefer). Read it when set.

## Pitfalls

- **Timing drift:** runs alternate base and PR. Never compare times across sessions or days, because a nearly full disk slowed runs about 2x. Check `df -h` if times look off.
- **Shared caches:** only raw binary is shared. Never reuse extensions computed by one side on the other.
- **Wrong code under test:** the runner asserts that `spikeinterface` is imported from the worktree, so it can't silently test the editable install.
- **Memory:** `peak PSS` is for the whole process tree, sampled every 0.2 s; treat differences under about 5% as noise. For per-call memory claims, use a `metric_` tracemalloc value, which is what PR authors usually report.
- **Dependencies:** worktrees share the active environment. If the PR bumps a dependency or adds a new one, install it and say so.

## Rules

- Never commit or push. Worktrees live in `OUT/wt_*`. When done, offer `git -C $SI_REPOS_PATH/spikeinterface worktree remove OUT/wt_base` (and `wt_pr`), plus `git branch -D ab-pr-N`.
- Post `pr_comment.md` with `gh pr comment` only after the user approves the text.
