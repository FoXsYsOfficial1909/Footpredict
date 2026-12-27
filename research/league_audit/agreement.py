"""Post-hoc source consistency check. Never pool results or replace a score with its peer."""
import argparse
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
import json
from pathlib import Path

from . import PLAN, PLAN_FILE, PLAN_SHA, digest
from .crosscheck import check_league
from .draws import draw_report
from .outcomes import evaluate
from .replay import SOURCES, read_league, read_manifest, replay_league
from .report import write_json
from .review import artifacts
from .secondary import summarize

NAMES_FILE = PLAN_FILE.parent/'source-names.json'
NAMES_SHA = 'a0dd209957b4be9735f6f4705b97246e2049be063ac69c4be9198f8b2557e958'


def match_fixtures(charts, other, names):
    """Use season, participants and day, before looking at either label."""
    if len(set(names.values())) != len(names):
        raise ValueError('Team correspondence must be one-to-one within a competition')
    by_key = defaultdict(list)
    for i, g in enumerate(charts):
        by_key[g.season,g.day,g.home,g.away].append(i)
    proposed, reverse = defaultdict(list), defaultdict(list)
    for j, g in enumerate(other):
        if g.home not in names or g.away not in names:
            raise ValueError('Team missing in a shared season')
        for offset in (-1,0,1):
            key = g.season, g.day+timedelta(days=offset), names[g.home], names[g.away]
            for i in by_key.get(key, []):
                proposed[j].append(i)
                reverse[i].append(j)
    return [(i,j) for i, js in sorted(reverse.items()) for j in js if len(js)==1 and len(proposed[j])==1]


def compare(original, mapping):
    removed = {key:defaultdict(set) for key in SOURCES}
    report = {}
    if len({v['chartsCode'] for v in mapping.values()}) != len(mapping):
        raise ValueError('Division mapping must be unique')
    for code,spec in sorted(mapping.items()):
        cc = spec['chartsCode']
        left, right = original['charts'][cc].results, original['openfootball'][code].results
        seasons = {r.season for r in left} & {r.season for r in right}
        a,b = ([r for r in data if r.season in seasons] for data in (left,right))
        pairs = match_fixtures(a,b,spec['teams'])
        outcome_changes, shifted, disagreements = 0,0,[]
        for i,j in pairs:
            x,y = a[i],b[j]
            shifted += x.day != y.day
            if (x.home_goals,x.away_goals) != (y.home_goals,y.away_goals):
                removed['charts'][cc].add(x.key)
                removed['openfootball'][code].add(y.key)
                outcome_changes += x.outcome != y.outcome
                disagreements.append((x.key,y.key))
        report[code] = dict(chartsCode=cc, seasons=sorted(seasons), charts=len(a), openfootball=len(b),
                            pairs=len(pairs), differentDays=shifted, differentScore=len(disagreements),
                            differentOutcome=outcome_changes, excludedIdentitySha256=digest(disagreements))
    return report, removed


def filtered(source, original, excluded, directory):
    manifest = read_manifest(source,directory)
    rows = {}
    for code, meta in sorted(manifest['leagues'].items()):
        league = original[code]
        if league.describe(SOURCES[source][1])['acceptedSha256'] != meta['acceptedSha256']:
            raise ValueError('Source and replay differ')
        if not excluded.get(code):
            rows[code] = read_league(directory,code,meta)
            continue
        kept = [g for g in league.results if g.key not in excluded[code]]
        if len(kept)+len(excluded[code]) != len(league.results):
            raise ValueError('Exclusion identity mismatch')
        copy = replace(league, results=kept, issues=Counter(league.issues))
        copy.issues['disputed_score'] += len(excluded[code])
        copy.validate()
        ids, rows[code] = replay_league(copy,source=='openfootball')
        if ids != manifest['eventIds']:
            raise ValueError('Unexpected card events')
        check_league(copy.results, rows[code], ids, source=='openfootball')
    return rows,manifest['eventIds']


def audit(charts_root, openfootball_root, replay, compare_only=False, draw_output=None, reports=None):
    raw = NAMES_FILE.read_bytes()
    if sha256(raw).hexdigest() != NAMES_SHA:
        raise ValueError('Unexpected team mapping version')
    data = {'charts':SOURCES['charts'][0](charts_root),'openfootball':SOURCES['openfootball'][0](openfootball_root)}
    matches,removed = compare(data,json.loads(raw))
    overall = {k:sum(m[k] for m in matches.values()) for k in
               ('charts','openfootball','pairs','differentScore','differentOutcome','differentDays')}
    print('Shared seasons',overall,flush=True)
    for name, m in matches.items():
        print(name, m['chartsCode'], m['pairs'], m['differentScore'], m['differentOutcome'], flush=True)
    result = dict(exploratory=True, planSha256=PLAN_SHA, mappingSha256=NAMES_SHA, totals=overall, divisions=matches)
    if compare_only:
        return result
    draws = dict(exploratory=True, planSha256=PLAN_SHA, mappingSha256=NAMES_SHA)
    for source in SOURCES:
        if draw_output:
            manifest, original_models, reference, _ = artifacts(reports/source,source)
            if manifest != read_manifest(source,replay/source):
                raise ValueError('Primary report and replay differ')
            full = {c: read_league(replay/source,c,m) for c,m in manifest['leagues'].items()}
            draws[source] = {'primary': draw_report(full,original_models,reference)}
            del full, reference, _
        groups,ids = filtered(source,data[source],removed[source],replay/source)
        # Always refit the common and local corrections, even if only one
        # division's historic labels were affected by a disagreement.
        models,periods,screen = evaluate(groups,source)
        if draw_output:
            draws[source]['sensitivity'] = draw_report(groups,models,periods)
        by_period = {}
        for name,period in periods.items():
            total = period['total']
            compact = {}
            for pop in ('eligible','matched'):
                cohort = total[pop]
                methods = {k:{metric:m[metric] for metric in ('brier','logloss','ece')}
                           for k,m in cohort['models'].items()}
                compact[pop] = {**{k:cohort[k] for k in ('n','days','weeks','fixtureSha256','paired')},
                                'leagues':cohort['macro']['leagues'],'models':methods}
            start,end = PLAN[name]
            valid = [r for code in sorted(groups) for r in groups[code] if start<=r['date']<end and 'v1' in r]
            extras = summarize(valid,ids)
            if extras['fixtureSha256'] != compact['eligible']['fixtureSha256']:
                raise ValueError('Sensitivity changed the set of scored fixtures')
            compact['events'] = {key:event['paired'] for key,event in extras['events'].items()}
            compact['score'] = extras['score'].get('paired')
            by_period[name] = compact
        result[source] = dict(periods=by_period,screen=screen,trainingSha256=models['trainingSha256'],
                              trainingRows=models['common']['trainingRows'],
                              replayed=sum('v1' in r for rows in groups.values() for r in rows),
                              accepted=sum(len(g) for g in groups.values()))
    if draw_output:
        write_json(draw_output,draws)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--charts', type=Path, required=True)
    parser.add_argument('--openfootball', type=Path, required=True)
    parser.add_argument('--replay', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--compare-only', action='store_true')
    parser.add_argument('--draw-output', type=Path)
    parser.add_argument('--reports', type=Path, default=PLAN_FILE.parent)
    args = parser.parse_args()
    if args.draw_output and args.compare_only:
        parser.error('Draw scores require full sensitivity evaluation')
    report = audit(args.charts,args.openfootball,args.replay,args.compare_only,args.draw_output,args.reports)
    write_json(args.output,report)
