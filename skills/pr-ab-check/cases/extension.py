# Analyzer-extension PRs (postprocessing / metrics).
# Smoke mode uses a synthetic analyzer: coverage only needs the code path, not real data.

import numpy as np
import spikeinterface.full as si

from _data import SMOKE, job_kwargs, load_analyzer

EXTENSIONS = {"amplitude_scalings": {}}  # edit: {extension_name: params}; params must reach the changed branch
PARENTS = ["random_spikes", "templates", "noise_levels"]  # computed in setup if missing (untimed)


DESCRIPTION = "edit: extension(s) computed, parent extensions (untimed), analyzer used, n_jobs"

def setup():
    si.set_global_job_kwargs(**job_kwargs())
    if SMOKE:
        rec, sorting = si.generate_ground_truth_recording(durations=[10.0], num_channels=32, num_units=8, seed=0)
        analyzer = si.create_sorting_analyzer(sorting, rec, sparse=True)
    else:
        analyzer = load_analyzer()  # edit: load_analyzer(path) for another analyzer; default AB_ANALYZER, else synthetic
    missing = [p for p in PARENTS if not analyzer.has_extension(p)]
    if missing:
        analyzer.compute(missing)
    return analyzer


def run(analyzer):
    analyzer.compute(dict(EXTENSIONS), save=False)
    out = {}
    for name in EXTENSIONS:
        for k, v in analyzer.get_extension(name).data.items():
            if isinstance(v, np.ndarray):
                out[f"{name}.{k}"] = v
    return out
