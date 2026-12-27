"""Checks for the committed study. These tests require no raw archive or network."""
import csv
from datetime import date
import json
import unittest

import numpy as np

from research.league_audit import PLAN, PLAN_FILE, PLAN_SHA
from research.league_audit.outcomes import ALL, BROAD, PERIODS, check_gate
from research.league_audit.review import artifacts, estimates, population_counts, resampling
from research.league_audit.tables import EVENTS, render

EXPECTED = {
    'charts': dict(leagues=92, raw=76805, accepted=76744, v1=71018, training=35515, embargo=89,
                   stability=(12294,12126,12126,91), holdout=(24417,23288,23019,91), later=(0,0,0,0)),
    'openfootball': dict(leagues=32, raw=27557, accepted=21566, v1=19560, training=9503, embargo=85,
                         stability=(5080,4728,3417,18), holdout=(5084,4796,4149,17), later=(542,448,376,8))
}


class LeagueAuditReports(unittest.TestCase):
    def test_empty_gaps_and_period_boundaries_do_not_overlap(self):
        rows = [{'date':s, 'v1':[.2,.4,.4]} for s in ('2024-12-28','2024-12-29','2025-01-01',
                                                      '2025-06-30','2025-07-01','2026-07-31','2026-08-01')]
        x = population_counts(rows)
        self.assertEqual([x[k] for k in ('training','embargo','stability','holdout','later')],[1,1,2,2,1])
        with self.assertRaisesRegex(ValueError,'Coverage'):
            population_counts(rows+[{'date':PLAN['asOfExclusive'],'v1':[.2,.4,.4]}])

    def test_four_week_sensitivity_requires_eight_blocks(self):
        self.assertIsNone(resampling(np.arange(28),4))
        groups = resampling(np.arange(32),4)
        sample = estimates(np.tile([1.,-1.,0.,0.],8)[:,None],groups)
        self.assertEqual(sample.shape,(PLAN['bootstrap']['samples'],1))
        self.assertTrue(np.all(sample == 0.))

    def check_population(self, cohort, methods, period):
        n = cohort['n']
        self.assertEqual(set(cohort['models']),set(methods) if n else set())
        if not n:
            self.assertFalse(cohort['paired'])
            return
        self.assertGreaterEqual(date.fromisoformat(cohort['first']),date.fromisoformat(PLAN[period][0]))
        self.assertLess(date.fromisoformat(cohort['last']),date.fromisoformat(PLAN[period][1]))
        for m in cohort['models'].values():
            self.assertEqual(m['n'],n)
            self.assertEqual(m['denominator']+m['ties'],n)
            self.assertLessEqual(m['correct'],m['denominator'])
            for c in m['calibration'].values():
                self.assertEqual(len(c['bins']),PLAN['bins'])
                self.assertEqual(sum(b['n'] for b in c['bins']),n)
                self.assertAlmostEqual(sum(b['hits'] for b in c['bins'])/n,c['observed'])
                self.assertAlmostEqual(sum(abs(b['hits']-b['n']*(b['predicted'] or 0))
                                           for b in c['bins'])/n,c['ece'])
        for name,pair in cohort['paired'].items():
            a,b = name.split('-')
            for metric,values in pair.items():
                self.assertAlmostEqual(values['delta'],cohort['models'][a][metric]-cohort['models'][b][metric])
                if cohort['weeks'] < PLAN['minWeeksForInterval']:
                    self.assertIsNone(values['interval95'])
                else:
                    low, high = values['interval95']
                    self.assertLessEqual(low,high)

    def check_secondary(self, outcomes, secondary):
        self.assertEqual(secondary['fixtureSha256'],outcomes['eligible']['fixtureSha256'])
        n = outcomes['availableV1']
        self.assertEqual(n,secondary['n'])
        self.assertEqual(set(secondary['events']),set(EVENTS) if n else set())
        if not n:
            return
        for name in ('v1','base'):
            grid = secondary['score'][name]
            self.assertEqual(grid['tiedModes']+grid['topScore']['n'],n)
            for side in ('home','away','total'):
                self.assertEqual(secondary['expectedGoals'][side][name]['n'],n)
            events = secondary['events']
            self.assertTrue(all(x[name]['calibration']['n']==n for x in events.values()))
            for event,other in [('total-over-2.5','total-under-2.5'),('both-yes','both-no')]:
                for key in PLAN['metrics']:
                    self.assertAlmostEqual(events[event][name][key],events[other][name][key])
            if name=='v1':
                self.assertAlmostEqual(sum(events[k][name]['brier'] for k in ('home','draw','away'))/2,
                                       outcomes['eligible']['models']['v1']['brier'])

    def test_all_pinned_leagues_cohorts_and_paired_scores(self):
        for source,expected in EXPECTED.items():
            path = PLAN_FILE.parent/source
            meta, models, reports, goals = artifacts(path,source)
            review = json.loads((path/'review.json').read_bytes())
            self.assertEqual(review['planSha256'],PLAN_SHA)
            self.assertEqual(set(review['byLeague']),set(meta['leagues']))
            self.assertEqual(len(meta['leagues']),expected['leagues'])
            self.assertEqual(sum(v['raw'] for v in meta['leagues'].values()),expected['raw'])
            self.assertEqual(models['common']['trainingRows'],expected['training'])
            for code,source_data in meta['leagues'].items():
                inv = review['byLeague'][code]
                self.assertEqual(source_data['raw'],source_data['accepted']+sum(source_data['excluded'].values()))
                self.assertEqual(source_data['accepted'],inv['v1']+sum(inv['unavailableV1'].values()))
                self.assertEqual(inv['training'],models['leagues'][code]['partial']['trainingRows'])
                self.assertEqual(inv['v1'],sum(inv[k] for k in ('training','embargo',*PERIODS)))
            for key in ('accepted','v1','training','embargo'):
                self.assertEqual(review['total'][key],expected[key])
                self.assertEqual(sum(v[key] for v in review['byLeague'].values()),expected[key])
            gate = check_gate(reports)
            self.assertFalse(gate['passed'])
            self.assertFalse(gate['automaticPromotion'])
            for period in PERIODS:
                total,by_league = reports[period]['total'],reports[period]['byLeague']
                self.assertEqual(set(by_league),set(meta['leagues']))
                self.assertEqual((total['targets'],total['availableV1'],total['complete'],
                                  total['matched']['macro']['leagues']),expected[period])
                self.check_secondary(total,goals[period]['total'])
                for code,result in by_league.items():
                    self.assertEqual(result['availableV1'],review['byLeague'][code][period])
                    self.assertEqual(result['complete']+sum(result['missingComparators'].values()),result['availableV1'])
                    self.assertEqual(result['availableV1']+sum(result['unavailableV1'].values()),result['targets'])
                    self.check_secondary(result,goals[period]['byLeague'][code])
                for key,methods in [('eligible',BROAD),('matched',ALL)]:
                    self.check_population(total[key],methods,period)
                    active = []
                    for group in by_league.values():
                        self.check_population(group[key],methods,period)
                        if group[key]['n']:
                            active.append(group[key])
                    n = sum(x['n'] for x in active)
                    self.assertEqual(n,total[key]['n'])
                    if not n:
                        continue
                    for model in methods:
                        for metric in PLAN['metrics']:
                            micro = sum(x['n']*x['models'][model][metric] for x in active)/n
                            macro = sum(x['models'][model][metric] for x in active)/len(active)
                            self.assertAlmostEqual(micro,total[key]['models'][model][metric])
                            self.assertAlmostEqual(macro,total[key]['macro']['models'][model][metric])

    def test_reader_facing_reports_match_the_frozen_aggregates(self):
        for source in EXPECTED:
            path = PLAN_FILE.parent/source
            for name,contents in render(source,path).items():
                self.assertEqual((path/name).read_bytes(),contents.encode(),name)
            with (path/'league-scores.csv').open(newline='') as f:
                seen = {}
                for row in csv.DictReader(f):
                    key = (row['period'],row['league'],row['cohort'])
                    identifier = (row['n'],row['fixture_sha256'])
                    self.assertEqual(seen.setdefault(key,identifier),identifier)
                    self.assertEqual(row['source'],source)
