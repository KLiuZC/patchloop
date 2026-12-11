#!/usr/bin/env python3
import runpy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
raise SystemExit(runpy.run_module("patchloop.eval_preflight", run_name="__main__"))
