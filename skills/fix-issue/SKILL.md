---
name: fix-issue
description: Fix a GitHub issue in the SpikeInterface ecosystem (spikeinterface, probeinterface, spikeinterface-gui, MEArec, and other SpikeInterface org repos). Takes an issue number or URL, reads the thread and linked PRs, reproduces the problem on current main, and presents a short diagnosis and fix plan, then waits for the user to accept it. After approval it creates a `fix-<N>-<slug>` branch in a separate worktree off upstream main, adds a test that fails before the fix, implements the fix, runs the relevant tests, and drafts the PR title and description. Use when the user asks to "fix issue #NNNN", "work on #NNNN", "make a PR for this issue", "solve this bug", or pastes a SpikeInterface issue link and wants it fixed (not just triaged: for "is this still a bug?" use issue-check).
---

# SpikeInterface fix issue

The goal is a small, reviewable fix that a maintainer can merge: one root cause, one regression test that fails on main and passes on the branch, and a PR description that says what was wrong and why the fix is right. The user approves the plan before any code is written.

Paths used below:
- `ROOT=$SI_REPOS_PATH`: the folder holding the user's clones of SpikeInterface repos. If it's unset, ask the user where their clones are.
- `OUT=${SI_WORK_PATH:-$SI_REPOS_PATH/skills-report}/fixes/<repo>-<N>`: notes (`plan.md`, `pr.md`, `repro.py`) and the worktree `OUT/wt`.
- Python: if `SI_VENV` is set, run python with `source $SI_VENV/bin/activate &&` in the same command; otherwise use the active environment.

`REPO_DIR=$ROOT/<repo>`. If the clone doesn't exist, clone it (`gh repo clone SpikeInterface/<repo> $ROOT/<repo>`) and say so. `<remote>` is the remote pointing at SpikeInterface (`upstream` in a fork, often `origin` in a plain clone):

```bash
git -C $REPO_DIR remote -v | awk -v r="SpikeInterface/<repo>" 'tolower($2) ~ "[:/]" tolower(r) "(\\.git)?$" {print $1; exit}'
```

If nothing matches, add it with `git -C $REPO_DIR remote add upstream https://github.com/SpikeInterface/<repo>.git` and say so. `PYTHONPATH` inside a worktree is `src` for spikeinterface, probeinterface and MEArec, the repo root for spikeinterface-gui; check the layout for anything else.

The input is an issue number or URL. The repo comes from the URL, otherwise `spikeinterface`.

## 1. Read the issue

```bash
gh issue view N -R SpikeInterface/<repo> --comments
gh api repos/SpikeInterface/<repo>/issues/N/timeline --paginate --jq '.[] | select(.event=="cross-referenced" and .source.issue.pull_request != null) | "#\(.source.issue.number) \(.source.issue.state) merged=\(.source.issue.pull_request.merged_at // "no") \(.source.issue.repository.full_name) \(.source.issue.title)"'
```

Extract the claim (traceback, wrong value, missing feature), the reporter's code, data format and version, and what maintainers said, including any agreed direction for the fix. Stop and tell the user if:
- an open PR already addresses it (name it; offer to review it instead),
- a merged PR already fixed it, or main no longer has the failing code (suggest `issue-check` to close it),
- the fix belongs in another package (neo, kilosort, numpy, ...): say where, and offer a workaround or version pin on the spikeinterface side only if the user wants one.

## 2. Reproduce on main and diagnose

Use a detached main worktree so nothing in the user's clone changes:

```bash
git -C $REPO_DIR fetch <remote> main --quiet
[ -d $OUT/wt ] || git -C $REPO_DIR worktree add --detach $OUT/wt <remote>/main
git -C $OUT/wt log -1 --format='%h %cs'
```

Write `OUT/repro.py` from the reporter's snippet with synthetic data (`si.generate_ground_truth_recording`, `si.generate_sorting`, `si.create_sorting_analyzer(..., format="memory")`, `probeinterface.generate_linear_probe`, ...; the tests next to the code often build what you need). It prints the `__file__` of the package under test and asserts it is inside `OUT/wt`, and ends with `PASS` or `FAIL` from an explicit check, not just "didn't crash". Run it with `PYTHONPATH=$OUT/wt/src python repro.py`. If it can't be reproduced (needs data, hardware or a sorter you don't have), say so and base the diagnosis on code review, flagged as unconfirmed.

