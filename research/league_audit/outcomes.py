"""Run the preregistered comparison on one source at a time."""
from collections import Counter

import numpy as np

from . import PLAN, digest
from .calibrators import apply_frozen, fit_all
from .scoring import METRICS, calendar, outcome_scores, paired

PERIODS = ('stability', 'holdout', 'later')
BROAD = ('v1', 'base', 'common', 'partial')
ALL = BROAD + ('specialist', 'learned')


def cohort(rows, methods):
    """Methods never receive different fixtures inside one comparison."""
    result = {**calendar(rows), 'fixtureSha256': digest([(r['league'], r['id'], r['kickoff']) for r in rows]),
              'models': {}, 'paired': {}}
    if not rows:
        return result
    if len(rows) != len(set((r['league'], r['id']) for r in rows)):
        raise ValueError('Repeated target')
    actual = [r['actual'] for r in rows]
    scores = {}
    for name in methods:
        result['models'][name], scores[name] = outcome_scores([r[name] for r in rows], actual)
    pairs = [(name, baseline) for name in methods if name not in PLAN['comparators']
             for baseline in PLAN['comparators']] + [('v1', 'base')]
    labels = [a+'-'+b for a,b in pairs]
    diffs = np.stack([scores[a]-scores[b] for a,b in pairs], axis=1)
    result['paired'] = paired(rows, diffs, labels)
    return result


def coverage(rows):
    valid = [r for r in rows if 'v1' in r]
    paired_rows = [r for r in valid if all(k in r for k in ALL)]
    failures = Counter(r['reason'] for r in rows if 'v1' not in r)
    missing = Counter()
    for r in valid:
        reasons = []
        if 'specialist' not in r:
            reasons.append('specialist_under_100')
        if 'learned' not in r:
            reasons.append(r['learnedReason'])
        if reasons:
            missing['+'.join(reasons)] += 1
    if len(valid)+sum(failures.values()) != len(rows) or len(paired_rows)+sum(missing.values()) != len(valid):
        raise ValueError('Inconsistent coverage')
    return dict(targets=len(rows), availableV1=len(valid), complete=len(paired_rows),
                unavailableV1=dict(failures), missingComparators=dict(missing),
                learnedUnseenTeam=sum(bool(r.get('unseenTeams')) for r in valid),
                eligible=cohort(valid, BROAD), matched=cohort(paired_rows, ALL))


def macro(by_league, cohort_name):
    leagues = [r[cohort_name] for r in by_league.values() if r[cohort_name]['n']]
    if not leagues:
        return dict(leagues=0, models={})
    models = {model: {metric: float(np.mean([r['models'][model][metric] for r in leagues]))
                      for metric in (*METRICS, 'ece')} for model in leagues[0]['models']}
    return dict(leagues=len(leagues), limitedLeagues=sum(r['limited'] for r in leagues), models=models)


def evaluate_period(groups):
    by_league = {k: coverage(group) for k,group in sorted(groups.items())}
    total = coverage([r for group in groups.values() for r in group])
    for name in ('eligible', 'matched'):
        total[name]['macro'] = macro(by_league, name)
    return {'total': total, 'byLeague': by_league}


def check_gate(periods):
    checks = {}
    for period in ('stability', 'holdout'):
        total = periods[period]['total']
        wide, matched = total['eligible'], total['matched']
        for base in PLAN['comparators']:
            for metric in METRICS:
                key = PLAN['primary']+'-'+base
                pair = wide['paired'].get(key, {}).get(metric, {})
                matched_pair = matched['paired'].get(key, {}).get(metric, {})
                macro_means = wide['macro']['models']
                interval = pair.get('interval95')
                checks[f'{period}.{key}.{metric}'] = dict(
                    upperBelowZero=interval is not None and interval[1] < 0,
                    macroBelowZero=bool(macro_means) and macro_means[PLAN['primary']][metric] < macro_means[base][metric],
                    matchedBelowZero=matched_pair.get('delta', 0.) < 0)
    return dict(checks=checks, passed=all(all(c.values()) for c in checks.values()),
                automaticPromotion=False, prospectiveValidationRequired=True)


def evaluate(leagues, source):
    models = fit_all(leagues, source)
    periods = {}
    for name in PERIODS:
        start, end = PLAN[name]
        groups = {}
        for code, rows in sorted(leagues.items()):
            group = []
            for r in rows:
                if start <= r['date'] < end:
                    extra = apply_frozen(r, models) if 'v1' in r else {}
                    group.append({**r, **extra})
            groups[code] = group
        periods[name] = evaluate_period(groups)
    return models, periods, check_gate(periods)
