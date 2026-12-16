"""Separate historical audit of the published European CSV divisions; no provider keys."""
from __future__ import annotations

import argparse
from datetime import date, timedelta
import json
from urllib.error import URLError

from research import data
from research.models import LearnedPoisson, loss, v1_statistics

# https://www.football-data.co.uk/data.php : published European season CSVs.
DIVISIONS = ('E0', 'E1', 'E2', 'E3', 'EC', 'SC0', 'SC1', 'SC2', 'SC3',
             'D1', 'D2', 'I1', 'I2', 'SP1', 'SP2', 'F1', 'F2', 'N1',
             'B1', 'P1', 'T1', 'G1')


def collect(division, start, end, cache):
    # Only the standalone CLI extends the existing strict validator, never
    # changes the production trainer's configured inputs or exports.
    data.DIVISIONS.setdefault(division, {'league': division})
    rows, sources, skipped = {}, [], []
    for season in range(start, end + 1):
        try:
            games, source = data.download_season(season, cache, refresh=season == end,
                                                 division=division)
        except (URLError, OSError, ValueError, UnicodeError) as error:
            skipped.append({'season': season, 'error': str(error)})
            continue
        overlap = set(rows).intersection(g.key for g in games)
        if overlap:
            skipped.append({'season': season, 'error': 'overlapping fixture keys'})
            continue
        rows.update((g.key, g) for g in games)
        sources.append(source)
    return list(sorted(rows.values(), key=lambda g: g.key)), sources, skipped


def evaluate(rows, as_of, target_days=30):
    eligible = [g for g in rows if g.day < as_of - timedelta(days=1)]
    days = sorted({g.day for g in eligible})[-target_days:]
    totals = {name: dict(brier=0., logloss=0., correct=0)
              for name in ('v1', 'learnedPoisson', 'leagueFrequency')}
    n = 0
    candidate = LearnedPoisson(half_life=365, ridge=.03, window_days=1095)
    excluded = {'too_little_history': 0, 'missing_v1': 0, 'fit_failed': 0}
    candidates = 0
    for day in days:
        targets = [g for g in eligible if g.day == day]
        candidates += len(targets)
        cutoff = day - timedelta(days=1)
        prior = [g for g in eligible if g.day < cutoff]
        if len(prior) < 100:
            excluded['too_little_history'] += len(targets)
            continue
        try:
            candidate.fit(prior, cutoff)
            if not candidate.fit_info['converged']:
                raise ValueError('Optimizer did not converge')
        except (ValueError, FloatingPointError):
            excluded['fit_failed'] += len(targets)
            continue
        for g in targets:
            baseline = v1_statistics(prior, g.day, g.season, g.home, g.away)
            if baseline is None:
                excluded['missing_v1'] += 1
                continue
            p = candidate.predict(g.home, g.away, g.day)['probabilities']
            for name, probabilities in (('v1', baseline['probabilities']),
                                        ('learnedPoisson', p),
                                        ('leagueFrequency', baseline['base'])):
                for key, value in loss(probabilities, g.outcome).items():
                    totals[name][key] += value
            n += 1
    return {'eligibleHistory': len(eligible), 'targetMatches': candidates,
            'compared': n, 'excluded': excluded,
            'firstTarget': days[0].isoformat() if days else None,
            'lastTarget': days[-1].isoformat() if days else None,
            'metrics': {name: {'brier': s['brier']/n, 'logloss': s['logloss']/n,
                               'accuracy': s['correct']/n} for name, s in totals.items()} if n else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache', default='data/archive-coverage')
    parser.add_argument('--as-of', type=date.fromisoformat, default=date.today())
    parser.add_argument('--from-season', type=int, default=2015)
    parser.add_argument('--division', choices=DIVISIONS, action='append')
    args = parser.parse_args()
    end = args.as_of.year - int(args.as_of.month < 7)
    if not 1993 <= args.from_season <= end:
        parser.error('Invalid starting season')
    report = {}
    for division in dict.fromkeys(args.division or DIVISIONS):
        rows, sources, skipped = collect(division, args.from_season, end, args.cache)
        report[division] = {'status': 'unavailable' if not sources else 'partial' if skipped else 'available',
                            'matchesDownloaded': len(rows), 'sources': sources, 'unavailableSeasons': skipped,
                            **evaluate(rows, args.as_of)}
    print(json.dumps({'protocol': 'public-europe-history-audit-1', 'asOf': args.as_of.isoformat(),
                      'historicalOnly': True,
                      'notCovered': {'BSA': 'Separate worldwide CSV format, not imported here',
                                     'CL': 'Cup format', 'EC': 'European Championship cup format',
                                     'CLI': 'Cup format', 'WC': 'Cup format'},
                      'divisions': report}, indent=2, allow_nan=False))
    return 0 if any(r['compared'] for r in report.values()) else 1


if __name__ == '__main__':
    raise SystemExit(main())
