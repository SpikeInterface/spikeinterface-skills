# Preprocessing PRs (e.g. #4904 phase_shift memory): output equality at edges + middle, time over a slice,
# and peak memory of one chunk via tracemalloc (numpy reports its buffers to it).
import tracemalloc

import numpy as np
import spikeinterface.full as si

from _data import NP1_LABEL, SMOKE, job_kwargs, np1_slice

SECONDS = 2 if SMOKE else 60
CHUNK_S = [1.0] if SMOKE else [1.0, 10.0]  # PRs that process in blocks often trade off differently per chunk size


def pipeline(rec):
    # edit: the preprocessing step(s) the PR touches, with the params that reach its changed branch
    return si.phase_shift(rec)


DESCRIPTION = f"{SECONDS} s {NP1_LABEL} slice (384 ch, 30 kHz, int16); per chunk size {CHUNK_S} s: get_traces at start/mid/end + tracemalloc peak of one mid chunk, then save(format='memory') of the whole slice with job_kwargs (the time row is dominated by this save); pipeline: edit"

def setup():
    return np1_slice(SECONDS)


def run(rec):
    out = {}
    pre = pipeline(rec)
    fs = rec.sampling_frequency
    n = rec.get_num_samples()
    for c in CHUNK_S:
        size = int(c * fs)
        for label, start in [("start", 0), ("mid", (n - size) // 2), ("end", n - size)]:  # edges use margins
            out[f"traces_{c:g}s_{label}"] = pre.get_traces(start_frame=start, end_frame=start + size)
        tracemalloc.start()
        pre.get_traces(start_frame=(n - size) // 2, end_frame=(n - size) // 2 + size)
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        chunk_bytes = size * rec.get_num_channels() * rec.get_dtype().itemsize
        out[f"metric_peak_pct_of_chunk_{c:g}s"] = np.float64(100 * peak / chunk_bytes)
    # whole-slice throughput with the pipeline's usual job kwargs (this is what `run (s)` mostly measures)
    pre.save(format="memory", **job_kwargs())
    return out
