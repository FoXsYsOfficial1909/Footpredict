"""Common, shrinkage and independent post-hoc calibration, frozen before evaluation."""
from datetime import date

import numpy as np
from scipy.optimize import minimize

from research.calibration import calibrated, softmax
from . import PLAN, PLAN_SHA, digest

IDENTITY = [1., 0., 0.]
SETTINGS = PLAN['calibration']


def validate_probabilities(p):
    values = np.asarray(p, dtype=float)
    if (values.ndim != 2 or values.shape[1] != 3 or not np.isfinite(values).all()
            or (values < 0).any() or (values > 1).any()
            or np.any(np.abs(values.sum(axis=1)-1) > 1e-8)):
        raise ValueError('Invalid 1X2 distribution')
    return values


def objective(theta, logs, target, center, precision):
    logits = theta[0]*logs + np.array([theta[1], 0., theta[2]])
    p = softmax(logits)
    residual = p-target
    delta = theta-center
    value = -np.log(p[target]).sum() + precision*np.dot(delta, delta)/2
    gradient = np.array([(residual*logs).sum(), residual[:, 0].sum(), residual[:, 2].sum()])
    return value, gradient + precision*delta


def fit(rows, center, precision):
    if any(date.fromisoformat(r['date']) >= date.fromisoformat(PLAN['trainBefore']) for r in rows):
        raise ValueError('Calibration training crossed its time boundary')
    initial = np.asarray(center, dtype=float)
    parameters = initial
    if rows:
        probs = validate_probabilities([r['v1'] for r in rows])
        logs = np.log(np.maximum(PLAN['probabilityFloor'], probs))
        if not all(type(r['actual']) == int and r['actual'] in range(3) for r in rows):
            raise ValueError('Invalid training label')
        target = np.eye(3, dtype=bool)[[r['actual'] for r in rows]]
        result = minimize(objective, initial, args=(logs, target, initial, precision),
                          jac=True, method='L-BFGS-B',
                          bounds=[SETTINGS['slopeBounds']] + [SETTINGS['biasBounds']]*2,
                          options={'maxiter': 200, 'ftol': 1e-12, 'gtol': 1e-7})
        if not result.success or not np.all(np.isfinite(result.x)):
            raise RuntimeError('Calibration optimizer failed: ' + str(result.message))
        parameters = result.x
    return dict(mode='temperature_bias', parameters=parameters.tolist(), trainingRows=len(rows),
                latestTrainingDate=max((r['date'] for r in rows), default=None), precision=precision)


def fit_all(leagues, source):
    training = {}
    for code, rows in sorted(leagues.items()):
        training[code] = [r for r in rows if r['date'] < PLAN['trainBefore'] and 'v1' in r]
    combined = [r for rows in training.values() for r in rows]
    if len(combined) < SETTINGS['minimumTrainingRowsCommon']:
        raise ValueError('Insufficient data for the common correction')
    if len({(r['league'], r['id']) for r in combined}) != len(combined):
        raise ValueError('Duplicate calibration rows')
    common = fit(combined, IDENTITY, SETTINGS['commonPrecision'])
    local = {}
    for code, rows in training.items():
        partial = fit(rows, common['parameters'], SETTINGS['partialPrecision'])
        standalone = (fit(rows, IDENTITY, SETTINGS['specialistPrecision'])
                      if len(rows) >= SETTINGS['minimumTrainingRowsPerSpecialist'] else None)
        local[code] = dict(partial=partial, specialist=standalone)
    return dict(planSha256=PLAN_SHA, source=source, cutoffExclusive=PLAN['trainBefore'], common=common,
                leagues=local, trainingSha256=digest([(r['league'], r['id'], r['date'], r['v1'], r['actual'])
                                                     for r in combined]))


def apply_frozen(row, models):
    if ('v1' not in row or row['date'] < PLAN['stability'][0] or models['planSha256'] != PLAN_SHA
            or models['cutoffExclusive'] != PLAN['trainBefore']):
        raise ValueError('Ineligible calibration target')
    validate_probabilities([row['v1']])
    local = models['leagues'][row['league']]
    predictions = {}
    for name, model in [('common', models['common']), *local.items()]:
        if model is None:
            continue
        if model['latestTrainingDate'] and model['latestTrainingDate'] >= PLAN['trainBefore']:
            raise ValueError('Future-fitted correction')
        predictions[name] = calibrated(row['v1'], model)
    return predictions
