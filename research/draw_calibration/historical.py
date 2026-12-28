"""Score frozen corrections on previously inspected periods, with PR #5 identity checks."""
import argparse
import json
import math
from pathlib import Path

from research.league_audit.replay import write_gzip
from . import BASE, PLAN, PLAN_SHA, REPORT, between, verified
from .metrics import evaluate
from .prepare import read_groups, reference

FROZEN = {
    'charts':'c64d66ec6e77a57d1d18f4f838306e32ac886943a6c3a2d8dd873e0ecbd387b0',
    'openfootball':'12fd9f0eaeaa8969c6e192d3428dd3a04e5c9e768fac42bd6affa17dc251ee57'
}
INVENTORY = '54e25d11188f25ab819eeaaa8f47f041562ac9a3d4908cbbeb4c798aa3dbcb0d'
DRAWS = 'bdc2a0441edd16bf076fdd22ec831a1c4b4ac5c3b606fafff501b1296e3d4865'


def frozen(source):
    data = json.loads(verified(REPORT/(source+'-model.json'),FROZEN[source]))
    if (data['planSha256']!=PLAN_SHA or data['source']!=source or data['version']!=PLAN['modelVersion']
            or data['frozen']['sample']['last']>=PLAN['refitBefore']):
        raise ValueError('Unverified draw correction')
    return data['frozen']


def check_reference(source, name, result):
    old = {'stability':'stability','oldHoldout':'holdout','oldTail':'later'}[name]
    joint = reference()[source]['periods'][old]['eligible']
    binary = json.loads(verified(BASE/'draws.json',DRAWS))[source]['sensitivity'][old]['eligible']
    if (result['fixtureSha256']!=joint['fixtureSha256'] or result['fixtureSha256']!=binary['fixtureSha256']
            or result['n']!=joint['n'] or result['draws']!=binary['draws']):
        raise ValueError('Wrong baseline fixtures')
    if result['n']:
        current = result['models']['v1']
        a,b = joint['models']['v1'], binary['models']['v1']
        expected = dict(brier=a['brier'], logLoss=a['logloss'], ece=a['ece'],
                        drawBrier=b['brier'], drawLogLoss=b['logloss'], drawBias=b['bias'])
        if (current['calibration']['draw']!=b['calibration'] or
                any(not math.isclose(current[k],v,abs_tol=1e-12,rel_tol=0) for k,v in expected.items())):
            raise ValueError('Unchanged v1 differs from PR #5')


def run(path, output):
    output.mkdir(parents=True,exist_ok=True)
    verified(path/'inventory.json',INVENTORY)
    for source, checksum in FROZEN.items():
        groups = read_groups(source,path)
        model = frozen(source)
        periods = {}
        for name,bounds in PLAN['periods'].items():
            subset = {code:[r for r in group if between(r,bounds)] for code,group in groups.items()}
            result = periods[name] = evaluate(subset, model, bounds)
            total = result['total']
            check_reference(source,name,total['broad'])
            print(source,name,'v1',total['broad']['n'],'matched',total['matched']['n'],
                  'fallback',total['broad']['fallback'],flush=True)
        artifact = dict(planSha256=PLAN_SHA, modelSha256=checksum, source=source, periods=periods,
                        retrospective=True, previouslyReviewed=True, automaticPromotion=False)
        print(write_gzip(output/(source+'.json.gz'),artifact),flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    run(args.input,args.output)
