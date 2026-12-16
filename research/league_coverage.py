"""Separate historical audit of the published European CSV divisions; no provider keys."""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
from pathlib import Path
import re
from urllib.request import urlopen
from datetime import date, timedelta
import json
from urllib.error import HTTPError, URLError

from research import data
from research.models import LearnedPoisson, loss, v1_statistics

# https://www.football-data.co.uk/data.php : published European season CSVs.
DIVISIONS = ('E0', 'E1', 'E2', 'E3', 'EC', 'SC0', 'SC1', 'SC2', 'SC3',
             'D1', 'D2', 'I1', 'I2', 'SP1', 'SP2', 'F1', 'F2', 'N1',
             'B1', 'P1', 'T1', 'G1')

WORLD = ('ARG', 'AUT', 'BRA', 'CHN', 'DNK', 'FIN', 'IRL', 'JPN',
         'MEX', 'NOR', 'POL', 'ROU', 'RUS', 'SWE', 'SWZ', 'USA')
LIVE = {'BSA':'BRA', 'ELC':'E1', 'PL':'E0', 'FL1':'F1', 'BL1':'D1',
        'SA':'I1', 'DED':'N1', 'PPL':'P1', 'PD':'SP1',
        'CL':None, 'EC':None, 'CLI':None, 'WC':None}
CATALOG = 'https://footpredict-api.wzjp5747md.workers.dev/fd/competitions'


def bounded_read(url, limit):
    with urlopen(url, timeout=20) as response:
        body = response.read(limit + 1)
    if len(body) > limit:
        raise ValueError('Response size limit exceeded')
    return body


def parse_world(body, code):
    try:
        text = body.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = body.decode('cp1252')
    rows = csv.DictReader(io.StringIO(text))
    required = {'Country', 'League', 'Season', 'Date', 'Home', 'Away', 'HG', 'AG', 'Res'}
    if not required.issubset(rows.fieldnames or []):
        raise ValueError('Worldwide CSV missing required columns')
    selected = {'ARG': 'Liga Profesional', 'SWZ': 'Super League'}.get(code)
    skipped = {'other_competition': 0, 'unscored': 0, 'outside_season': 0}
    seen, groups, output = set(), set(), []
    for row in rows:
        if not (row.get('Date') or '').strip():
            continue
        if not all(row.get(k) is not None for k in required):
            raise ValueError('Incomplete worldwide match row')
        if selected and row['League'].strip() != selected:
            skipped['other_competition'] += 1
            continue
        if not any(row[k].strip() for k in ('HG', 'AG', 'Res')):
            skipped['unscored'] += 1
            continue
        season = re.fullmatch(r'(20\d{2})(?:/(20\d{2}|\d{2}))?', row['Season'].strip())
        if not season:
            raise ValueError('Unrecognized worldwide season format: ' + row['Season'])
        year = int(season[1])
        day = data.parse_day(row['Date'])
        if not year <= day.year <= year + 1:
            skipped['outside_season'] += 1
            continue
        groups.add((row['Country'].strip(), row['League'].strip()))
        h, a = row['Home'].strip(), row['Away'].strip()
        hg, ag = int(row['HG']), int(row['AG'])
        if not h or not a or h == a or not 0 <= hg <= 30 or not 0 <= ag <= 30:
            raise ValueError('Invalid worldwide fixture')
        game = data.Match(day, year, h, a, hg, ag)
        if game.key in seen or row['Res'].strip() != 'HDA'[game.outcome]:
            raise ValueError('Duplicate fixture or score/result disagreement')
        seen.add(game.key)
        output.append(game)
    if len(groups) != 1 or any(not item for group in groups for item in group):
        raise ValueError('Expected exactly one named country and league per file')
    return sorted(output, key=lambda g: g.key), next(iter(groups)), skipped


def collect_world(code, start, cache):
    url = f'https://football-data.co.uk/new/{code}.csv'
    path = Path(cache) / ('world-' + code + '.csv')
    skipped = []
    try:
        body = bounded_read(url, 6_000_000)
        rows, group, excluded = parse_world(body, code)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix('.tmp')
        temporary.write_bytes(body)
        temporary.replace(path)
    except (OSError, ValueError, UnicodeError) as error:
        skipped.append({'source': url, 'error': str(error)})
        if not path.exists():
            return [], [], skipped
        body = path.read_bytes()
        rows, group, excluded = parse_world(body, code)
    rows = [g for g in rows if g.season >= start]
    return rows, [{'country': group[0], 'league': group[1], 'url': url, 'rows': len(rows),
                   'sha256': hashlib.sha256(body).hexdigest(),
                   'seasons': sorted({g.season for g in rows}), 'cachedFallback': bool(skipped), 'excludedRows': excluded}], skipped


