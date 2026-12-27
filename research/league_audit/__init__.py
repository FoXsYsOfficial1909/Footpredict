"""Offline, pinned league calibration study. No data loading on import."""
from hashlib import sha256
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLAN_FILE = ROOT / 'docs/research/league-calibration-2026-12-27/plan.json'
PLAN = json.loads(PLAN_FILE.read_bytes())
PLAN_SHA = sha256(PLAN_FILE.read_bytes()).hexdigest()


def digest(data):
    return sha256(json.dumps(data, sort_keys=True, allow_nan=False, separators=(',', ':')).encode()).hexdigest()
