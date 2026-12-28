"""Matched 1X2 and draw evaluation. One shared calendar-week bootstrap per cohort."""
from collections import Counter
from datetime import date

import numpy as np

from research.league_audit.review import estimates, interval, resampling
from research.league_audit.scoring import binary_losses, outcome_scores
from . import PLAN, fixture_hash
from .models import adjust, enough, inputs, sample, shifts

BROAD = ('v1','common','partial')
MATCHED = (*BROAD,'league')
LOSSES = tuple(PLAN['losses'])
METRICS = (*LOSSES,*PLAN['reliability'],'drawBias')


def blocks(rows):
    return resampling(np.array([(date.fromisoformat(r['date']).toordinal()-1)//7 for r in rows]))


def resampled_metrics(p, y, loss, block):
    """ECE is nonlinear. Sum signed errors inside each bin of each replicate first."""
    if block is None:
        return None
    bins = PLAN['bins']
    residuals = p-np.eye(3)[y]
    by_class = []
    for k in range(3):
        errors = np.zeros((len(y),bins))
        index = np.minimum((p[:,k]*bins).astype(int),bins-1)
        errors[np.arange(len(y)),index] = residuals[:,k]
        by_class.append(np.abs(estimates(errors,block)).sum(axis=1))
    bias = estimates(residuals[:,1:2],block)[:,0]
    return np.column_stack((estimates(loss,block), by_class[1], np.mean(by_class,axis=0),
                            np.abs(bias), bias))


def scores(p, y, block):
    summary, joint = outcome_scores(p,y)
    draw = binary_losses(p[:,1],y == 1)
    calibration = summary['calibration']
    bias = float((p[:,1]-(y==1)).mean())
    losses = np.column_stack((draw,joint))
    replicates = resampled_metrics(p,y,losses,block)
    result = dict(zip(LOSSES,losses.mean(axis=0).tolist(),strict=True))
    result.update(drawECE=calibration['draw']['ece'], ece=summary['ece'], absDrawBias=abs(bias),
                  drawBias=bias, calibration=calibration,
                  drawBiasInterval95=interval(replicates[:,-1]) if replicates is not None else None)
    return result, replicates


def cohort(rows, model, methods):
    counts = sample(rows)
    result = dict(**counts, fixtureSha256=fixture_hash(rows), models={}, paired={}, fallback=0,
                  sufficient=enough(counts,PLAN['minimum']['league']))
    if not rows:
        return result
    if model['before'] != PLAN['refitBefore'] or counts['first'] < PLAN['periods']['stability'][0]:
        raise ValueError('Calibration/evaluation overlap')
    p,y = inputs(rows)
    local = [shifts(model,r['league']) for r in rows]
    result['fallback'] = sum(not v['localPartial'] for v in local)
    reps = blocks(rows)
    baseline, reference = scores(p,y,reps)
    result['models']['v1'] = baseline
    for method in methods[1:]:
        values = [v[method] for v in local]
        if None in values:
            raise ValueError('Unfitted specialist in matched cohort')
        score, bootstrap = scores(adjust(p,values),y,reps)
        result['models'][method] = score
        result['paired'][method] = {
            key:dict(delta=score[key]-baseline[key],
                     interval95=interval(bootstrap[:,j]-reference[:,j]) if reference is not None else None)
            for j,key in enumerate(METRICS)}
    return result


def split(rows, model):
    valid = [r for r in rows if 'v1' in r]
    missing = Counter(r['reason'] for r in rows if 'v1' not in r)
    if any('reason' in r for r in valid):
        raise ValueError('Both a forecast and an exclusion')
    matched = [r for r in valid if shifts(model,r['league'])['league'] is not None]
    return dict(results=len(rows), missingV1=dict(missing), noSpecialist=len(valid)-len(matched),
                broad=cohort(valid,model,BROAD), matched=cohort(matched,model,MATCHED))


def macro(leagues, population):
    supported = [g[population] for g in leagues.values() if g[population]['sufficient']]
    if not supported:
        return dict(supportedLeagues=0, methods={})
    methods = {}
    for method in supported[0]['paired']:
        deltas = [g['paired'][method] for g in supported]
        wins = sum(all(d[k]['delta'] < 0 for k in LOSSES[:2]) for d in deltas)
        losses = sum(all(d[k]['delta'] > 0 for k in LOSSES[:2]) for d in deltas)
        methods[method] = dict(bothLower=wins, bothHigher=losses, other=len(supported)-wins-losses,
            delta={k:float(np.mean([d[k]['delta'] for d in deltas])) for k in METRICS})
    return dict(supportedLeagues=len(supported),methods=methods)


def halves(rows, model, bounds):
    start, end = map(date.fromisoformat,bounds)
    middle = (start+(end-start)//2).isoformat()
    periods = []
    for a,b in ((bounds[0],middle),(middle,bounds[1])):
        subset = [r for r in rows if a <= r['date'] < b and 'v1' in r]
        stats = cohort(subset,model,BROAD)
        periods.append(dict(start=a, endExclusive=b, n=stats['n'], fixtureSha256=stats['fixtureSha256'],
                            delta={k:m['delta'] for k,m in stats['paired'].get(PLAN['primary'],{}).items()}))
    return periods


def screen(total, parts, independent):
    primary = PLAN['primary']
    broad = total['broad']
    pairs = broad['paired'].get(primary,{})
    matched = total['matched']['paired'].get(primary,{})
    macro_results = broad['macro']
    comparison = macro_results['methods'].get(primary,{})
    supported = macro_results['supportedLeagues']
    checks = dict(
        independent=independent,
        sample=enough({**broad,'supportedLeagues':supported},PLAN['minimum']['confirmation']),
        allLossIntervals=all(pairs.get(k,{}).get('interval95') is not None
                             and pairs[k]['interval95'][1]<0 for k in LOSSES),
        allCalibration=all(pairs.get(k,{}).get('delta',0)<0 for k in PLAN['reliability']),
        bothHalves=len(parts)==2 and all(part['delta'].get(k,0)<0 for k in LOSSES for part in parts),
        matched=all(matched.get(k,{}).get('delta',0)<0 for k in LOSSES),
        macro=all(comparison.get('delta',{}).get(k,0)<0 for k in LOSSES),
        share=supported>0 and comparison.get('bothLower',0)/supported>=PLAN['minimum']['agreementShare'])
    return dict(checks=checks, passed=all(checks.values()), automaticPromotion=False)


def evaluate(groups, model, bounds):
    """The only inputs in this study are reconstructions, never prospective forecasts."""
    if any(r['league']!=code or not bounds[0]<=r['date']<bounds[1] or r['date']!=r['kickoff'][:10]
           for code,group in groups.items() for r in group):
        raise ValueError('Row outside its league or period')
    rows = [r for code in sorted(groups) for r in groups[code]]
    if len(rows)!=len({(r['league'],r['id']) for r in rows}):
        raise ValueError('Duplicate fixture')
    by_league = {code:split(group,model) for code,group in sorted(groups.items())}
    total = split(rows,model)
    for name in ('broad','matched'):
        total[name]['macro'] = macro(by_league,name)
    parts = halves(rows,model,bounds)
    return dict(bounds=bounds, total=total, byLeague=by_league, halves=parts,
                screen=screen(total,parts,independent=False))
