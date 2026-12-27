"""Binary diagnostic for a draw on the same fixtures as the 1X2 scores."""
from datetime import date

import numpy as np

from . import PLAN, digest
from .calibrators import apply_frozen
from .outcomes import BROAD, ALL, PERIODS
from .review import estimates, interval, resampling
from .scoring import binary_losses, calendar, paired, reliability


def draw_metrics(rows, methods):
    info = dict(**calendar(rows), draws=sum(r['actual']==1 for r in rows),
                fixtureSha256=digest([(r['league'], r['id'], r['kickoff']) for r in rows]),
                models={}, paired={})
    if not rows:
        return info
    if (len({(r['league'],r['id']) for r in rows}) != len(rows)
            or any(r['actual'] not in (0,1,2) for r in rows)):
        raise ValueError('Invalid 1X2 labels or duplicate fixtures')
    y = np.asarray([r['actual']==1 for r in rows], dtype=float)
    weeks = np.array([(date.fromisoformat(r['date']).toordinal()-1)//7 for r in rows])
    blocks = resampling(weeks)
    losses = {}
    for name in methods:
        # Always use the draw probability from 1X2, including for the
        # frequency baseline. This is not the separate binary card baseline.
        p = np.array([r[name][1] for r in rows],dtype=float)
        loss = losses[name] = binary_losses(p,y)
        bias = estimates((p-y)[:,None],blocks)
        info['models'][name] = dict(brier=float(loss[:,0].mean()),logloss=float(loss[:,1].mean()),
                                    calibration=reliability(p,y),bias=float((p-y).mean()),
                                    biasInterval95=interval(bias[:,0]) if bias is not None else None)
    names = [m for m in methods if m!='v1']
    info['paired'] = paired(rows,np.stack([losses[k]-losses['v1'] for k in names],axis=1),names)
    return info


def draw_report(groups, models, reference):
    result = {}
    for period in PERIODS:
        start,end = PLAN[period]
        eligible = [{**r, **apply_frozen(r,models)} for code in sorted(groups) for r in groups[code]
                    if 'v1' in r and start<=r['date']<end]
        matched = [r for r in eligible if all(k in r for k in ALL)]
        result[period] = {}
        for label, rows, methods in [('eligible',eligible,BROAD),('matched',matched,ALL)]:
            cohort = draw_metrics(rows,methods)
            original = reference[period]['total'][label]
            if original['fixtureSha256'] != cohort['fixtureSha256'] or original['n'] != cohort['n']:
                raise ValueError('Draw fixture set does not match the primary comparison')
            for method, scores in cohort['models'].items():
                if original['models'][method]['calibration']['draw'] != scores['calibration']:
                    raise ValueError('Draw reliability differs from the 1X2 reference')
            result[period][label] = cohort
    return result
