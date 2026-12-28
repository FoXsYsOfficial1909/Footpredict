from collections import Counter
from datetime import date, timedelta
from unittest import TestCase

import numpy as np

from research.draw_calibration import PLAN
from research.draw_calibration.crosscheck import cohort as crosscheck
from research.draw_calibration.historical import frozen
from research.draw_calibration.metrics import (
    BROAD, LOSSES, MATCHED, blocks, cohort, evaluate, scores, screen, split,
)


def games(code='one', n=100):
    rows = []
    for i in range(n):
        day = (date(2025,1,1)+timedelta(days=i)).isoformat()
        rows.append(dict(league=code, id=i+1, actual=i%3,
                         date=day,kickoff=day,v1=[.4,.4,.2] if i%2 else [.61,.22,.17]))
    return rows


MODEL = dict(common=.05,before=PLAN['refitBefore'],
             leagues={'one':dict(league=.2,partial=.1,localPartial=True)})


class DrawMetrics(TestCase):
    def test_independent_scalar_comparison_detects_a_modified_paired_interval(self):
        rows = games()
        saved = cohort(rows,MODEL,MATCHED)
        counts = Counter()
        crosscheck(rows,saved,MODEL,MATCHED,counts)
        self.assertEqual(counts,dict(cohorts=1,comparisons=3,pairedIntervals=24))
        saved['paired']['partial']['drawBrier']['interval95'][0] += .0001
        with self.assertRaisesRegex(ValueError,'Scalar verification'):
            crosscheck(rows,saved,MODEL,MATCHED,Counter())

    def test_known_binary_losses_retain_tied_leaders(self):
        p = np.array([[.4,.4,.2],[.33,.34,.33]])
        summary, intervals = scores(p,np.array([0,1]),None)
        self.assertIsNone(intervals)
        self.assertAlmostEqual(summary['drawBrier'],.4**2+.66**2)
        self.assertAlmostEqual(summary['drawLogLoss'],-np.log(.6*.34)/2)
        self.assertAlmostEqual(summary['logLoss'],-np.log(.4*.34)/2)
        self.assertAlmostEqual(summary['drawBias'],-.13)
        self.assertAlmostEqual(summary['drawECE'],.53)
        self.assertEqual(sum(b['n'] for b in summary['calibration']['draw']['bins']),2)

    def test_block_sampling_keeps_all_leagues_in_the_week_and_recomputes_ece(self):
        rows = games(n=68)+games('two',n=59)
        inverse, weights = blocks(rows)
        self.assertEqual(inverse[0],inverse[68])
        self.assertEqual(inverse[0],inverse[4])  # Wednesday through Sunday
        self.assertNotEqual(inverse[4],inverse[5])
        self.assertIsNone(blocks(games(n=47)))
        self.assertIsNotNone(blocks(games(n=48)))
        p = np.array([r['v1'] for r in rows])
        y = np.array([r['actual'] for r in rows])
        _, estimates = scores(p,y,(inverse,weights))
        # Reconstruct literal repeated matches for three draws of calendar weeks.
        raw = np.random.default_rng(PLAN['bootstrap']['seed']).multinomial(
            weights.shape[1], np.full(weights.shape[1],1/weights.shape[1]), size=3)
        for i, multiplicity in enumerate(raw):
            selected = np.repeat(np.arange(len(y)),multiplicity[inverse])
            summary, _ = scores(p[selected],y[selected],None)
            keys = (*LOSSES,'drawECE','ece','absDrawBias','drawBias')
            np.testing.assert_allclose(estimates[i],[summary[k] for k in keys],atol=1e-12)

    def test_identity_corrections_have_zero_paired_uncertainty_and_exact_coverage(self):
        result = cohort(games(),dict(common=0.,before=PLAN['refitBefore'],leagues={}),BROAD)
        self.assertEqual(result['fallback'],100)
        self.assertEqual(result['models']['partial'],result['models']['v1'])
        for values in result['paired']['partial'].values():
            self.assertEqual(values,dict(delta=0.,interval95=[0.,0.]))

    def test_unavailable_forecasts_and_specialists_never_enter_matched_cohorts(self):
        rows = games()+games('two',n=60)
        rows.pop(0)
        rows.append(dict(league='one', date='2025-01-01', id=1, kickoff='2025-01-01',reason='league_under_15'))
        info = split(rows,MODEL)
        self.assertEqual(info['broad']['n'],159)
        self.assertEqual(info['broad']['fallback'],60)
        self.assertEqual(info['matched']['n'],99)
        self.assertEqual(info['noSpecialist'],60)
        self.assertEqual(info['missingV1'],{'league_under_15':1})
        self.assertFalse(info['matched']['sufficient'])
        for method in MATCHED:
            self.assertEqual(info['matched']['models'][method]['calibration']['draw']['n'],99)
        with self.assertRaisesRegex(ValueError,'specialist'):
            cohort(games('two'),MODEL,MATCHED)

    def test_no_winner_on_reviewed_or_insufficient_data(self):
        for group in ([],games(n=6),games()):
            result = evaluate({'one':group},MODEL,PLAN['periods']['stability'])
            self.assertFalse(result['screen']['checks']['independent'])
            self.assertFalse(result['screen']['passed'])
            self.assertFalse(result['screen']['automaticPromotion'])
            self.assertFalse(screen(result['total'],result['halves'],True)['passed'])
            if group and len(group)<48:
                self.assertIsNone(result['total']['broad']['paired']['partial']['drawECE']['interval95'])

    def test_no_duplicates_mislabeled_periods_or_unfrozen_fit(self):
        with self.assertRaisesRegex(ValueError,'Duplicate'):
            evaluate({'one':games()+games(n=1)},MODEL,PLAN['periods']['stability'])
        for data in [{'one':games('two')},{'one':[{**games()[0],'date':'2024-01-01'}]}]:
            with self.assertRaisesRegex(ValueError,'outside'):
                evaluate(data,MODEL,PLAN['periods']['stability'])
        with self.assertRaisesRegex(ValueError,'overlap'):
            cohort(games(),{**MODEL,'before':'2025-03-01'},BROAD)
        self.assertEqual(frozen('charts')['before'],PLAN['refitBefore'])
