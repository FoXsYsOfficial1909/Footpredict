"""Independent scalar verification of fitted shifts, losses and paired week intervals.

Shares the input preparation and Worker projections. The adjustments, scoring,
ISO calendar, aggregation and interpolated order statistics are separate from
the implementation producing the reports.
"""
import argparse
from collections import Counter
from datetime import date
import gzip
import json
from math import exp, fsum, log
from pathlib import Path

import numpy as np

from research.league_audit.crosscheck import require
from . import REPORT, fixture_hash, verified
from .historical import INVENTORY
from .later import replay
from .linkage import linked
from .verify import REPORT_HASHES


def near(a,b):
    require(abs(a-b)<1e-11, 'Scalar verification mismatch')


def shift(p,b):
    home,draw,away = p
    draw *= exp(b)
    scale = fsum((home,draw,away))
    return home/scale,draw/scale,away/scale


def check_fit(groups, model):
    # The fitted objective is strictly convex. Its derivative vanishes inside
    # the interval or has the constrained optimum's required sign at an edge.
    def optimum(rows, b, center, precision):
        gradient = fsum(shift(g['v1'],b)[1]-(g['actual']==1) for g in rows) + precision*(b-center)
        require(-.5<=b<=.5 and (abs(gradient)<1e-8 or (b==-.5 and gradient>=0) or
                (b==.5 and gradient<=0)), 'Incorrect fitted shift')

    early = {k:[g for g in rows if 'v1' in g and g['date']<'2024-12-29'] for k,rows in groups.items()}
    training = [g for k in sorted(early) for g in early[k]]
    require(fixture_hash(training)==model['fixtureSha256'], 'Different training sample')
    optimum(training,model['common'],0.,1)
    for league,group in early.items():
        if not group:
            require(league not in model['leagues'], 'Unexpected fitted league')
            continue
        fit = model['leagues'][league]
        if fit['localPartial']:
            optimum(group,fit['partial'],model['common'],model['precision'])
        else:
            near(fit['partial'],model['common'])
        if fit['league'] is not None:
            optimum(group,fit['league'],0.,1)


def measures(values):
    # Columns 5–34 hold signed errors in ten bins for each outcome.
    bins = np.abs(values[:,5:]).reshape(len(values),3,10)
    return dict(drawBrier=values[:,0],drawLogLoss=values[:,1],brier=values[:,2],
                logLoss=values[:,3],drawBias=values[:,4],absDrawBias=abs(values[:,4]),
                drawECE=bins[:,1].sum(axis=1),ece=bins.sum(axis=(1,2))/3)


def interval_check(values, bounds):
    ordered = sorted(values)
    for p,bound in zip((.025,.975),bounds,strict=True):
        raw = p*(len(ordered)-1)
        i = int(raw)
        near(bound,ordered[i]+(raw-i)*(ordered[i+1]-ordered[i]))


