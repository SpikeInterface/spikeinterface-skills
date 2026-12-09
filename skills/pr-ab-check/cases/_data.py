# Shared data helpers for case files. AB_SMOKE=1 (set by `ab.py --check-hits`) means: tiny data, n_jobs=1.
# Real data comes from the AB_* environment variables (see the README); without them, cases use synthetic data,
# cached like real data so base and pr read identical inputs.
import os
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import spikeinterface.full as si

SMOKE = os.environ.get("AB_SMOKE") == "1"
CACHE = Path(os.environ.get("AB_CACHE", Path.home() / ".cache" / "spikeinterface-ab"))
NP1 = os.environ.get("AB_NP1")  # SpikeGLX folder of a Neuropixels 1.0 recording
ANALYZER = os.environ.get("AB_ANALYZER")  # default analyzer for extension / analyzer-method cases
ANALYZERS_ROOT = Path(os.environ.get("AB_ANALYZERS_ROOT", "/"))  # folder of local analyzers; cache names are relative to it
SORTING_PAIR = os.environ.get("AB_SORTING_PAIR")  # two analyzer paths (same session, two sorters), separated by ":"
NP1_LABEL = "NP1 SpikeGLX" if NP1 else "synthetic NP1-like (generate_ground_truth_recording, 200 units)"  # for DESCRIPTION


def job_kwargs():
    return dict(n_jobs=1) if SMOKE else dict(n_jobs=0.7, chunk_duration="1s", progress_bar=False)


