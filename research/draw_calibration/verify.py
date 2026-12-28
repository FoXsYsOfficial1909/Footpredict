"""Check stored metrics, populations, calibration bins and decision without a network."""
import gzip
import json
import math

from research.league_audit.crosscheck import require
from research.league_audit.scoring import wilson
from . import BASE, PLAN, PLAN_SHA, REPORT, digest, verified
from .historical import FROZEN, INVENTORY, check_reference, frozen
from .later import replay, verify
from .linkage import CATALOG, INPUTS_SHA, LINKS_SHA, duplicates, projected
from .metrics import BROAD, MATCHED, LOSSES, METRICS, evaluate, macro, screen
from .models import enough
from .overlap import BOUNDS, OVERLAP_SHA, audit_overlap

ORDER = dict(charts=tuple(PLAN['periods']), openfootball=tuple(PLAN['periods']),
             openligadb=('withPrior','currentOnly','priorOnCommon'))
REPORT_HASHES = {
    'charts':'33ebbebfeadb7e8f24d54e12c654804aa0c0180470b9b3440795a198a8e14281',
    'openfootball':'b5af51b65856d0125ea7ffe0d2df4536005914d206154fb20c676ef729e16e9f',
    'openligadb':'6d3c86aaa39f8da4df6c557e43b69f26b3e8c5270181ae83da525baa42702fa6',
}
LATE_WINDOW = '4d9be69e7f2d8bbec5d7593daef9a4117d809aa1a05773a0ff175d04ed6b5737'


def near(left,right):
    require(math.isclose(left,right,abs_tol=1e-11,rel_tol=0), 'Inconsistent metric')


def interval(value, enough_weeks):
    if not enough_weeks:
        require(value is None, 'Unsupported interval')
    else:
        require(len(value)==2 and value[0]<=value[1] and all(map(math.isfinite,value)), 'Invalid interval')


def validate_cohort(g, methods):
    n = g['n']
    require(n==g['draws']+g['nonDraws'] and 0<=g['fallback']<=n, 'Population mismatch')
    require(g['sufficient']==enough(g,PLAN['minimum']['league']), 'Wrong sample flag')
    require(set(g['models'])==(set(methods) if n else set()), 'Wrong methods')
    require(set(g['paired'])==(set(methods[1:]) if n else set()), 'Wrong paired methods')
    if not n:
        require(g['days']==g['weeks']==g['leagues']==0 and g['first'] is g['last'] is None,
                'Invalid empty cohort')
        return
    require(0<g['weeks']<=g['days']<=n and 0<g['leagues']<=n and g['first']<=g['last'],
            'Invalid support counts')
    use_interval = g['weeks']>=PLAN['bootstrap']['minWeeks']
    for key,model in g['models'].items():
        cal = model['calibration']
        require(0<=model['drawBrier']<=2 and 0<=model['brier']<=2 and
                model['drawLogLoss']>=0 and model['logLoss']>=0, 'Invalid loss')
        require(set(cal)=={'home','draw','away'}, 'Missing outcome class')
        for c in cal.values():
            entries = c['bins']
            require(len(entries)==PLAN['bins'] and sum(b['n'] for b in entries)==c['n']==n,
                    'Wrong reliability denominator')
            error = 0.
            for j,b in enumerate(entries):
                total, hits = b['n'], b['hits']
                require(0<=hits<=total and b['wilson95']==wilson(hits,total), 'Wrong bin uncertainty')
                if total:
                    near(hits/total,b['observed'])
                    require(j/10-1e-12<=b['predicted']<=(j+1)/10+1e-12, 'Misplaced bin')
                    error += abs(hits-total*b['predicted'])
                else:
                    require(b['observed'] is None and b['predicted'] is None, 'Nonempty rate in empty bin')
            near(c['ece'],error/n)
            near(c['observed'],sum(b['hits'] for b in entries)/n)
            near(c['meanProbability'],sum((b['predicted'] or 0)*b['n'] for b in entries)/n)
        near(sum(c['observed'] for c in cal.values()),1)
        near(sum(c['meanProbability'] for c in cal.values()),1)
        near(cal['draw']['observed'],g['draws']/n)
        near(model['drawBias'],cal['draw']['meanProbability']-g['draws']/n)
        near(model['absDrawBias'],abs(model['drawBias']))
        near(model['drawECE'],cal['draw']['ece'])
        near(model['ece'],sum(c['ece'] for c in cal.values())/3)
        interval(model['drawBiasInterval95'],use_interval)
        if key=='v1':
            continue
        pairs = g['paired'][key]
        for metric in METRICS:
            near(pairs[metric]['delta'],model[metric]-g['models']['v1'][metric])
            interval(pairs[metric]['interval95'],use_interval)
        # Only draw odds change. The conditional H/A split remains fixed,
        # so the two changes in log loss cannot be independent signals.
        near(pairs['drawLogLoss']['delta'],pairs['logLoss']['delta'])


