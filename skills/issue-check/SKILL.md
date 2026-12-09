---
name: issue-check
description: Check whether open GitHub issues in the SpikeInterface ecosystem (spikeinterface, probeinterface, spikeinterface-gui, MEArec, probeinterface_library, and other SpikeInterface org repos) still apply to current main. Takes one issue (number or URL), or a "before" date plus how many issues to triage. For each issue it reads the thread and linked PRs, reviews the relevant code on a fresh upstream/main worktree, writes and runs a minimal repro when code review can't settle it, and ends with a verdict (fixed / still present / can't tell / answered / feature exists) plus a draft GitHub comment. Use when the user asks "is #NNNN still a bug", "can we close this issue", "does this still reproduce on main", "triage old/stale issues", "go through N open issues before <date>", "clean up the issue tracker", or pastes a SpikeInterface issue link and wants to know if it's still valid.
---

# SpikeInterface issue check

The goal is a verdict on each issue that a maintainer can act on (close, ping the reporter, keep open, fix), backed by evidence. A repro that passes on main proves nothing unless it exercises the reported path, so the strongest evidence is a repro that fails on the reporter's version and passes on main.

Paths used below:
- `ROOT=$SI_REPOS_PATH`: the folder holding the user's clones of SpikeInterface repos. If it's unset, ask the user where their clones are.
- `OUT=${SI_WORK_PATH:-$SI_REPOS_PATH/skills-report}/issue-checks`: persistent, one folder per issue, `OUT/<repo>-<N>/`.
- Python: if `SI_VENV` is set, run python with `source $SI_VENV/bin/activate &&` in the same command; otherwise use the active environment.

`REPO_DIR=$ROOT/<repo>`. If that clone doesn't exist, clone it there (`gh repo clone SpikeInterface/<repo> $ROOT/<repo>`) and say so. `<remote>` is the remote pointing at SpikeInterface (`upstream` in a fork, often `origin` in a plain clone):

```bash
git -C $REPO_DIR remote -v | awk -v r="SpikeInterface/<repo>" 'tolower($2) ~ "[:/]" tolower(r) "(\\.git)?$" {print $1; exit}'
```

If nothing matches, add it with `git -C $REPO_DIR remote add upstream https://github.com/SpikeInterface/<repo>.git` and say so.

| repo (`SpikeInterface/…`) | `PYTHONPATH` inside a worktree |
|---|---|
| spikeinterface | `src` |
| probeinterface | `src` |
| spikeinterface-gui | repo root |
| MEArec | `src` |
| probeinterface_library | none (JSON probe files) |
| anything else | check its layout |

## Inputs

- **One issue:** a number or URL. The repo comes from the URL, otherwise `spikeinterface`.
- **Batch:** a "before" date and a number of issues `N` (default 5), optionally a repo. Only issues labeled `bug` are inspected, unless the user names specific issues or asks for other labels.

## 0. Fresh main worktree (once per run)

```bash
WT=$OUT/wt_<repo>_main
git -C $REPO_DIR fetch <remote> main --tags --quiet
[ -d $WT ] || git -C $REPO_DIR worktree add --detach $WT <remote>/main
git -C $WT checkout --detach <remote>/main --quiet && git -C $WT log -1 --format='%h %cs'
```

Record that SHA in every verdict. Read and run code only in worktrees: the user's clones are usually on a feature branch with work in progress, so never check out anything there.

Run code against main with `cd OUT/<repo>-<N> && PYTHONPATH=$WT/src python repro.py`. `PYTHONPATH` takes precedence over the editable installs in the venv, and every repro asserts that (see step 4). If main fails to import because it needs a package the environment lacks, install it and say so; if it needs an upgrade of an installed package, ask first, because the environment is shared with the user's other work.

## 1. Pick the issues (batch only)

```bash
gh issue list -R SpikeInterface/<repo> --state open --label bug --search "created:<DATE sort:created-desc" \
  --limit $((2*N)) --json number,title,createdAt,labels
```

Go newest first from the date backwards, and take the first `N`. Skip only meta issues (roadmaps, TODO lists, release planning, tracking issues) and list what you skipped. The `bug` label filter is deliberate: unlabeled or `question` issues are not triaged in a batch (a single issue the user names is always checked, whatever its label). Drop `--label bug` only if the user asks for other issues.