def cohort(rows, expected, model, methods, totals):
    require(len(rows)==expected['n'] and fixture_hash(rows)==expected['fixtureSha256'] and
            sum(g['actual']==1 for g in rows)==expected['draws'], 'Different scoring population')
    if not rows:
        return
    totals['cohorts'] += 1
    calendar = [tuple(date.fromisoformat(r['date']).isocalendar()[:2]) for r in rows]
    count = Counter(calendar)
    weeks = sorted(count)
    n = len(weeks)
    require(expected['weeks']==n and set(expected['models'])==set(methods) and
            methods[0]=='v1' and set(expected['paired'])==set(methods[1:]), 'Wrong week or method set')
    weights = None
    if n>=8:
        weights = np.random.default_rng(20261227).multinomial(n,[1/n]*n,size=2000)
        sizes = weights@np.array([count[w] for w in weeks])
    for key in methods:
        groups = {week:np.zeros(35) for week in weeks}
        for week,row in zip(calendar,rows,strict=True):
            p = row['v1']
            if key!='v1':
                local = model['leagues'].get(row['league'],{})
                p = shift(p,model['common'] if key=='common' else local.get(key,model['common']))
            y,x = row['actual'],p[1]
            group = groups[week]
            group[0] += (x-(y==1))**2 + (1-x-(y!=1))**2
            group[1] -= log(max(1e-12,x if y==1 else 1-x))
            group[2] += sum((q-(j==y))**2 for j,q in enumerate(p))
            group[3] -= log(max(1e-12,p[y]))
            group[4] += x-(y==1)
            for j,q in enumerate(p):
                group[5+j*10+min(9,int(q*10))] += q-(j==y)
        raw = np.array(list(groups.values()))
        points = measures(raw.sum(axis=0,keepdims=True)/len(rows))
        for metric,num in points.items():
            near(num[0],expected['models'][key][metric])
        if weights is not None:
            draws = measures((weights@raw)/sizes[:,None])
            interval_check(draws['drawBias'],expected['models'][key]['drawBiasInterval95'])
        else:
            require(expected['models'][key]['drawBiasInterval95'] is None, 'Unsupported bias interval')
        if key=='v1':
            reference = points
            baseline = draws if weights is not None else None
            continue
        totals['comparisons'] += 1
        require(expected['paired'][key].keys()==points.keys(), 'Incomplete metric set')
        for metric,pair in expected['paired'][key].items():
            near(pair['delta'],points[metric][0]-reference[metric][0])
            if weights is None:
                require(pair['interval95'] is None, 'Unsupported interval')
            else:
                interval_check(draws[metric]-baseline[metric],pair['interval95'])
                totals['pairedIntervals'] += 1


def late_data(charts,openfootball):
    groups = linked(charts,openfootball)
    predictions = replay(groups)
    variants = {name:{} for name in ('currentOnly','withPrior','priorOnCommon')}
    for code,g in groups.items():
        by_key = {key:{r['id']:r for r in rows if 'v1' in r} for key,rows in predictions[code].items()}
        for key,result in variants.items():
            result[code] = []
            selected = by_key['currentOnly' if key=='currentOnly' else 'withPrior']
            for event in g['current']:
                i = event['id']
                if i not in selected or (key=='priorOnCommon' and i not in by_key['currentOnly']):
                    continue
                home,away = event['result']
                result[code].append(dict(date=event['date'],league=code,id=i,kickoff=event['kickoff'],
                    v1=selected[i]['v1'],actual=1 if home==away else 0 if home>away else 2))
    return variants


def run(charts,openfootball,clean):
    inventory = json.loads(verified(clean/'inventory.json',INVENTORY))
    totals = Counter()
    for source,checksum in REPORT_HASHES.items():
        name = source+'.json.gz'
        data = json.loads(gzip.decompress(verified(REPORT/name,checksum)))
        parent = 'charts' if source=='openligadb' else source
        model = json.loads(verified(REPORT/(parent+'-model.json'),data['modelSha256']))['frozen']
        if source=='openligadb':
            late = late_data(charts,openfootball)
        else:
            rows_hash = inventory['sources'][source]['rowsSha256']
            original = json.loads(gzip.decompress(verified(clean/name,rows_hash)))
            check_fit(original,model)
        for phase,period in data['periods'].items():
            start,end = period['bounds']
            groups = late[phase] if source=='openligadb' else original
            broad = ('v1','common','partial')
            for scope,methods in (('broad',broad),('matched',(*broad,'league'))):
                all_rows = []
                for code in sorted(groups):
                    eligible = scope=='broad' or model['leagues'].get(code,{}).get('league') is not None
                    rows = [r for r in groups[code] if 'v1' in r and start<=r['date']<end] if eligible else []
                    cohort(rows,period['byLeague'][code][scope],model,methods,totals)
                    all_rows.extend(rows)
                cohort(all_rows,period['total'][scope],model,methods,totals)
        print(source,'checked',flush=True)
    print('PASS scalar recalculation',dict(totals))


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('charts','openfootball','clean'):
        parser.add_argument('--'+key,type=Path,required=True)
    run(**vars(parser.parse_args()))
