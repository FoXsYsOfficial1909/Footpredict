"""Proper scores, reliability and paired calendar-week uncertainty."""
from datetime import date
import math

import numpy as np

from . import PLAN
from .calibrators import validate_probabilities

CLASSES = ('home', 'draw', 'away')
METRICS = tuple(PLAN['metrics'])


def wilson(hits, n):
    if not n:
        return None
    z = 1.959963984540054
    center = (hits+z*z/2)/(n+z*z)
    half = z*math.sqrt(hits*(n-hits)/n + z*z/4)/(n+z*z)
    return [max(0., center-half), min(1., center+half)]


def reliability(probabilities, events):
    p, y = np.asarray(probabilities, dtype=float), np.asarray(events)
    if (p.ndim != 1 or p.shape != y.shape or not np.all(np.isfinite(p))
            or np.any((p < 0) | (p > 1)) or np.any((y != 0) & (y != 1))):
        raise ValueError('Invalid reliability inputs')
    bins = PLAN['bins']
    indices = np.minimum((p*bins).astype(int), bins-1)
    counts = np.bincount(indices, minlength=bins)
    sums = np.bincount(indices, weights=p, minlength=bins)
    hits = np.bincount(indices, weights=y, minlength=bins)
    rows = []
    for i in range(bins):
        n, h = int(counts[i]), int(hits[i])
        rows.append(dict(n=n, hits=h, predicted=float(sums[i]/n) if n else None,
                         observed=h/n if n else None, wilson95=wilson(h, n)))
    return dict(n=len(p), bins=rows, meanProbability=float(p.mean()) if len(p) else None,
                observed=float(y.mean()) if len(p) else None,
                ece=float(np.abs(sums-hits).sum()/len(p)) if len(p) else None)


def outcome_scores(distributions, actual):
    p = validate_probabilities(distributions)
    labels = np.asarray(actual)
    if (not len(p) or labels.shape != (len(p),) or labels.dtype.kind not in ('u','i')
            or not np.all((labels >= 0) & (labels <= 2))):
        raise ValueError('Invalid outcomes')
    target = np.eye(3)[labels]
    losses = np.column_stack((((p-target)**2).sum(axis=1),
                              -np.log(np.maximum(PLAN['probabilityFloor'], p[np.arange(len(p)), labels]))))
    leaders = (p.max(axis=1)[:, None]-p <= PLAN['tieTolerance'])
    unique = leaders.sum(axis=1) == 1
    eligible = int(unique.sum())
    correct = int(np.count_nonzero(unique & (p.argmax(axis=1) == labels)))
    calibration = {name: reliability(p[:, i], target[:, i]) for i, name in enumerate(CLASSES)}
    result = dict(n=len(p), brier=float(losses[:, 0].mean()), logloss=float(losses[:, 1].mean()),
                  calibration=calibration, ece=sum(x['ece'] for x in calibration.values())/3,
                  correct=correct, denominator=eligible, ties=len(p)-eligible,
                  accuracy=correct/eligible if eligible else None)
    return result, losses


def binary_losses(p, y):
    if p.shape != y.shape or not np.isfinite(p).all() or ((p < 0) | (p > 1)).any() or ((y != 0) & (y != 1)).any():
        raise ValueError('Invalid binary forecast')
    return np.stack((2*(p-y)**2, -np.log(np.maximum(PLAN['probabilityFloor'], np.where(y, p, 1-p)))), axis=-1)


def calendar(rows):
    days = [date.fromisoformat(r['date']) for r in rows]
    weeks = [(d.toordinal()-1)//7 for d in days]  # day one was a Monday.
    return dict(n=len(days), days=len(set(days)), weeks=len(set(weeks)),
                first=min(days).isoformat() if days else None, last=max(days).isoformat() if days else None,
                limited=len(days) < PLAN['minLeagueMatches'] or len(set(days)) < PLAN['minLeagueDays'])


def paired(rows, differences, names):
    """Each draw reuses one set of weeks for all models, metrics and leagues."""
    if differences.shape != (len(rows), len(names), 2) or not len(rows) or not np.isfinite(differences).all():
        raise ValueError('Invalid paired comparison')
    weeks = np.array([(date.fromisoformat(r['date']).toordinal()-1)//7 for r in rows])
    blocks, inverse, counts = np.unique(weeks, return_inverse=True, return_counts=True)
    width = len(blocks)
    mean = differences.mean(axis=0)
    interval = None
    if width >= PLAN['minWeeksForInterval']:
        by_week = np.zeros((width, 2*len(names)))
        np.add.at(by_week, inverse, differences.reshape(len(rows), -1))
        rng = np.random.default_rng(PLAN['bootstrap']['seed'])
        weights = rng.multinomial(width, np.full(width, 1/width), size=PLAN['bootstrap']['samples'])
        estimates = (weights @ by_week)/(weights @ counts)[:, None]
        interval = np.quantile(estimates, [0.025, 0.975], axis=0).reshape(2, len(names), 2)
    return {name: {k: dict(delta=float(mean[i,j]), interval95=interval[:,i,j].tolist()
                           if interval is not None else None)
                   for j,k in enumerate(METRICS)} for i,name in enumerate(names)}