def cached(rec, name):
    """Save `rec` to binary once under CACHE (raw traces are version-independent, so base and pr share it)."""
    folder = CACHE / name
    if folder.is_dir():
        return si.load(folder)
    CACHE.mkdir(parents=True, exist_ok=True)
    need = rec.get_total_memory_size()
    free = shutil.disk_usage(CACHE).free
    assert need < free - 20e9, f"caching {name} needs {need / 1e9:.0f} GB, {CACHE} has {free / 1e9:.0f} GB free; set AB_CACHE"
    # save to .tmp then rename: an interrupted save must not look like a valid cache
    tmp = folder.with_name(folder.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    rec.save(folder=tmp, **job_kwargs())
    tmp.rename(folder)
    return si.load(folder)


def save_npz_sorting(sorting, f):
    CACHE.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp.npz")
    np.savez(tmp, spikes=sorting.to_spike_vector(), unit_ids=sorting.unit_ids, fs=sorting.sampling_frequency)
    tmp.rename(f)


def load_npz_sorting(f):
    d = np.load(f)
    return si.NumpySorting(d["spikes"], float(d["fs"]), d["unit_ids"])


def analyzer_cache_name(path):
    # full relative path: sibling analyzers in one folder (e.g. analyzers_to_compare/*) must not share a cache
    p = Path(path).absolute()
    rel = p.relative_to(ANALYZERS_ROOT if p.is_relative_to(ANALYZERS_ROOT) else p.anchor)
    return rel.with_suffix("").as_posix().replace("/", "__")


def synthetic_np1(seconds):
    """Ground-truth recording shaped like a Neuropixels 1.0 one (384 ch in 4 columns, 30 kHz, int16, inter_sample_shift
    set, 200 units) and its sorting. Cached by the first side that runs, so base and pr get identical data even if the
    generator differs between them. Smoke: 32 channels, 8 units, uncached."""
    n_ch, n_units = (32, 8) if SMOKE else (384, 200)
    name = f"synthetic_np1_{seconds}s"
    f = CACHE / f"{name}_sorting.npz"
    if SMOKE or not f.exists():
        rec, sorting = si.generate_ground_truth_recording(
            durations=[float(seconds)], sampling_frequency=30000.0, num_channels=n_ch, num_units=n_units,
            generate_probe_kwargs=dict(num_columns=4, xpitch=16, ypitch=20, contact_shapes="circle", contact_shape_params={"radius": 6}),
            seed=0,
        )
        rec = rec.astype("int16")
        # approximate NP1 ADC pattern: 32 ADCs, 12 channels each, 13 sampling slots per frame (for phase_shift)
        rec.set_property("inter_sample_shift", (np.arange(n_ch) // 2 % 12) / 13)
        if SMOKE:
            return rec, sorting
        cached(rec, name)
        save_npz_sorting(sorting, f)
    return si.load(CACHE / name), load_npz_sorting(f)


def load_analyzer(path=None):
    """Lazy analyzer (`path`, else AB_ANALYZER) with its recording replaced by the binary cache (created on first use).
    Without either: an in-memory analyzer of the synthetic NP1-like recording (120 s, 200 units), built by each side."""
    path = path or ANALYZER
    if path is None:
        rec, sorting = synthetic_np1(120)
        return si.create_sorting_analyzer(sorting, rec, sparse=True)
    analyzer = si.load(path, lazy=True)
    analyzer.set_temporary_recording(cached(analyzer.recording, analyzer_cache_name(path)))
    return analyzer


def np1_slice(seconds):
    """First `seconds` of AB_NP1 (probe + inter_sample_shift attached), cached to binary; else synthetic NP1-like."""
    if NP1 is None:
        return synthetic_np1(seconds)[0]
    rec = si.read_spikeglx(NP1, stream_id="imec0.ap")
    rec = rec.frame_slice(0, int(seconds * rec.sampling_frequency))
    return rec if SMOKE else cached(rec, f"np1_{seconds}s")


def cached_sorting(analyzer_path, name):
    """Sorting of an analyzer as a version-independent .npz (spike vector + ids). Built with the *installed*
    spikeinterface (`python -I` ignores the worktree PYTHONPATH): an old PR base may not read newer analyzer formats."""
    f = CACHE / f"{name}.npz"
    if not f.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        snippet = (
            "import sys, numpy as np, spikeinterface.full as si\n"
            "s = si.load_sorting_analyzer(sys.argv[1], load_extensions=False).sorting\n"
            "np.savez(sys.argv[2], spikes=s.to_spike_vector(), unit_ids=s.unit_ids, fs=s.sampling_frequency)\n"
        )
        tmp = f.with_suffix(".tmp.npz")
        subprocess.run([sys.executable, "-I", "-c", snippet, str(analyzer_path), str(tmp)], check=True)
        tmp.rename(f)
    return load_npz_sorting(f)


def cached_analyzer(analyzer_path):
    """Analyzer (sorting + saved extensions, recording-free) as a `binary_folder` copy readable by any version:
    old PR bases often can't open zarr analyzers saved by recent versions. Built with the *installed*
    spikeinterface (`python -I`). Load the result with `si.load_sorting_analyzer(path, load_extensions=False)`."""
    folder = CACHE / (analyzer_cache_name(analyzer_path) + "__binary")
    if not folder.is_dir():
        CACHE.mkdir(parents=True, exist_ok=True)
        tmp = folder.with_name(folder.name + ".tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        snippet = (
            "import sys, spikeinterface.full as si\n"
            "si.load_sorting_analyzer(sys.argv[1]).save_as(format='binary_folder', folder=sys.argv[2])\n"
        )
        subprocess.run([sys.executable, "-I", "-c", snippet, str(analyzer_path), str(tmp)], check=True)
        tmp.rename(folder)
    return folder


def sorting_pair():
    """Two sortings of one session: AB_SORTING_PAIR, else a synthetic pair (300 units over 30 min, and a copy with
    50 units split in two and 50 shifted duplicates, so matching finds real agreements). Smoke: two small ones."""
    if SMOKE:
        s1 = si.generate_sorting(num_units=10, durations=[20.0], seed=0)
        return s1, si.generate_sorting(num_units=12, durations=[20.0], seed=1)
    if SORTING_PAIR:
        return tuple(cached_sorting(p, "sorting_" + analyzer_cache_name(p)) for p in SORTING_PAIR.split(":"))
    from spikeinterface.core.generate import inject_some_duplicate_units, inject_some_split_units

    files = [CACHE / f"synthetic_pair_{i}.npz" for i in (1, 2)]
    if not all(f.exists() for f in files):
        s1 = si.generate_sorting(num_units=300, durations=[1800.0], firing_rates=5.0, seed=0)
        s2 = inject_some_split_units(s1, split_ids=list(s1.unit_ids[:50]), num_split=2, seed=1)
        s2 = inject_some_duplicate_units(s2, num=50, max_shift=5, seed=2)
        save_npz_sorting(s1, files[0])
        save_npz_sorting(s2, files[1])
    return tuple(load_npz_sorting(f) for f in files)
