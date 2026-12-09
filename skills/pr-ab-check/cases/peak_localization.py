# sortingcomponents peak PRs (e.g. #4871 monopolar localization, used by the DREDge motion presets).
# Peaks are detected once in setup (untimed) so only localization is timed and both sides localize the same peaks.

import spikeinterface.full as si
from spikeinterface.sortingcomponents.peak_detection import detect_peaks
from spikeinterface.sortingcomponents.peak_localization import localize_peaks

from _data import NP1_LABEL, SMOKE, job_kwargs, np1_slice

SECONDS = 2 if SMOKE else 120
METHOD = "monopolar_triangulation"
METHOD_KWARGS = {}  # edit: params that reach the changed branch (scope.py prints its `guarded by:` condition)


DESCRIPTION = f"localize_peaks({METHOD}) only, on peaks detected once in untimed setup (locally_exclusive, seeded noise levels, shared by both sides); {SECONDS} s {NP1_LABEL} slice (384 ch, phase_shift+bandpass+CMR); job_kwargs as _data.job_kwargs()"

def setup():
    rec = si.common_reference(si.bandpass_filter(si.phase_shift(np1_slice(SECONDS)), dtype="float32"))
    peaks = detect_peaks(rec, method="locally_exclusive", job_kwargs=job_kwargs())
    return rec, peaks


def run(state):
    rec, peaks = state
    locs = localize_peaks(rec, peaks, method=METHOD, method_kwargs=METHOD_KWARGS, job_kwargs=job_kwargs())
    return {"peaks": peaks, "locations": locs}