def validate_period(report):
    summary = report['total']
    leagues = report['byLeague']
    require(summary['results']==sum(g['results'] for g in leagues.values()),'League coverage mismatch')
    for item in [summary,*leagues.values()]:
        require(item['results']==sum(item['missingV1'].values())+item['broad']['n'] and
                item['broad']['n']==item['noSpecialist']+item['matched']['n'], 'Wrong exclusions')
        validate_cohort(item['broad'],BROAD)
        validate_cohort(item['matched'],MATCHED)
        for g in (item['broad'],item['matched']):
            require(not g['n'] or report['bounds'][0]<=g['first']<=g['last']<report['bounds'][1],
                    'Out-of-period result')
    for scope in ('broad','matched'):
        all_rows = summary[scope]
        samples = [m[scope] for m in leagues.values() if m[scope]['n']]
        require(all_rows['macro']==macro(leagues,scope) and all_rows['leagues']==len(samples),
                'Wrong league aggregation')
        for key in ('n','draws','fallback'):
            require(sum(r[key] for r in samples)==all_rows[key],'Per-league total mismatch')
        for name,model in all_rows['models'].items():
            for key in (*LOSSES,'drawBias'):
                near(model[key],sum(s['n']*s['models'][name][key] for s in samples)/all_rows['n'])
    parts = report['halves']
    require(sum(p['n'] for p in parts)==summary['broad']['n'] and
            parts[0]['endExclusive']==parts[1]['start'] and
            [parts[0]['start'],parts[1]['endExclusive']]==report['bounds'], 'Half periods do not cover sample')
    require(screen(summary,parts,False)==report['screen'] and not report['screen']['passed'],
            'Incorrect retrospective decision')


def calendars():
    rows = projected()
    skip = duplicates(rows)
    # The pinned source comparison found zero additional conflicts. Refuse to
    # apply this shortcut to any changed snapshot or a different conflict set.
    return {code:dict(current=sorted((r for i,r in enumerate(rows) if i not in skip and
                                    r['league']==code),key=lambda r:(r['kickoff'],r['id'])),prior=[])
            for code in sorted(CATALOG.values())}


def scheduled():
    data = json.loads(verified(REPORT/'openligadb/late-window.json',LATE_WINDOW))
    require(data['inputSha256']==INPUTS_SHA and data['overlapSha256']==OVERLAP_SHA and
            data['bounds']==BOUNDS and set(data['schedules'])==set(CATALOG.values()),
            'Wrong schedule provenance')
    return data['schedules']


