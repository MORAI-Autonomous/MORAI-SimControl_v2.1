"""Demo stand-in for automation/run_all.py: same arguments, no simulator."""
import os
import sys
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
args = [a for a in sys.argv[1:] if a not in ("quick", "sweep", "--keep-open")]
for opt in ("--host", "--port"):
    if opt in args:
        i = args.index(opt)
        del args[i:i + 2]
results = os.path.join(HERE, "results", time.strftime("%Y%m%d-%H%M%S") + "_demo")
os.makedirs(results, exist_ok=True)
print(f"results: {results}", flush=True)
code = pytest.main(["-s", "-p", "no:anyio", "-p", "no:cacheprovider", "--rootdir", HERE,
                    f"--junitxml={os.path.join(results, 'junit.xml')}"] + args)
print(f"results: {results}", flush=True)
sys.exit(code)