def live_catalog(check_fixtures=False, *, as_of=None):
    as_of = as_of or date.today()
    try:
        body = json.loads(bounded_read(CATALOG, 500_000))
        rows = body.get('competitions')
        if not isinstance(rows, list) or not rows:
            raise ValueError('No verified competitions in response')
        result = []
        quota_exhausted = False
        for row in rows:
            if not isinstance(row, dict) or not re.fullmatch(r'[A-Z0-9]{2,5}', str(row.get('code', ''))):
                continue
            code = row['code']
            entry = {'code': code, 'type': row.get('type'), 'historyDivision': LIVE.get(code),
                     'fixtureStatus': 'not_checked'}
            result.append(entry)
            if not check_fixtures:
                continue
            if quota_exhausted:
                entry['fixtureStatus'] = 'skipped_quota'
                continue
            try:
                start = date.fromisoformat((row.get('currentSeason') or {}).get('startDate', ''))
                if abs(as_of.year - start.year) > 2:
                    raise ValueError('Missing current season')
                base = CATALOG.rsplit('/', 1)[0]
                url = f'{base}/competitions/{code}/matches?season={start.year}'
                fixtures = json.loads(bounded_read(url, 2_500_000)).get('matches')
                if not isinstance(fixtures, list):
                    raise ValueError('No verified matches array')
                finished, scheduled = set(), set()
                for fixture in fixtures:
                    match_id = fixture['id']
                    if not isinstance(match_id, int) or (fixture.get('competition') or {}).get('code') != code:
                        raise ValueError('Unexpected fixture scope')
                    score = (fixture.get('score') or {}).get('fullTime') or {}
                    if fixture.get('status') == 'FINISHED' and all(isinstance(score.get(k), int) for k in ('home', 'away')):
                        finished.add(match_id)
                    if fixture.get('status') in ('SCHEDULED', 'TIMED') and date.fromisoformat(fixture['utcDate'][:10]) >= as_of:
                        scheduled.add(match_id)
                entry.update(fixtureStatus='accessible', season=start.year,
                             completedMatches=len(finished), scheduledMatches=len(scheduled))
            except HTTPError as error:
                quota_exhausted = error.code == 429
                entry.update(fixtureStatus='rate_limited' if quota_exhausted else 'blocked' if error.code in (401,403) else 'unknown',
                             httpStatus=error.code)
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
                entry.update(fixtureStatus='unknown', reason=str(error))
        return {'source': CATALOG, 'status': 'catalogue_observed',
                'fixtureFeedsVerified': bool(result) and all(e['fixtureStatus'] == 'accessible' for e in result),
                'competitions': result}
    except (OSError, AttributeError, ValueError) as error:
        return {'source': CATALOG, 'status': 'unverified', 'error': str(error),
                'fixtureFeedsVerified': False}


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
    parser.add_argument('--division', choices=DIVISIONS + WORLD, action='append')
    parser.add_argument('--catalogue-only', action='store_true')
    parser.add_argument('--check-fixtures', action='store_true', help='Opt in to one request per listed competition, no retries')
    args = parser.parse_args()
    if args.check_fixtures and not args.catalogue_only:
        parser.error('--check-fixtures requires --catalogue-only')
    if args.catalogue_only:
        print(json.dumps(live_catalog(args.check_fixtures, as_of=args.as_of), indent=2))
        return 0
    end = args.as_of.year - int(args.as_of.month < 7)
    if not 1993 <= args.from_season <= end:
        parser.error('Invalid starting season')
    report = {}
    for division in dict.fromkeys(args.division or DIVISIONS + WORLD):
        rows, sources, skipped = (collect_world(division, args.from_season, args.cache)
                                  if division in WORLD else collect(division, args.from_season, end, args.cache))
        report[division] = {'status': 'unavailable' if not sources else 'partial' if skipped else 'available',
                            'matchesDownloaded': len(rows), 'sources': sources, 'unavailableSeasons': skipped,
                            **evaluate(rows, args.as_of)}
    print(json.dumps({'protocol': 'public-europe-history-audit-1', 'asOf': args.as_of.isoformat(),
                      'historicalOnly': True,
                      'notCovered': {
                                     'CL': 'Cup format', 'EC': 'European Championship cup format',
                                     'CLI': 'Cup format', 'WC': 'Cup format'},
                      'divisions': report}, indent=2, allow_nan=False))
    return 0 if any(r['compared'] for r in report.values()) else 1


if __name__ == '__main__':
    raise SystemExit(main())