Do step 0 once, then spawn one general-purpose subagent per issue, in parallel (at most ~5 at a time). Give each the issue, the repo, `WT`, `REPO_DIR`, its `OUT/<repo>-<N>/` folder and the path of this file, and tell it to follow steps 2 to 5, write `verdict.md` and `comment.md`, return the verdict line, and not post anything to GitHub. The subagents share the worktree read-only; creating old-tag worktrees is the only git write they do, so give each a distinct path (`OUT/wt_<repo>_<tag>`) and tell them to reuse it if it already exists.

## 2. Read the issue

```bash
gh issue view N -R SpikeInterface/<repo> --comments
gh api repos/SpikeInterface/<repo>/issues/N/timeline --paginate --jq '.[] | select(.event=="cross-referenced" and .source.issue.pull_request != null) | "#\(.source.issue.number) \(.source.issue.state) merged=\(.source.issue.pull_request.merged_at // "no") \(.source.issue.repository.full_name) \(.source.issue.title)"'
```

Extract what is claimed (traceback, wrong value, missing feature), the code the reporter ran, the data format, and the version. When no version is given, use the last tag before the issue date:

```bash
git -C $REPO_DIR for-each-ref --sort=creatordate --format='%(creatordate:short) %(refname:short)' refs/tags | awk '$1 < "<issue date>"' | tail -1
```

Also note what maintainers already said ("fixed in #…", "can't reproduce", "this is a neo bug").

Merged linked PRs are the strongest lead. Read their diff (`gh pr diff M -R …`) and check whether they fix the exact reported path or only part of it. A PR that said "fixes #N" but merged into a non-default branch, or used a keyword GitHub doesn't parse, is a common reason a fixed issue is still open.

Classify the issue, because that decides how much work it needs:
- **bug** (crash or wrong result): steps 3 and 4.
- **feature request:** step 3 only. Does it exist on main now? Cite `file:line`.
- **question / usage:** was it answered in the thread, or have the docs or behavior that confused the reporter changed? Usually ends as "answered, can close".
- **upstream:** the fix lives in another package (`NEO`-labeled extractor issues live in python-neo, plus kilosort, numpy, zarr, …). Check that package's installed version and code; the spikeinterface side may only need a version pin.

## 3. Review the code on main

Start from the traceback frames or the named function, in `WT`:
- Does the path still exist? `grep -rn` in the worktree. For a renamed or removed API, find what replaced it with `git -C $WT log -S'<old name>' --oneline`.
- What changed since the reporter's version? `git -C $WT log --oneline <tag>..HEAD -- <file>`, then `git -C $WT show <sha>` for the relevant commits, or `git -C $WT diff <tag> HEAD -- <file>`.
- Read the current code against the reported failure: is the failing line gone, guarded, or still there?

Code review alone is enough when the failing line was removed or guarded by a merged PR whose test covers the reported case, when the API is gone, or for feature requests. Write a repro when the behavior depends on data, dtype, numerics, chunking or several layers interacting, or when nearby code changed and you can't tell if the reported case is covered. For a "still present" verdict, write one if it's cheap: a failing snippet persuades a reporter or a fixer far more than a line reference does.

## 4. Minimal repro (when needed)

Write `OUT/<repo>-<N>/repro.py`:
- Start by printing `__file__` of the package under test, and assert that it is inside the worktree being tested, so you can't silently test the editable install. Don't trust `__version__`: spikeinterface reads it from the installed package metadata, so every worktree reports the venv's version.
- Reuse the reporter's snippet when there is one, replacing their data with synthetic data: `si.generate_ground_truth_recording`, `si.generate_recording`, `si.generate_sorting`, `si.create_sorting_analyzer(..., format="memory")`, `probeinterface.generate_linear_probe`, `get_probe("imec", ...)`. The tests next to the code (`src/spikeinterface/<module>/tests/`) often already build the objects you need.
- For file-format issues, use the smallest matching file from the gin test data that spikeinterface's own tests use, if it's there: `ephy_testing_data/` under `spikeinterface.core.get_global_dataset_folder()` (by default `~/spikeinterface_datasets/`), one folder per format. Don't download data without asking.
- End with an explicit check that prints `PASS` (correct behavior) or `FAIL` (bug present): assert the value in question, or catch the reported exception type and message. A script that merely doesn't crash is not evidence for a wrong-value report.
- Keep it under about a minute with `n_jobs=1`, unless the bug is about parallelism. Only run sorters that are already installed; never install a sorter for this.
- spikeinterface-gui: set `QT_QPA_PLATFORM=offscreen` and test the underlying controller or view logic; anything that needs real interaction is code review only.

