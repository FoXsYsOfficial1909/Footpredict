"""Independent diagnostics for card events that can be checked from regulation scores."""
import numpy as np

from . import PLAN, digest
from .outcomes import PERIODS
from .scoring import binary_losses, calendar, paired, reliability


def expectation(mu, y):
    mu, y = np.asarray(mu, dtype=float), np.asarray(y, dtype=float)
    if (not len(mu) or mu.shape != y.shape or not np.isfinite(mu).all() or not np.isfinite(y).all()
            or (mu <= 0).any() or (y < 0).any()):
        raise ValueError('Invalid goal expectation or result')
    error = mu-y
    deviance = 2*(mu-y+y*np.log(np.where(y > 0,y,1)/mu))
    return dict(n=len(y), predicted=float(mu.mean()), observed=float(y.mean()), bias=float(error.mean()),
                mae=float(np.abs(error).mean()), rmse=float(np.sqrt(np.mean(error**2))),
                poissonDeviance=float(deviance.mean()))


def score_grid(rows, field):
    values = [r['secondary'][field] for r in rows]
    loss = np.asarray([[s['brier'], s['logloss']] for s in values])
    unique = [s for s in values if s['topHit'] is not None]
    top = reliability([s['topP'] for s in unique], [s['topHit'] for s in unique])
    return dict(n=len(rows), brier=float(loss[:,0].mean()), logloss=float(loss[:,1].mean()),
                topScore=top, tiedModes=len(rows)-len(unique)), loss


def summarize(rows, ids):
    summary = {**calendar(rows), 'fixtureSha256': digest([(r['league'], r['id'], r['kickoff']) for r in rows]),
               'events': {}, 'expectedGoals': {}, 'score': {}}
    if not rows:
        return summary
    if len(set(ids)) != len(ids) or any('secondary' not in r for r in rows):
        raise ValueError('Incomplete secondary forecasts')
    target = np.asarray([r['result'] for r in rows])
    events = np.asarray([r['secondary']['observed'] for r in rows])
    if events.shape != (len(rows), len(ids)):
        raise ValueError('Inconsistent event columns')
    losses = {}
    for name, prefix in [('v1', ''), ('base', 'base')]:
        goals_key, binary_key, score_key = ('baseGoals','baseBinary','baseScore') if prefix else ('goals','binary','score')
        expected = np.asarray([r['secondary'][goals_key] for r in rows])
        for side, mu, y in [('home',expected[:,0],target[:,0]), ('away',expected[:,1],target[:,1]),
                            ('total',expected.sum(axis=1),target.sum(axis=1))]:
            summary['expectedGoals'].setdefault(side,{})[name] = expectation(mu, y)
        p = np.asarray([r['secondary'][binary_key] for r in rows])
        binary = binary_losses(p, events)
        for j, event in enumerate(ids):
            summary['events'].setdefault(event,{})[name] = dict(
                brier=float(binary[:,j,0].mean()), logloss=float(binary[:,j,1].mean()),
                calibration=reliability(p[:,j],events[:,j]))
        summary['score'][name], score_loss = score_grid(rows, score_key)
        losses[name] = np.concatenate((binary,score_loss[:,None,:]), axis=1)
    intervals = paired(rows, losses['v1']-losses['base'], [*ids, 'score'])
    for event in ids:
        summary['events'][event]['paired'] = intervals[event]
    summary['score']['paired'] = intervals['score']
    return summary


def evaluate_secondary(leagues, ids, periods):
    report = {}
    for name in PERIODS:
        start, end = PLAN[name]
        groups = {code: [r for r in rows if start <= r['date'] < end and 'v1' in r]
                  for code, rows in sorted(leagues.items())}
        by_league = {c: summarize(rows, ids) for c,rows in groups.items()}
        total = summarize([r for rows in groups.values() for r in rows], ids)
        if (total['fixtureSha256'] != periods[name]['total']['eligible']['fixtureSha256'] or any(
                stats['fixtureSha256'] != periods[name]['byLeague'][code]['eligible']['fixtureSha256']
                for code,stats in by_league.items())):
            raise ValueError('Secondary evaluation changed the eligible fixture set')
        report[name] = dict(total=total, byLeague=by_league)
    return report
