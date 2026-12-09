# One-off: cache the recording of every analyzer under AB_ANALYZERS_ROOT to binary in AB_CACHE (skips ones already
# cached or whose recording can't load). Run: python cache_analyzers.py ['**/analyzer*.zarr']
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _data import ANALYZERS_ROOT, CACHE, analyzer_cache_name, load_analyzer

if not os.environ.get("AB_ANALYZERS_ROOT"):
    sys.exit("set AB_ANALYZERS_ROOT to the folder holding your analyzers")
for path in sorted(ANALYZERS_ROOT.glob(sys.argv[1] if len(sys.argv) > 1 else "**/analyzer*.zarr")):
    name = analyzer_cache_name(path)
    if (CACHE / name).is_dir():
        print(f"cached  {name}")
        continue
    try:
        print(f"caching {name} ...", flush=True)
        load_analyzer(path)
        print(f"done    {name}")
    except Exception as e:  # e.g. recording not reachable: skip, keep going
        print(f"SKIP    {path}: {type(e).__name__}: {e}")
