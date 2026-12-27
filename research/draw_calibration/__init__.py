"""Research only. Frozen draw correction for Poisson v1. No live bindings."""
from hashlib import sha256
import json

from research.league_audit import PLAN_FILE as PRIOR_FILE, PLAN_SHA as PRIOR_SHA, ROOT, digest

BASE = PRIOR_FILE.parent
REPORT = ROOT / 'docs/research/draw-calibration-2026-12-27'
PLAN_FILE = REPORT / 'plan.json'
PLAN_SHA = '442bce100106221a140e84dc850f4528cbbf25300de963392775a664c87c56ac'


def verified(path, checksum):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != checksum:
        raise ValueError(f'Unexpected input: {path.name}')
    return raw


PLAN = json.loads(verified(PLAN_FILE, PLAN_SHA))
if PLAN['priorPlanSha256'] != PRIOR_SHA or PLAN['automaticPromotion']:
    raise ValueError('Unexpected experiment version')


def fixture_hash(rows):
    return digest([(r['league'], r['id'], r['kickoff']) for r in rows])


def between(row, bounds):
    return bounds[0] <= row['date'] < bounds[1]
