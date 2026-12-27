"""Build the replay from two local snapshots. Requires no provider credentials."""
import argparse
from datetime import datetime, timedelta
import gzip
from hashlib import sha256
import json
from pathlib import Path
import subprocess

from research.models import LearnedPoisson
from . import PLAN, PLAN_SHA, ROOT, digest
from .sources import CHARTS, OPEN, load_charts, load_openfootball

SOURCES = {'charts': (load_charts, CHARTS), 'openfootball': (load_openfootball, OPEN)}
DEPENDENCIES = ('research/league_audit/__init__.py', 'research/league_audit/sources.py',
                'research/league_audit/replay.py', 'research/models.py', 'research/data.py',
                'research/league_coverage.py', 'scripts/replay_league_audit.mjs',
                'worker/index.mjs', 'worker/goal-market-quality.mjs', 'forecast-markets.js',
                'forecast-display.js')


def inputs_hash():
    return digest({p: sha256((ROOT/p).read_bytes()).hexdigest() for p in DEPENDENCIES})


def write_gzip(path, obj):
    data = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    with path.open('wb') as raw, gzip.GzipFile(fileobj=raw, filename='', mode='wb', mtime=0) as f:
        f.write(data)
    return sha256(path.read_bytes()).hexdigest()


def worker_replay(results, date_only):
    games = [dict(kickoff=g.kickoff, season=g.season, home=g.home, away=g.away,
                  result=[g.home_goals, g.away_goals]) for g in results]
    response = subprocess.run(['node', 'scripts/replay_league_audit.mjs'], cwd=ROOT,
                              input=json.dumps({'games': games, 'dateOnly': date_only}).encode(),
                              stdout=subprocess.PIPE, check=True)
    return json.loads(response.stdout)


def cutoff_for(game, date_only):
    if date_only:
        return game.day - timedelta(days=PLAN['dateOnlyMinimumGapDays'])
    return datetime.fromisoformat(game.kickoff) - timedelta(
        hours=PLAN['hoursBeforeKickoff']+PLAN['finishSafetyHours'])


def timestamp(game, date_only):
    return game.day if date_only else datetime.fromisoformat(game.kickoff)


def replay_league(league, date_only):
    results = league.results
    output = worker_replay(results, date_only)
    rows = []
    candidate = LearnedPoisson(**PLAN['learned'])
    fitted_at, failure = None, None
    times = [timestamp(g, date_only) for g in results]
    available = 0
    for i, (game, forecast) in enumerate(zip(results, output['rows'], strict=True)):
        if forecast['id'] != i+1:
            raise ValueError('Forecast order changed')
        day = game.day.isoformat()
        row = dict(league=league.code, date=day, kickoff=game.kickoff, **forecast)
        rows.append(row)
        if 'reason' in row:
            continue
        cutoff = cutoff_for(game, date_only)
        if not 1 <= row['latest'] <= i or times[row['latest']-1] > cutoff:
            raise ValueError('Future Worker input')
        row.update(actual=game.outcome, result=[game.home_goals, game.away_goals])
        if day < PLAN['stability'][0]:
            continue
        # Fit once for each new information set and target date. Give the
        # learned model only results admissible at this fixture's own cutoff.
        while available < i and times[available] <= cutoff:
            available += 1
        if fitted_at != (game.day, available):
            fitted_at = (game.day, available)
            window_start = game.day - timedelta(days=candidate.window_days)
            prior = [g for g in results[:available] if g.day >= window_start]
            failure = 'learned_under_100' if len(prior) < 100 else None
            if not failure:
                try:
                    candidate.fit(prior, game.day)
                except (RuntimeError, FloatingPointError):
                    failure = 'learned_not_converged'
                if not failure and (not candidate.fit_info['converged']
                                    or candidate.fit_info['training_games'] != len(prior)
                                    or candidate.fit_info['latest_training_date'] != prior[-1].day.isoformat()):
                    raise ValueError('Unexpected LearnedPoisson training window')
        if failure:
            row['learnedReason'] = failure
        else:
            answer = candidate.predict(game.home, game.away, game.day)
            row.update(learned=answer['probabilities'].tolist(), learnedLatest=available,
                       learnedTraining=candidate.fit_info['training_games'],
                       unseenTeams=len(answer['unseen_teams']))
    return output['eventIds'], rows


def build(source, root, output):
    load, mapping = SOURCES[source]
    leagues = load(root)
    output.mkdir(parents=True, exist_ok=True)
    manifest = dict(protocol=PLAN['protocol'], planSha256=PLAN_SHA, dependenciesSha256=inputs_hash(),
                    source=source, attribution=PLAN['sources'][source], leagues={})
    for i, (code, league) in enumerate(sorted(leagues.items()), 1):
        ids, rows = replay_league(league, source == 'openfootball')
        if ids != manifest.setdefault('eventIds', ids):
            raise ValueError('Inconsistent binary events')
        path = output/(code+'.json.gz')
        manifest['leagues'][code] = {**league.describe(mapping), 'replaySha256': write_gzip(path, rows)}
        print(f'{source:12} {i:3}/{len(leagues)} {code:16} {len(rows):5} valid results', flush=True)
    (output/'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2,
                                                   sort_keys=True, allow_nan=False)+'\n')


def read_manifest(source, directory):
    info = json.loads((directory/'manifest.json').read_bytes())
    if (info['source'] != source or info['planSha256'] != PLAN_SHA or info['dependenciesSha256'] != inputs_hash()
            or info['attribution'] != PLAN['sources'][source]):
        raise ValueError('Replay inputs changed, rebuild the offline replay')
    return info


def read_league(directory, code, info):
    raw = (directory/(code+'.json.gz')).read_bytes()
    if sha256(raw).hexdigest() != info['replaySha256']:
        raise ValueError('Unexpected replay checksum: ' + code)
    rows = json.loads(gzip.decompress(raw))
    if len(rows) != info['accepted'] or any(r['league'] != code for r in rows):
        raise ValueError('Wrong league or number of fixtures')
    return rows


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', choices=SOURCES, required=True)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    build(args.source, args.root, args.output/args.source)