def check_transfer(data):
    groups = calendars()
    calendar = scheduled()
    raw_rows = projected()
    require(data['inputsSha256']==INPUTS_SHA and data['linksSha256']==LINKS_SHA and
            data['overlapSha256']==OVERLAP_SHA and data['outsideKnownProjectTargets'] and
            not data['independentConfirmation'] and data['previouslyReviewed'] and
            data['postHoc']==['project-overlap-1','priorOnCommon'] and
            data['overlap']==audit_overlap(groups) and data['coverage'].keys()==groups.keys(),
            'Wrong transfer sample')
    parts = data['periods']
    for code,g in groups.items():
        coverage = data['coverage'][code]
        checks = coverage['sourceCheck']
        counts = calendar[code]
        require(counts['scheduled']==counts['unfinished']+counts['invalid']+counts['recorded'] and
                counts['recorded']==sum(r['league']==code and BOUNDS[0]<=r['date']<BOUNDS[1]
                                        for r in raw_rows) and
                counts['recorded']==data['overlap'][code]['targets']+coverage['duplicates'],
                'Unexplained late schedule exclusion')
        require(checks['unmatched']==checks['conflicts']==checks['ambiguous']==coverage['disputed']==0 and
                len(g['current'])==coverage['current']==coverage['recorded']-coverage['duplicates'] and
                digest(g['current'])==coverage['currentSha256'], 'Changed transfer calendar')
        for key in ('withPrior','currentOnly'):
            require(parts[key]['byLeague'][code]['results']==coverage[key]['targets']==
                    data['overlap'][code]['targets'], 'Different late coverage')
    for scope in ('broad','matched'):
        for level in ['total',*groups]:
            def sample(key):
                p = parts[key]
                return (p['total'] if level=='total' else p['byLeague'][level])[scope]
            a,b = sample('currentOnly'),sample('priorOnCommon')
            require(all(a[k]==b[k] for k in ('n','draws','fixtureSha256','first','last','days','weeks')),
                    'Different late targets')


def compare_nested(left,right):
    if isinstance(right,dict):
        require(left.keys()==right.keys(), 'Reconstructed fields differ')
        for key,value in right.items():
            compare_nested(left[key],value)
    elif isinstance(right,list):
        for a,b in zip(left,right,strict=True):
            compare_nested(a,b)
    elif isinstance(right,float):
        near(left,right)
    else:
        require(left==right,'Reconstruction mismatch')


def replay_current(saved):
    """Replay the no-prior-season sensitivity from redistributable inputs only."""
    groups = calendars()
    results = replay(groups)
    rows = {}
    for code,g in groups.items():
        rows[code],details = verify(g,results[code]['currentOnly'],False)
        require(details==saved['coverage'][code]['currentOnly'], 'Worker input set changed')
    compare_nested(evaluate(rows,frozen('charts'),BOUNDS),saved['periods']['currentOnly'])


def read_reports(root=REPORT):
    inventory = json.loads(verified(REPORT/'inventory.json',INVENTORY))
    verified(REPORT/'links.json',LINKS_SHA)
    result = {}
    for source,order in ORDER.items():
        model = source if source in FROZEN else 'charts'
        params = frozen(model)
        data = json.loads(gzip.decompress(verified(root/(source+'.json.gz'),REPORT_HASHES[source])))
        require(data['source']==source and data['modelSha256']==FROZEN[model] and
                data['planSha256']==PLAN_SHA and data['retrospective'] and not data['automaticPromotion']
                and set(order)==set(data['periods']), 'Artifact mismatch')
        parts = data['periods']
        if source in FROZEN:
            require(data['previouslyReviewed'], 'Old results must remain exploratory')
            manifest = json.loads((BASE/source/'coverage.json').read_bytes())
            require(digest(manifest)==inventory['sources'][source]['manifestSha256'], 'Different archive')
            for k,p in parts.items():
                require(p['byLeague'].keys()==manifest['leagues'].keys(),'Missing division')
                check_reference(source,k,p['total']['broad'])
        else:
            check_transfer(data)
        for key,p in parts.items():
            require(p['bounds']==PLAN['periods'].get(key,BOUNDS), 'Unregistered period')
            validate_period(p)
            for club,v in p['byLeague'].items():
                fitted = params['leagues'].get(club,{})
                require(v['matched']['n']==(v['broad']['n'] if fitted.get('league') is not None else 0),
                        'Untrained league model')
                require(v['broad']['fallback']==(0 if fitted.get('localPartial') else v['broad']['n']),
                        'Unexpected fallback')
        result[source] = data
    return result


if __name__=='__main__':
    saved = read_reports()
    print('PASS stored cohorts, losses, reliability, intervals, league coverage and no promotion')
    replay_current(saved['openligadb'])
    print('PASS Worker and independent numerical replay without the previous season')
