# Any public call (core tools, comparison, curation, analyzer methods...), e.g. #4810 compare_two_sorters(n_jobs=...)
# or #4848 SortingAnalyzer.merge_units(). Times each VARIANT INNER_REPEATS times after a warm-up (numba JIT, caches),
# in one process, and reports the median as `metric_<variant>_s`. Outputs of every variant are diffed base vs pr.
import inspect
import time

import numpy as np
import spikeinterface.full as si

from _data import SMOKE, sorting_pair

INNER_REPEATS = 1 if SMOKE else 5
# edit: {label: kwargs}. Kwargs the base doesn't accept (new params in the PR) are dropped there, see call().
VARIANTS = {"n_jobs=1": dict(n_jobs=1), "n_jobs=2": dict(n_jobs=2)}


DESCRIPTION = "edit: entry point, inputs (untimed setup), variants, inner repeats and warm-up (median reported as metric_<variant>_s)"

def setup():
    # edit: build the inputs. sorting_pair() = two sortings of one session (AB_SORTING_PAIR, else synthetic);
    # load_analyzer()/si.load_sorting_analyzer(...) for analyzer methods (see _data.py).
    return sorting_pair()


def target():
    return si.compare_two_sorters  # edit: the entry point from scope.py


def call(state, kwargs):
    f = target()
    params = inspect.signature(f).parameters
    if not any(p.kind == p.VAR_KEYWORD for p in params.values()):
        kwargs = {k: v for k, v in kwargs.items() if k in params}  # base lacks the PR's new kwargs
    s1, s2 = state
    return f(s1, s2, **kwargs)  # edit: how the entry point is called


def outputs(result):
    # edit: arrays that must match base vs pr
    return {
        "match_event_count": result.match_event_count.to_numpy(),
        "agreement_scores": result.agreement_scores.to_numpy(),
        "hungarian_match_12": result.hungarian_match_12.to_numpy(),
    }


def run(state):
    out = {}
    for label, kwargs in VARIANTS.items():
        call(state, kwargs)  # warm-up
        times = []
        for _ in range(INNER_REPEATS):
            t0 = time.perf_counter()
            result = call(state, kwargs)
            times.append(time.perf_counter() - t0)
        out[f"metric_{label}_s"] = np.float64(np.median(times))
        out.update({f"{label}.{k}": v for k, v in outputs(result).items()})
    return out
