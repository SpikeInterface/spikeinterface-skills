# spikeinterface-skills

Agent skills for maintaining the [SpikeInterface](https://github.com/SpikeInterface) ecosystem, packaged as the Claude Code plugin `spikeinterface`. Each skill is a folder with a `SKILL.md` and its scripts, in the open Agent Skills format.

| skill | what it does | ask for example |
|---|---|---|
| [`issue-check`](skills/issue-check/SKILL.md) | Checks whether open issues still apply to current `main`: reads the thread and linked PRs, reviews the code on a fresh `main` worktree, writes and runs a minimal repro when needed, and gives a verdict with a draft GitHub comment. Works on one issue, or on N issues created before a date. | "is spikeinterface#3964 still a bug?", "triage 10 open issues created before 2025-06-01", "can we close probeinterface#250?" |
| [`fix-issue`](skills/fix-issue/SKILL.md) | Fixes an issue: reads the thread, reproduces it on `main`, and proposes a short diagnosis and plan. After you accept the plan, it creates a `fix-<N>-<slug>` branch in a separate worktree, adds a regression test, implements the fix, runs the tests, and drafts the PR description. You commit, push and open the PR. | "fix spikeinterface#3964", "work on probeinterface#250 and draft a PR" |
| [`pr-ab-check`](skills/pr-ab-check/SKILL.md) | A/B-tests a pull request against its base on `main`: finds what the PR touches, writes a benchmark case from a template, checks with coverage that the case runs the changed lines, runs both sides in git worktrees, and drafts a PR comment with a performance table and output equivalence. | "is PR #4810 really faster?", "check PR #4904 gives the same results as main", "benchmark PR #4871" |

Describe what you want and Claude picks the skill, or call one directly: `/spikeinterface:issue-check 3964`, `/spikeinterface:fix-issue 3964`, `/spikeinterface:pr-ab-check 4810`.

## Requirements

- [Claude Code](https://claude.com/claude-code).
- `git`, and the GitHub CLI `gh` logged in (`gh auth login`).
- Local clones of the SpikeInterface repos you work on, all in one folder (`spikeinterface/`, `probeinterface/`, ...). A fork with an `upstream` remote and a plain clone both work. `issue-check` clones missing repos into that folder when it needs them.
- A Python environment with spikeinterface installed. An editable install of your clone is fine: the skills run the code under test from separate git worktrees, never from your checked-out branch.
- `pr-ab-check` also needs `psutil` and `coverage`: `pip install psutil coverage`.

## Install

In Claude Code (2.1.275 or later):

```
/plugin install spikeinterface --marketplace SpikeInterface/spikeinterface-skills
```

Or in two steps, which also works from a local clone of this repo:

```bash
claude plugin marketplace add SpikeInterface/spikeinterface-skills    # or /path/to/spikeinterface-skills
claude plugin install spikeinterface@spikeinterface-skills
```

Then restart Claude Code. To update later, run `claude plugin marketplace update spikeinterface-skills` (or `git pull` for a local clone), then `claude plugin update spikeinterface`, and restart.

If you have personal copies of these skills in `~/.claude/skills/`, delete them, so each skill shows up only once.

## Configuration

The skills read environment variables. Set them in your shell rc (before starting Claude Code), or under `env` in `~/.claude/settings.json`. Only `SI_REPOS_PATH` matters for most people; without it the skills ask where your clones are.

| variable | used by | meaning | default |
|---|---|---|---|
| `SI_REPOS_PATH` | all | folder holding your clones of SpikeInterface repos | none: the skills ask |
| `SI_WORK_PATH` | all | persistent outputs: `issue-checks/`, `fixes/`, `ab-reports/` | `$SI_REPOS_PATH/skills-report` |
| `SI_VENV` | all | virtualenv to activate before running python | the active environment |
| `AB_CACHE` | pr-ab-check | binary caches of benchmark data | `~/.cache/spikeinterface-ab` |
| `AB_NP1` | pr-ab-check | SpikeGLX folder of a Neuropixels 1.0 recording, for preprocessing, peak and IO PRs | synthetic NP1-like recording |
| `AB_ANALYZER` | pr-ab-check | SortingAnalyzer for extension and analyzer-method PRs | synthetic analyzer |
| `AB_ANALYZERS_ROOT` | pr-ab-check | folder holding your analyzers (cache names are relative to it) | `/` |
| `AB_SORTING_PAIR` | pr-ab-check | two analyzer paths separated by `:`, the same session sorted by two sorters, for comparison, merge and curation PRs | synthetic pair |
| `AB_DATA_NOTES` | pr-ab-check | markdown file describing your local datasets; the skill reads it before choosing data | none |

Minimal setup:

```bash
export SI_REPOS_PATH=~/code/spikeinterface-repos   # holds spikeinterface/, probeinterface/, ...
export SI_VENV=~/.venv/si                          # optional
```

With local data for `pr-ab-check`:

```bash
export AB_CACHE=/fast-disk/ab-cache
export AB_NP1=/data/spikeglx/my_np1_session_g0/my_np1_session_g0_imec0
export AB_ANALYZERS_ROOT=/data/analyzers
export AB_ANALYZER=/data/analyzers/session1/analyzer.zarr
export AB_SORTING_PAIR=/data/analyzers/session2/analyzer_ks4.zarr:/data/analyzers/session2/analyzer_other.zarr
export AB_DATA_NOTES=~/notes/ab-data.md
```

### Benchmark data for pr-ab-check

Without the `AB_*` data variables, the cases use synthetic data:
- an NP1-like recording from `generate_ground_truth_recording`: 384 channels, 30 kHz, int16, 200 units, approximate NP1 `inter_sample_shift`;
- an analyzer built on it;
- a pair of sortings: 300 units over 30 min, and a copy with split and duplicated units.

Synthetic data is cached in `AB_CACHE` on first use, so both sides of the A/B read identical inputs. It is fine for equivalence checks and most speed claims. Point the variables at real data for claims that depend on data statistics (collisions, drift, noise).

`AB_DATA_NOTES` is free-form markdown, kept outside this repo, that tells the skill what your datasets are. Example:

```markdown
- `/data/spikeglx/np1_g0`: NP1, 384 ch, 30 kHz, 33 min, AP only. Use it for preprocessing and peaks.
- `/data/analyzers/sessionA/analyzer.zarr`: 350 ch, 325 units, 106 min (the default, AB_ANALYZER).
- `/data/analyzers/sessionB/analyzer.zarr`: 96 ch, 142 units, 38 min: the cheapest real one.
```

Caching an analyzer's recording costs its full binary size, so you can pre-cache all analyzers under `AB_ANALYZERS_ROOT` once, from a clone of this repo:

```bash
python skills/pr-ab-check/cases/cache_analyzers.py ['**/analyzer*.zarr']
```

## Outputs

Everything goes under `SI_WORK_PATH` (default `$SI_REPOS_PATH/skills-report`):

- `issue-checks/<repo>-<N>/`: `verdict.md` (verdict, evidence, recommended action), `comment.md` (draft GitHub comment), and `repro.py` with its output on `main` and on the reported version. A batch also writes `issue-checks/summary-<date>.md`. The `wt_<repo>_main` worktree is kept and refreshed on every run; `wt_<repo>_<tag>` worktrees of old releases can be removed.
- `fixes/<repo>-<N>/`: `plan.md` (diagnosis and plan), `repro.py`, `pr.md` (draft PR title and description), and the worktree `wt/` on the `fix-<N>-<slug>` branch, kept until you remove it.
- `ab-reports/pr<N>/`: `case.py`, `report.md` (full results and per-array diff), `pr_comment.md` (draft comment). The `wt_base` / `wt_pr` worktrees are removed at the end.

## What the skills do and don't do

- **GitHub is read-only until you approve.** Issue comments, closing, labels and PR comments are drafted to files and posted only after you approve that specific text and action.
- **No commits or pushes.** In your clones the skills only `git fetch` and add worktrees (`fix-issue` creates its `fix-*` branch inside its own worktree, and edits code only there, after you accept its plan). If needed they also add an `upstream` remote or clone a missing repo, and they tell you when they do.
- **Python environment:** a missing package is installed and reported; upgrading an installed package needs your OK first.
- **Disk:** `pr-ab-check` caches recordings in `AB_CACHE`, and refuses to cache when that would leave less than 20 GB free.

## Adding a skill

1. Create `skills/<name>/SKILL.md` with `name` and `description` frontmatter, plus any scripts next to it. Leave out an `si-` prefix: the plugin already namespaces skills as `spikeinterface:<name>`.
2. Keep machine-specific paths out of the repo: read them from environment variables and document them in the table above.
3. Try it without installing: `claude --plugin-dir /path/to/spikeinterface-skills`.
4. Run `claude plugin validate .` and bump `version` in `.claude-plugin/plugin.json`.

## License

[MIT](LICENSE)