Run it on main, then on the reporter's version to prove the repro catches the bug:

```bash
[ -d $OUT/wt_<repo>_<tag> ] || git -C $REPO_DIR worktree add --detach $OUT/wt_<repo>_<tag> <tag>
PYTHONPATH=$OUT/wt_<repo>_<tag>/src python repro.py 2>&1 | tee repro_<tag>.txt
PYTHONPATH=$WT/src python repro.py 2>&1 | tee repro_main.txt
```

| reporter's version | main | meaning |
|---|---|---|
| FAIL | PASS | fixed (strong evidence) |
| PASS | PASS | the repro misses the bug: rework it, or the verdict is "can't reproduce", never "fixed" |
| any | FAIL | still present |

Use the `PYTHONPATH` column of the repo table (old tags from before a repo moved to a `src/` layout need the root). Old tags often don't import with the current numpy or Python. Then say "could not run on <tag>" instead of fixing the environment, and show that the repro reaches the code in question with coverage: `python -m coverage run --include='*/<file>' repro.py && python -m coverage report -m`.

When the issue needs data, hardware or a sorter you don't have, the verdict is "can't tell" and the comment asks the reporter to retry on the latest release, with a concrete snippet to run.

## 5. Verdict and comment

Write `OUT/<repo>-<N>/verdict.md`:

```markdown
# <repo>#N: <title>
**Verdict:** FIXED | PARTLY FIXED | STILL PRESENT | CAN'T TELL | ANSWERED | FEATURE EXISTS | FEATURE MISSING
**Checked on:** <remote>/main <sha> (<date>); reported on <version or tag>
**Evidence:**
- code: `src/…/file.py:123` (at that SHA), what it shows
- PR: #M merged <date>, first released in <tag>
- repro: <tag> FAIL, main PASS (`repro.py`)
**Action:** close | comment and close | ping the reporter | keep open (+ label) | fix (one line on where)
```

First release containing a fix: `git -C $WT tag --contains <merge sha> | sort -V | head -1`; if none, it's "on main, in the next release".

Write the GitHub comment to `OUT/<repo>-<N>/comment.md`: 2 to 4 friendly sentences. Name the PR and the release, include the repro snippet when there is one, and for a close, invite the reporter to reopen if they still see the problem on the latest version. For "can't tell", ask them to retry on the latest release with the snippet. End the comment with a separate last line, `_Checked with the spikeinterface-skills `issue-check` skill (model: <your exact model name>)._`, filling in the model you are actually running as (from your system prompt), so readers know the check was AI-assisted and by which model.

**One issue:** print the verdict in the reply, then the comment inside a fenced ```markdown code block holding the exact text of `comment.md`, so the user can copy it straight into GitHub (rendered quote blocks lose the markdown source).

**Batch:** write `OUT/summary-<date>.md` with one row per issue (issue link, title, category, verdict, one-line evidence, action), sorted by action with "close" first, and print the table in the reply along with the skipped issues and the path of each `comment.md`.

## Rules

- GitHub is read-only until the user approves. Post a comment (`gh issue comment N -R SpikeInterface/<repo> -F OUT/<repo>-<N>/comment.md`), close (`gh issue close N -R … --reason completed`) or label an issue only after the user approves that specific action. Subagents never post.
- Never commit, and never change the user's clones beyond `fetch` and `worktree add`.
- "Can't tell" is a fine verdict. Calling something fixed on weak evidence closes a real bug.
- At the end, offer to remove the old-tag worktrees (`git -C $REPO_DIR worktree remove OUT/wt_<repo>_<tag>`). Keep the main worktree: step 0 refreshes it next time.
