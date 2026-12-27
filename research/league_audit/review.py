"""Assemble coverage and descriptive sensitivity checks without changing the frozen screen."""
import argparse
from collections import Counter
from datetime import date
import gzip
from hashlib import sha256
import json
from pathlib import Path

import numpy as np

from . import PLAN, PLAN_SHA, digest
from .calibrators import apply_frozen
from .outcomes import ALL, BROAD, PERIODS, check_gate
from .replay import SOURCES, read_league, read_manifest
from .report import write_json
from .scoring import METRICS, outcome_scores


def artifacts(path, source):
    contents = {}
    metadata = json.loads((path/'artifacts.json').read_bytes())
    if (metadata['planSha256'] != PLAN_SHA or metadata['source'] != source
            or metadata['attribution'] != PLAN['sources'][source]):
        raise ValueError('Analysis identity mismatch')
    for filename in ('coverage.json', 'calibrators.json', 'outcomes.json.gz', 'secondary.json.gz'):
        raw = (path/filename).read_bytes()
        if sha256(raw).hexdigest() != metadata['artifacts'][filename]:
            raise ValueError('Artifact checksum mismatch: '+filename)
        data = json.loads(gzip.decompress(raw) if filename.endswith('.gz') else raw)
        if data['planSha256'] != PLAN_SHA or data['source'] != source:
            raise ValueError('Unexpected artifact identity')
        contents[filename.split('.')[0]] = data
    coverage, models, outcomes, goals = (contents[k] for k in ('coverage','calibrators','outcomes','secondary'))
    if (digest(coverage) != metadata['replayManifestSha256']
            or any(f['replayManifestSha256'] != digest(coverage) for f in (outcomes,goals))
            or outcomes['screen'] != check_gate(outcomes['periods']) or metadata['screen'] != outcomes['screen']):
        raise ValueError('Artifact populations or decision changed')
    return coverage, models, outcomes['periods'], goals['periods']


def population_counts(rows):
    available = [r for r in rows if 'v1' in r]
    exclusions = Counter(r['reason'] for r in rows if 'reason' in r)
    training = sum(r['date'] < PLAN['trainBefore'] for r in available)
    gap = sum(PLAN['trainBefore'] <= r['date'] < PLAN['stability'][0] for r in available)
    periods = {key:sum(PLAN[key][0] <= r['date'] < PLAN[key][1] for r in available) for key in PERIODS}
    if (len(available)+sum(exclusions.values()) != len(rows)
            or training+gap+sum(periods.values()) != len(available)):
        raise ValueError('Coverage accounting error')
    return dict(accepted=len(rows), v1=len(available), unavailableV1=dict(exclusions),
                training=training, embargo=gap, **periods)


def resampling(weeks, length=1):
    # Use nonoverlapping calendar blocks from the first active Monday.
    groups, inverse, n = np.unique((weeks-weeks.min())//length, return_inverse=True, return_counts=True)
    if len(groups) < PLAN['minWeeksForInterval']:
        return None
    rng = np.random.default_rng(PLAN['bootstrap']['seed'])
    counts = rng.multinomial(len(groups), np.full(len(groups), 1/len(groups)), size=PLAN['bootstrap']['samples'])
    normalised = counts / (counts@n)[:,None]
    return inverse, normalised


def estimates(inputs, block):
    if block is None:
        return None
    inverse, weights = block
    by_block = np.zeros((weights.shape[1],inputs.shape[1]))
    np.add.at(by_block,inverse,inputs)
    return weights@by_block


def interval(draws):
    return np.quantile(draws,[.025,.975],axis=0).tolist() if draws is not None else None


def diagnostics(rows, reference, methods):
    if not rows:
        return {}
    if reference['fixtureSha256'] != digest([(r['league'],r['id'],r['kickoff']) for r in rows]):
        raise ValueError('Diagnostic fixtures differ from primary comparison')
    weeks = np.asarray([(date.fromisoformat(r['date']).toordinal()-1)//7 for r in rows])
    blocks, longer = resampling(weeks), resampling(weeks,4)
    actual = np.asarray([r['actual'] for r in rows])
    target = np.eye(3)[actual]
    checks, loss, ece, draws = {}, {}, {}, {}
    for method in methods:
        p = np.array([r[method] for r in rows])
        result, loss[method] = outcome_scores(p,actual)
        if result != reference['models'][method]:
            raise ValueError('Diagnostic probabilities differ from frozen report')
        difference = p-target
        prediction_bins = np.minimum((p*PLAN['bins']).astype(int),PLAN['bins']-1)
        cells = (np.eye(PLAN['bins'])[prediction_bins]*difference[:,:,None]).reshape(len(rows),-1)
        samples = estimates(cells,blocks)
        ece[method] = result['ece']
        draws[method] = None if samples is None else np.abs(samples).sum(axis=1)/3
        bias = estimates(difference,blocks)
        checks[method] = dict(meanProbabilityMinusObserved={
            label:dict(mean=float(difference[:,i].mean()),
                       interval95=interval(bias[:,i]) if bias is not None else None)
            for i,label in enumerate(('home','draw','away'))})
        if method == 'v1':
            continue
        checks[method]['eceMinusV1'] = dict(delta=ece[method]-ece['v1'],
            interval95=interval(draws[method]-draws['v1']) if samples is not None else None)
        diff = loss[method]-loss['v1']
        sensitivity = estimates(diff,longer)
        checks[method]['fourWeekVsV1'] = {
            key:interval(sensitivity[:,j]) if sensitivity is not None else None
            for j,key in enumerate(METRICS)}
    return checks


def review(source, replay, path):
    coverage, models, reports, _ = artifacts(path,source)
    directory = replay/source
    if read_manifest(source,directory) != coverage:
        raise ValueError('Replay does not match the report')
    groups = {code:read_league(directory,code,meta) for code,meta in sorted(coverage['leagues'].items())}
    inventory = {code:population_counts(rows) for code,rows in groups.items()}
    total = population_counts([r for rows in groups.values() for r in rows])
    train = [(r['league'],r['id'],r['date'],r['v1'],r['actual']) for rows in groups.values()
             for r in rows if 'v1' in r and r['date'] < PLAN['trainBefore']]
    if digest(train) != models['trainingSha256'] or len(train) != models['common']['trainingRows']:
        raise ValueError('Unexpected calibration training population')
    for code, item in inventory.items():
        if (item['training'] != models['leagues'][code]['partial']['trainingRows']
                or any(item[p] != reports[p]['byLeague'][code]['availableV1'] for p in PERIODS)):
            raise ValueError('Inconsistent league totals')
    sensitivity = {}
    for period in PERIODS:
        start,end = PLAN[period]
        evaluated = [{**r, **apply_frozen(r,models)} for rows in groups.values() for r in rows
                     if 'v1' in r and start <= r['date'] < end]
        matched = [r for r in evaluated if all(k in r for k in ALL)]
        summary = reports[period]['total']
        sensitivity[period] = dict(eligible=diagnostics(evaluated, summary['eligible'], BROAD),
                                   matched=diagnostics(matched, summary['matched'], ALL))
    write_json(path/'review.json',dict(source=source,planSha256=PLAN_SHA,exploratory=True,
               byLeague=inventory,total=total,sensitivity=sensitivity))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--replay', type=Path, required=True)
    parser.add_argument('--reports', type=Path, required=True)
    args = parser.parse_args()
    for key in SOURCES:
        review(key, args.replay, args.reports/key)
