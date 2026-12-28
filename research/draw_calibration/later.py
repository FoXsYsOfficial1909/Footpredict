"""Check the later, non-overlapping fragment through the original Worker, never D1."""
import argparse
from datetime import datetime, timedelta
import json
from pathlib import Path
import subprocess

import numpy as np

from research.league_audit import ROOT
from research.league_audit.crosscheck import OUTCOMES, distribution, require, same
from research.league_audit.replay import write_gzip
from . import PLAN_SHA, digest
from .historical import FROZEN, frozen
from .linkage import linked, INPUTS_SHA, LINKS_SHA
from .metrics import evaluate
from .overlap import BOUNDS, OVERLAP_SHA, audit_overlap, target


def replay(groups):
    batch = {k:{name:g[name] for name in ('current','prior')} for k,g in groups.items()}
    answer = subprocess.run(['node','scripts/replay_draw_late.mjs'],cwd=ROOT,check=True,
        input=json.dumps(dict(groups=batch,bounds=BOUNDS)).encode(), stdout=subprocess.PIPE)
    return json.loads(answer.stdout)


def expected(target, history):
    """Independent reproduction from UTC dates, observed labels and per-side history."""
    h = np.array([t['home']==target['home'] for t in history],dtype=bool)
    a = np.array([t['away']==target['away'] for t in history],dtype=bool)
    if len(history)<15 or h.sum()<2 or a.sum()<2:
        return ('league_under_15' if len(history)<15 else 'both_sides_under_2' if h.sum()<2 and a.sum()<2
                else 'home_under_2' if h.sum()<2 else 'away_under_2'),None
    start = datetime.fromisoformat(target['kickoff'])
    weights = np.array([(1. if t['season']==2026 else .35)*
        2**(-(start-datetime.fromisoformat(t['kickoff'])).total_seconds()/(120*86400)) for t in history])
    if weights.sum()<.01:
        return 'low_weight',None
    home,away = np.asarray([r['result'] for r in history]).T
    rates = []
    for goals in (home,away):
        mean = np.average(goals,weights=weights)
        if mean<.25:
            return 'low_goal_mean',None
        side = [(np.dot(goals[m],weights[m])+5*mean)/(weights[m].sum()+5) for m in (h,a)]
        rates.append(np.clip(side[0]*side[1]/mean,.05,5.))
    return None,distribution(rates)@OUTCOMES


def verify(group, projections, use_prior):
    candidates = [r for r in group['current'] if target(r)]
    history = (group['prior'] if use_prior else [])+group['current']
    output, population = [], []
    stats = dict(targets=len(candidates), noCurrentHistory=0, delayedTargets=0, delayedUses=0,
                 priorOnlyForecasts=0, currentHistoryCounts=[])
    for r, prediction in zip(candidates,projections,strict=True):
        now = datetime.fromisoformat(r['kickoff'])-timedelta(days=1)
        finished = [m for m in history if datetime.fromisoformat(m['kickoff'])+timedelta(hours=4)<=now]
        available = [m for m in finished if m['season']==2025 or datetime.fromisoformat(m['updated'])<=now]
        ids = [m['id'] for m in available]
        require(prediction['id']==r['id'] and r['id'] not in ids and len(set(ids))==len(ids)
                and prediction['inputIds']==ids, 'Mismatched late Worker history')
        population.append((r['id'],ids))
        reason, probability = expected(r,available)
        delayed = len(finished)-len(available)
        require(prediction['delayed']==delayed, 'Incorrect delay filter')
        stats['delayedTargets'] += int(delayed>0)
        stats['delayedUses'] += delayed
        current = sum(t['season']==2026 for t in available)
        stats['currentHistoryCounts'].append(current)
        stats['noCurrentHistory'] += int(current==0)
        row = {k:r[k] for k in ('id','date','kickoff','league')}
        if probability is None:
            require(prediction.get('reason')==reason and 'v1' not in prediction,'Coverage changed')
            row['reason'] = reason
        else:
            require('reason' not in prediction,'Unexpected exclusion')
            same(prediction['v1'],probability,'Late v1 differs from the independent Poisson check')
            stats['priorOnlyForecasts'] += int(current==0)
            h,a = r['result']
            row.update(v1=prediction['v1'],actual=0 if h>a else 2 if h<a else 1)
        output.append(row)
    current_n = stats.pop('currentHistoryCounts')
    stats.update(historySha256=digest(population), minCurrent=min(current_n,default=None),
                 maxCurrent=max(current_n,default=None))
    return output,stats


def run(charts, openfootball, output):
    groups = linked(charts,openfootball)
    overlap = audit_overlap(groups)
    answer = replay(groups)
    if groups.keys()!=answer.keys():
        raise ValueError('Changed competition set')
    parameters = frozen('charts')
    variants, available = {}, {}
    coverage = {code:dict(g['coverage']) for code,g in groups.items()}
    for variant in ('withPrior','currentOnly'):
        subset = {}
        for code,group in groups.items():
            subset[code], coverage[code][variant] = verify(group,answer[code][variant],variant=='withPrior')
            require(digest(sorted(r['id'] for r in subset[code]))==overlap[code]['targetSha256'],
                    'Unexpected evaluation target')
        available[variant] = subset
        variants[variant] = evaluate(subset, parameters, BOUNDS)
        total = variants[variant]['total']
        print(variant,'targets',total['results'],'v1',total['broad']['n'],
              'matched',total['matched']['n'],'draws',total['broad']['draws'],flush=True)
    # Descriptive follow-up after observing unequal coverage. Do not compare
    # the effects of the two histories across different evaluation cohorts.
    same_targets = {}
    for code in groups:
        same_targets[code] = []
        for prior, current in zip(available['withPrior'][code],available['currentOnly'][code],strict=True):
            require((prior['id'],prior['kickoff'])==(current['id'],current['kickoff']),'Different targets')
            if 'v1' in current:
                require(current['actual']==prior.get('actual'),'Inconsistent common target')
                same_targets[code].append(prior)
    matched = variants['priorOnCommon'] = evaluate(same_targets, parameters, BOUNDS)
    for population in ('broad','matched'):
        require(matched['total'][population]['fixtureSha256']==
                variants['currentOnly']['total'][population]['fixtureSha256'],'Unmatched history comparison')
    fields = dict(planSha256=PLAN_SHA, modelSha256=FROZEN['charts'], inputsSha256=INPUTS_SHA,
                  linksSha256=LINKS_SHA, source='openligadb', periods=variants, coverage=coverage,
                  overlapSha256=OVERLAP_SHA, overlap=overlap, outsideKnownProjectTargets=True,
                  retrospective=True, previouslyReviewed=True, independentConfirmation=False,
                  postHoc=['project-overlap-1','priorOnCommon'],
                  automaticPromotion=False)
    output.mkdir(parents=True,exist_ok=True)
    print(write_gzip(output/'openligadb.json.gz',fields))


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('charts','openfootball','output'):
        parser.add_argument('--'+key,type=Path,required=True)
    run(**vars(parser.parse_args()))