Find the root cause, not the line that raised: follow the traceback to where the bad value or wrong assumption comes from, `grep -rn` for every caller of the function you would change, and check `git -C $OUT/wt log -S'<symbol>' --oneline` for the commit that introduced it. Fix it once in the shared code rather than patching each caller.

## 3. Plan, then wait

Write `OUT/plan.md` and show it to the user, concise:

```markdown
**#N <title>** (main <sha>)
**Diagnosis:** 1-3 sentences: what goes wrong, where (`src/…/file.py:123`), and why.
**Repro:** FAIL on main (`repro.py`) | not reproduced: <reason>
**Plan:**
1. <change> in `file.py` (function)
2. Test: `<test_file>::<test_name>`, checks <what>
**Out of scope / risks:** behavior changes for users, API changes, related issues left alone
```

If there are real alternatives (e.g. raise a clear error vs. support the case), give your recommendation and one line on the other. Then **stop and wait** for the user to accept or amend the plan. Write no code before that.

## 4. Implement

Once the plan is accepted, put the worktree on a new branch from main:

```bash
git -C $OUT/wt fetch <remote> main --quiet
git -C $OUT/wt checkout -b fix-<N>-<short-slug> <remote>/main
```

The slug is 2-4 lowercase words from the issue title (`fix-3964-sparse-waveforms-dtype`). If the branch already exists, ask before reusing or resetting it.

1. **Test first.** Add the regression test next to the existing tests of that module (`src/spikeinterface/<module>/tests/test_*.py`), following their style (plain pytest functions, small synthetic data, fixtures already in the file). Run it and confirm it fails on the unfixed code for the reported reason.
2. **Fix** according to the plan, in the style of the surrounding code. If the fix turns out to need more than the plan said (another module, an API change), stop and tell the user before going further.
3. **Check:**
   ```bash
   cd $OUT/wt && PYTHONPATH=src python -m pytest <test_file> -x -q
   PYTHONPATH=$OUT/wt/src python $OUT/repro.py      # now PASS
   ```
   Also run the test files of the other modules that call the changed function. Format with the repo's tooling if it has a `.pre-commit-config.yaml` (`pre-commit run --files <changed files>`, or `black` with the line length from `pyproject.toml`).

## 5. Draft the PR

Write `OUT/pr.md`:

```markdown
<PR title: imperative, under 70 chars>

Fixes #N

<1-3 sentences: what was wrong and the root cause.>

<1-3 sentences or bullets: what the fix changes, and any user-visible behavior change.>

Test: `<test_file>::<test_name>` fails on main and passes with this change.

_Drafted with the spikeinterface-skills `fix-issue` skill (model: <your exact model name>)._
```

Fill in the model you are actually running as (from your system prompt). In the reply, show `git -C $OUT/wt diff --stat`, the test results, and the PR text inside a fenced ```markdown block holding the exact text of `pr.md`. Then tell the user the next steps they run themselves: review the diff in `OUT/wt`, commit, push the branch to their fork, and open the PR (`gh pr create -R SpikeInterface/<repo> --head <fork-owner>:fix-<N>-<slug> --title "<title>" --body-file $OUT/pr.md`), or offer to run `gh pr create` once they have pushed.

## Rules

- No code changes before the user accepts the plan.
- Never commit or push, and never post to GitHub (PRs, issue comments) without the user's approval of that specific action.
- In the user's clone only `fetch` and `worktree add`; all edits happen in `OUT/wt`. Never touch their checked-out branch.
- Keep the diff to the plan: no drive-by refactors, renames or formatting of untouched code.
- A missing package is installed and reported; upgrading an installed package needs the user's OK first.
- When the PR is merged or abandoned, offer to remove the worktree (`git -C $REPO_DIR worktree remove $OUT/wt`) and the local branch.
