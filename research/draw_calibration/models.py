"""A single shift of the draw log odds. No access to evaluation labels in fit()."""
import argparse
from collections import defaultdict
from datetime import date
from pathlib import Path

import numpy as np
from scipy.optimize import brentq

from research.league_audit.calibrators import validate_probabilities
from research.league_audit.report import write_json
from . import PLAN, PLAN_SHA, between, check_dates, digest, fixture_hash
from .prepare import read_groups

FIT = PLAN['fit']


def enough(counts, minimum):
    return all(counts[k] >= v for k, v in minimum.items())


def sample(rows):
    dates = {date.fromisoformat(r['date']) for r in rows}
    draws = sum(r['actual'] == 1 for r in rows)
    return dict(n=len(rows), draws=draws, nonDraws=len(rows)-draws,
                days=len(dates), weeks=len({(d.toordinal()-1)//7 for d in dates}),
                leagues=len({r['league'] for r in rows}),
                first=min(dates).isoformat() if dates else None, last=max(dates).isoformat() if dates else None)


def inputs(rows):
    check_dates(rows)
    if not rows or len({(r['league'], r['id']) for r in rows}) != len(rows):
        raise ValueError('Empty or duplicated population')
    if any(type(r['actual']) is not int or r['actual'] not in (0,1,2) for r in rows):
        raise ValueError('Invalid outcome')
    p = validate_probabilities([r['v1'] for r in rows])
    y = np.array([r['actual'] for r in rows])
    return p, y


def adjust(probabilities, shift):
    """Use expm1 to preserve exact v1 values at zero, even for degenerate vectors."""
    p = validate_probabilities(probabilities)
    b = np.broadcast_to(np.asarray(shift, dtype=float), (len(p),))
    if not np.isfinite(b).all() or (np.abs(b) > FIT['bound']).any():
        raise ValueError('Invalid draw adjustment')
    q = p.copy()
    q[:, 1] *= np.exp(b)
    q /= (1 + p[:,1]*np.expm1(b))[:,None]
    # A shifted point mass may round just beyond one at machine precision.
    q[p[:,1] == 1] = p[p[:,1] == 1]
    return validate_probabilities(q)


def intercept(rows, center, precision, before):
    if (before not in (PLAN['trainingBefore'], PLAN['refitBefore']) or
            any(r['date'] >= before for r in rows)):
        raise ValueError('Fit crossed time boundary')
    if not np.isfinite(precision) or precision <= 0 or not abs(center) <= FIT['bound']:
        raise ValueError('Invalid penalty')
    p, y = inputs(rows)
    x = p[:,1]
    draws = (y == 1).sum()

    def derivative(b):
        return float((x*np.exp(b)/(1 + x*np.expm1(b))).sum() - draws + precision*(b-center))

    lo, hi = -FIT['bound'], FIT['bound']
    if derivative(lo) >= 0:
        return lo
    if derivative(hi) <= 0:
        return hi
    return float(brentq(derivative, lo, hi, xtol=1e-14))


def group_rows(rows):
    grouped = defaultdict(list)
    for r in rows:
        grouped[r['league']].append(r)
    return dict(sorted(grouped.items()))


def fit(rows, before, precision):
    if precision not in FIT['partialPrecisions']:
        raise ValueError('Unregistered precision')
    counts = sample(rows)
    if not enough(counts, FIT['global']):
        raise ValueError('Insufficient common fit')
    common = intercept(rows, 0., FIT['commonPrecision'], before)
    leagues = {}
    for code, local in group_rows(rows).items():
        support = sample(local)
        partial = enough(support, FIT['partial'])
        league = enough(support, FIT['league'])
        leagues[code] = dict(sample=support, localPartial=partial,
                            partial=intercept(local, common, precision, before) if partial else common,
                            league=intercept(local, 0., FIT['leaguePrecision'], before) if league else None)
    return dict(before=before, precision=precision, sample=counts, common=common, leagues=leagues,
                fixtureSha256=fixture_hash(rows), trainingSha256=digest(
                    [(r['league'],r['id'],r['kickoff'],r['v1'],r['actual']) for r in rows]))


def shifts(model, code):
    local = model['leagues'].get(code)
    return dict(common=model['common'], partial=local['partial'] if local else model['common'],
                league=local['league'] if local else None, localPartial=bool(local and local['localPartial']))


def choose_precision(scores):
    if set(scores) != set(FIT['partialPrecisions']) or not np.isfinite(list(scores.values())).all():
        raise ValueError('Invalid tuning comparison')
    best = min(scores.values())
    return max(k for k, v in scores.items() if v <= best + FIT['tieWithin'])


def calibrate(source, rows):
    """Caller must supply only valid, pre-refit rows. Refuse accidental leakage."""
    if any(r['date'] >= PLAN['refitBefore'] for r in rows):
        raise ValueError('Evaluation rows in calibration input')
    early = [r for r in rows if r['date'] < PLAN['trainingBefore']]
    tuning = [r for r in rows if between(r, PLAN['tuning'])]
    population = sample(tuning)
    losses = {}
    if enough(population, FIT['tuning']):
        p, y = inputs(tuning)
        for precision in FIT['partialPrecisions']:
            model = fit(early, PLAN['trainingBefore'], precision)
            b = [shifts(model, r['league'])['partial'] for r in tuning]
            q = adjust(p, b)[:,1]
            true = np.where(y == 1, q, 1-q)
            losses[precision] = float(-np.log(np.maximum(PLAN['probabilityFloor'], true)).mean())
        chosen = choose_precision(losses)
    else:
        chosen = FIT['fallbackPrecision']
    final = fit(rows, PLAN['refitBefore'], chosen)
    return dict(source=source, planSha256=PLAN_SHA, version=PLAN['modelVersion'],
                initial=sample(early), gap=len(rows)-len(early)-len(tuning),
                tuning=dict(sample=population, fixtureSha256=fixture_hash(tuning),
                            lossByPrecision={str(k):v for k,v in losses.items()}, fallback=not losses),
                frozen=final)


def fit_all(path, output):
    output.mkdir(parents=True, exist_ok=True)
    for source in ('charts', 'openfootball'):
        groups = read_groups(source, path)
        train = [r for code in sorted(groups) for r in groups[code] if
                 'v1' in r and r['date'] < PLAN['refitBefore']]
        model = calibrate(source, train)
        checksum = write_json(output/(source+'-model.json'), model)
        print(source, 'training', model['initial']['n'], 'tuning', model['tuning']['sample']['n'],
              'refit', len(train), 'precision', model['frozen']['precision'], checksum)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    fit_all(args.input, args.output)
