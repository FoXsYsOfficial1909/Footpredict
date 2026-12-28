"""Post-hoc draw reliability diagnostic with group membership held at v1."""
import argparse
import json
from pathlib import Path

import numpy as np

from research.league_audit.crosscheck import require
from research.league_audit.report import write_json
from research.league_audit.review import estimates, interval
from research.league_audit.scoring import reliability
from . import PLAN, PLAN_SHA, REPORT, between, fixture_hash, verified
from .historical import INVENTORY, frozen
from .later import replay, verify
from .linkage import linked
from .metrics import BROAD, MATCHED, blocks
from .models import adjust, inputs, shifts
from .overlap import audit_overlap
from .prepare import read_groups
from .verify import ORDER, REPORT_HASHES, interval as check_interval, near, read_reports

DESIGN = 'd6d48748d684fbeeb679fb049e6916f721676c5e23fba36850250a2839135af5'
RESULT = '462116738cc2ec5e7bab4be77a82d14d2d9b0974bdd3e52c3aab371da91684da'
BINS = PLAN['bins']


def memberships(p):
    return np.minimum((p*BINS).astype(int),BINS-1)


def fixed_groups(p, y, original, block):
    """Aggregate errors *before* taking absolute values, including in each resample."""
    change = memberships(p)-original
    residual = np.zeros((len(p),BINS))
    residual[np.arange(len(p)),original] = p-y
    counts = np.bincount(original,minlength=BINS)
    sums = np.bincount(original,weights=p,minlength=BINS)
    hits = np.bincount(original,weights=y,minlength=BINS)
    rows = [dict(n=int(n), hits=int(h), observed=float(h/n) if n else None,
                 predicted=float(s/n) if n else None)
            for n,h,s in zip(counts,hits,sums,strict=True)]
    risk = float(np.abs(residual.sum(axis=0)).sum()/len(p))
    near(risk,float(np.abs(sums-hits).sum()/len(p)))
    replicas = np.abs(estimates(residual,block)).sum(axis=1) if block is not None else None
    return dict(bins=rows, up=int((change>0).sum()), down=int((change<0).sum()),
                own=reliability(p,y)['ece'], fixed=risk), replicas


def study(rows, model, methods, expected):
    require(fixture_hash(rows)==expected['fixtureSha256'] and len(rows)==expected['n'],
            'Wrong fixture set for draw grouping')
    output = {name:expected[name] for name in ('n','weeks','draws','fixtureSha256')}
    output['methods'] = {}
    if not rows:
        return output
    p, actual = inputs(rows)
    y = actual==1
    require(int(y.sum())==expected['draws'], 'Different target labels')
    fixed = memberships(p[:,1])
    local = [shifts(model,r['league']) for r in rows]
    block = blocks(rows)
    for method in methods:
        q = p if method=='v1' else adjust(p,[r[method] for r in local])
        entry, boot = fixed_groups(q[:,1],y,fixed,block)
        near(entry['own'],expected['models'][method]['drawECE'])
        if method=='v1':
            base,reference = entry['own'],boot
            near(entry['fixed'],base)
        else:
            entry.update(deltaFixed=entry['fixed']-base,deltaOwn=entry['own']-base,
                         regrouping=entry['own']-entry['fixed'],
                         interval95=interval(boot-reference) if boot is not None else None)
        output['methods'][method] = entry
    return output


def late_rows(charts,openfootball,saved):
    groups = linked(charts,openfootball)
    require(audit_overlap(groups)==saved['overlap'], 'Late calendar changed')
    response = replay(groups)
    variants = {name:[] for name in ORDER['openligadb']}
    for code,group in sorted(groups.items()):
        for key in ('withPrior','currentOnly'):
            rows,stats = verify(group,response[code][key],key=='withPrior')
            require(stats==saved['coverage'][code][key], 'Changed late input set')
            variants[key].extend(rows)
    valid = {(r['league'],r['id']) for r in variants['currentOnly'] if 'v1' in r}
    variants['priorOnCommon'] = [r for r in variants['withPrior'] if (r['league'],r['id']) in valid]
    return variants


def checked_groups(saved,root=REPORT):
    verified(REPORT/'bin-check.md',DESIGN)
    data = json.loads(verified(root/'bin-check.json',RESULT))
    require(data['postHoc'] and not data['automaticPromotion'] and data['designSha256']==DESIGN and
            data['planSha256']==PLAN_SHA and data['reportSha256']==REPORT_HASHES, 'Unexpected diagnostic')
    for source,periods in ORDER.items():
        for name in periods:
            for scope in ('broad','matched'):
                s = data['sources'][source][name][scope]
                primary = saved[source]['periods'][name]['total'][scope]
                require(all(s[k]==primary[k] for k in ('fixtureSha256','n','draws','weeks')) and
                        s['methods'].keys()==primary['models'].keys(), 'Unmatched diagnostic')
                for method,item in s['methods'].items():
                    base = primary['models']['v1']
                    original = base['calibration']['draw']['bins']
                    error = 0.
                    average = 0.
                    for before,after in zip(original,item['bins'],strict=True):
                        require((before['n'],before['hits'],before['observed'])==
                                (after['n'],after['hits'],after['observed']), 'Different group identities')
                        require((after['predicted'] is None)==(after['n']==0), 'Empty group mismatch')
                        total = (after['predicted'] or 0)*after['n']
                        average += total
                        error += abs(total-after['hits'])
                    near(average/s['n'],primary['models'][method]['calibration']['draw']['meanProbability'])
                    near(item['fixed'],error/s['n'])
                    near(item['own'],primary['models'][method]['drawECE'])
                    require(0<=item['up']<=s['n']-item['down']<=s['n'], 'Invalid transition counts')
                    if not item['up']+item['down']:
                        near(item['fixed'],item['own'])
                    if method!='v1':
                        near(item['deltaFixed'],item['fixed']-base['drawECE'])
                        near(item['deltaOwn'],item['own']-base['drawECE'])
                        near(item['regrouping'],item['own']-item['fixed'])
                        check_interval(item['interval95'],s['weeks']>=PLAN['bootstrap']['minWeeks'])
    return data['sources']


def run(charts,openfootball,clean,output):
    verified(REPORT/'bin-check.md',DESIGN)
    verified(clean/'inventory.json',INVENTORY)
    saved = read_reports()
    data = dict(postHoc=True, automaticPromotion=False, planSha256=PLAN_SHA, designSha256=DESIGN,
                reportSha256=REPORT_HASHES, sources={})
    for source,periods in ORDER.items():
        if source=='openligadb':
            model = frozen('charts')
            rows = late_rows(charts,openfootball,saved[source])
        else:
            model = frozen(source)
            groups = read_groups(source,clean)
            rows = {name:[r for code in sorted(groups) for r in groups[code]
                          if between(r,PLAN['periods'][name])] for name in periods}
        results = data['sources'][source] = {}
        for name in periods:
            expected = saved[source]['periods'][name]['total']
            broad = [r for r in rows[name] if 'v1' in r]
            matched = [r for r in broad if shifts(model,r['league'])['league'] is not None]
            results[name] = dict(broad=study(broad,model,BROAD,expected['broad']),
                                 matched=study(matched,model,MATCHED,expected['matched']))
    output.mkdir(parents=True,exist_ok=True)
    print(write_json(output/'bin-check.json',data))


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('charts','openfootball','clean','output'):
        parser.add_argument('--'+key,type=Path,required=True)
    run(**vars(parser.parse_args()))
