from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import numpy as np
from scipy.optimize import minimize_scalar

from research.draw_calibration import PLAN, PLAN_SHA, REPORT, between, verified
from research.draw_calibration.models import (
    adjust, calibrate, choose_precision, fit, inputs, intercept, shifts,
)


def synthetic(n=300, code='alpha', start='2023-01-01'):
    rows = []
    for i in range(n):
        d = (date.fromisoformat(start) + timedelta(days=i//3)).isoformat()
        rows.append(dict(league=code, id=i+1, date=d, kickoff=d, actual=(i*7 % 10)//4,
                         v1=[.5,.2,.3]))
    return rows


class DrawFit(TestCase):
    def test_zero_shift_preserves_input_and_draw_only_update_preserves_home_away_odds(self):
        p = np.array([[.4,.3,.3],[.9,0.,.1],[0.,1.,0.],[0.,0.,1.]])
        saved = p.copy()
        np.testing.assert_array_equal(adjust(p, 0.), p)
        modified = adjust(p, [.3,-.5,.5,0.])
        np.testing.assert_array_equal(saved,p)
        np.testing.assert_array_equal(modified[1:],p[1:])
        self.assertGreater(modified[0,1],p[0,1])
        self.assertAlmostEqual(modified[0,0]/modified[0,2], p[0,0]/p[0,2])
        np.testing.assert_allclose(modified.sum(axis=1),1)
        np.testing.assert_allclose(adjust(modified,[-.3,.5,-.5,0.]),p)
        for invalid in (float('nan'), -.501, .501):
            with self.assertRaises(ValueError):
                adjust(p,invalid)

    def test_solution_agrees_with_independent_profile_and_shrinks(self):
        rows = synthetic()
        p, y = inputs(rows)
        def loss(b):
            weight = np.exp(b)
            q = weight*p[:,1]/(p[:,0]+weight*p[:,1]+p[:,2])
            return -np.sum(np.log(np.where(y==1,q,1-q))) + 40*(b-.05)**2
        estimated = intercept(rows, .05, 80, PLAN['trainingBefore'])
        reference = minimize_scalar(loss,bounds=(-.5,.5),method='bounded',options={'xatol':1e-10})
        self.assertTrue(reference.success)
        self.assertAlmostEqual(reference.x,estimated,places=6)
        self.assertLess(intercept(rows, .05,320,PLAN['trainingBefore']),estimated)
        self.assertEqual(intercept(rows,0.,1,PLAN['trainingBefore']),.5)
        self.assertEqual(intercept([{**r,'actual':0} for r in rows],0.,1,PLAN['trainingBefore']),-.5)

    def test_tuning_tie_rule_is_frozen(self):
        self.assertEqual(choose_precision({20:.55,80:.550009,320:.55002}),80)
        self.assertEqual(choose_precision({20:.55,80:.550009,320:.550001}),320)
        with self.assertRaises(ValueError):
            choose_precision({20:.3,80:.2,321:.1})

    def test_support_thresholds_are_distinct_and_unknown_leagues_do_not_get_a_specialist(self):
        rows = [r for i in range(8) for r in synthetic(code=str(i))]
        for n in (99,100,249,250):
            for r in synthetic(n,str(n)):
                d = (date(2023,1,1) + timedelta(days=r['id'])).isoformat()
                rows.append({**r,'date':d,'kickoff':d})
        rows += synthetic(100,'fewWeeks')
        model = fit(rows,PLAN['trainingBefore'],20)
        for code in ['absent','99','fewWeeks']:
            self.assertEqual(shifts(model,code)['partial'],model['common'])
            self.assertFalse(shifts(model,code)['localPartial'])
        for code in ['100','249']:
            self.assertTrue(shifts(model,code)['localPartial'])
            self.assertIsNone(shifts(model,code)['league'])
        self.assertIsNotNone(shifts(model,'250')['league'])
        with self.assertRaisesRegex(ValueError,'Insufficient common fit'):
            fit(synthetic(),PLAN['trainingBefore'],20)

    def test_no_future_or_duplicate_rows_and_no_invalid_vectors(self):
        clean = synthetic()
        for change in [dict(date='2024-06-28'),dict(actual=3),dict(actual=True),dict(v1=[.1,.1,.1]),
                       dict(v1=[0.,0.,float('nan')]),dict(id=1)]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                intercept([*clean,{**clean[0], 'id':500, **change}],0.,1.,PLAN['trainingBefore'])
        for day in ('2024-12-29','2025-01-01','2026-09-26'):
            with self.assertRaisesRegex(ValueError,'Evaluation rows'):
                calibrate('charts',[*clean,{**clean[0],'date':day}])

    def test_an_earlier_day_field_cannot_disguise_a_future_kickoff(self):
        rows = synthetic()
        shifted = {**rows[0],'kickoff':'2026-11-05T18:00:00Z'}
        with self.assertRaisesRegex(ValueError,'cutoff date'):
            intercept([shifted,*rows[1:]],0.,1,PLAN['trainingBefore'])
        with self.assertRaises(ValueError):
            inputs([{**rows[0],'date':'2024-02-30','kickoff':'2024-02-30'}])

    def test_tuning_embargo_and_refit_are_separate(self):
        rows = [r for i in range(8) for r in synthetic(code=str(i))]
        rows.append({**rows[0],'date':'2024-06-28','id':700,'kickoff':'2024-06-28'})
        for i in range(8):
            rows.extend({**r,'id':r['id']+800} for r in synthetic(120,str(i),'2024-07-01'))
        sparse = calibrate('charts',rows)
        self.assertEqual(sparse['initial']['n'],2400)
        self.assertEqual(sparse['gap'],1)
        self.assertEqual(sparse['tuning']['sample']['n'],960)
        self.assertTrue(sparse['tuning']['fallback'])  # only six calendar weeks
        self.assertEqual(sparse['frozen']['precision'],320)
        rows.extend({**r,'id':r['id']+1100} for r in synthetic(180,'0','2024-09-01'))
        before = deepcopy(rows)
        full = calibrate('charts',rows)
        self.assertEqual(rows,before)
        self.assertFalse(full['tuning']['fallback'])
        self.assertEqual(full['frozen']['sample']['n'],len(rows))
        self.assertFalse(between({'date':'2024-12-29'},PLAN['tuning']))

    def test_version_and_model_archive_integrity(self):
        self.assertEqual(json.loads(verified(REPORT/'plan.json',PLAN_SHA)),PLAN)
        with TemporaryDirectory() as d:
            path = Path(d)/'changed'
            path.write_text('changed')
            with self.assertRaisesRegex(ValueError,'Unexpected input'):
                verified(path,PLAN_SHA)
        for source in ('charts','openfootball'):
            obj = json.loads((REPORT/(source+'-model.json')).read_bytes())
            self.assertEqual((obj['planSha256'],obj['version'],obj['source']),(PLAN_SHA,PLAN['modelVersion'],source))
            self.assertLess(obj['initial']['last'],PLAN['trainingBefore'])
            self.assertLess(obj['frozen']['sample']['last'],PLAN['refitBefore'])
            self.assertGreaterEqual(obj['tuning']['sample']['first'],PLAN['tuning'][0])
            self.assertLess(obj['tuning']['sample']['last'],PLAN['tuning'][1])
            losses = {int(k):v for k,v in obj['tuning']['lossByPrecision'].items()}
            self.assertEqual(obj['frozen']['precision'],choose_precision(losses))
