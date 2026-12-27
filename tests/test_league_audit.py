"""Offline invariants of the separate historical league calibration study."""
from datetime import date, timedelta
import math
from pathlib import Path
import tempfile
import unittest

import numpy as np
from scipy.optimize import check_grad

from research.league_audit import PLAN, PLAN_SHA
from research.league_audit.calibrators import IDENTITY, apply_frozen, fit, fit_all, objective
from research.league_audit.crosscheck import check_league
from research.league_audit.outcomes import ALL, check_gate, coverage, evaluate_period
from research.league_audit.replay import cutoff_for, read_league, replay_league, write_gzip
from research.league_audit.scoring import binary_losses, outcome_scores, paired, reliability
from research.league_audit.secondary import expectation, summarize
from research.league_audit.sources import (CHARTS, OPEN, League, exclude_shared_fixtures,
                                           fixture_identity, load_charts, load_openfootball)
from research.league_coverage import DIVISIONS, WORLD


def example(i, league='AA', day='2024-12-28', **kwargs):
    row = dict(league=league, id=i, date=day, kickoff=day+'T12:00:00Z',
               v1=[.45,.25,.30], actual=i % 3)
    return {**row, **kwargs}


def add_game(league, day, home='H', away='A', score=(2,1), season=2024):
    league.add(kickoff=day, home=home, away=away, score=list(score) if isinstance(score, tuple) else score,
               season=season, split_season=True)


class SourceTests(unittest.TestCase):
    def test_cross_division_repetitions_are_excluded_from_both_histories(self):
        top = League('country1', 'Top', country='Country')
        second = League('country2', 'Second', country='Country')
        unrelated = League('other', 'Other', country='Elsewhere')
        add_game(top,'2025-01-01T10:00:00Z','São Club','United',score=[1,0])
        add_game(second,'2025-01-01T11:00:00Z','united','SA\u0303O  CLUB',score=[4,3])
        add_game(unrelated,'2025-01-01T10:00:00Z','São Club','United',score=[1,0])
        add_game(top,'2025-01-02','Shared','One')
        add_game(second,'2025-01-02','Shared','Two')
        self.assertEqual(fixture_identity(top,top.results[0]),fixture_identity(second,second.results[0]))
        original = {l.code:l for l in (top,second,unrelated)}
        result = exclude_shared_fixtures(original)
        self.assertEqual(len(result['other'].results),1)
        self.assertFalse(result['other'].issues)
        for league in (top,second):
            self.assertEqual(league.issues,{'cross_division_fixture':1})
            self.assertEqual(len(league.results),1)
            self.assertEqual(league.results[0].home,'Shared')
        # With no country metadata, OpenFootball uses a national prefix.
        a, b = League('en.1','A'), League('en.2','B')
        for league in (a,b):
            add_game(league,'2025-01-01')
        exclude_shared_fixtures({a.code:a,b.code:b})
        self.assertFalse(a.results or b.results)

    def test_registry_covers_the_original_38_without_aliasing(self):
        self.assertEqual(set(CHARTS), set(DIVISIONS+WORLD))
        self.assertEqual(len(set(CHARTS.values())-{None}), 35)
        self.assertEqual({k for k,v in CHARTS.items() if not v}, {'ARG','MEX','USA'})
        self.assertTrue(all(CHARTS[k] or OPEN.get(k) for k in CHARTS))
        self.assertEqual(len(set(OPEN.values())), len(OPEN))
        self.assertEqual(CHARTS['SC0'],'scot-premier')
        self.assertEqual(CHARTS['E0'],'premier')
        self.assertEqual(OPEN['E1'],'en.2')

    def test_date_precision_scores_and_conflicts_fail_closed(self):
        league = League('aa', 'Test')
        add_game(league, '2025-01-01',score=[0,0])
        add_game(league, '2025-01-02',score={})
        add_game(league, '2025-01-03',score={'ft':[0,0],'p':[4,3]})
        add_game(league, '2025-01-04',score=[True,0])
        add_game(league, '2025-01-05',score=[31,0])
        add_game(league, '2025-01-06')
        add_game(league, '2025-01-06',home='B',away='H')
        add_game(league, '2025-01-07',home='H',away='H')
        add_game(league, '2025-01-08',home='N.N.')
        add_game(league, '2025-08-20T09:30:00Z', score={'ft':[1,2]})
        add_game(league, '2024-02-01')
        add_game(league, '2025-02-30')
        add_game(league, PLAN['asOfExclusive'],season=2026)
        league.validate()
        self.assertEqual(league.raw, 13)
        self.assertEqual([g.outcome for g in league.results],[1,2])
        self.assertEqual(dict(league.issues),dict(invalid_score=2,unscored=1,extra_time_or_penalties=1,
            repeated_team_day=2,invalid_teams=2,outside_season=1,invalid_time=1,future=1))
        self.assertEqual(cutoff_for(league.results[0], True), date(2024,12,28))
        self.assertEqual(cutoff_for(league.results[1], False).isoformat(),'2025-08-19T05:30:00+00:00')

    def test_modified_source_or_replay_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            (path/'football_results.csv').write_text('modified')
            with self.assertRaisesRegex(ValueError, 'Football Charts snapshot'):
                load_charts(path)
            with self.assertRaisesRegex(ValueError, 'OpenFootball snapshot'):
                load_openfootball(path)
            code = 'AA'
            data = path/'AA.json.gz'
            checksum = write_gzip(data,[example(1)])
            info = {'accepted':1,'replaySha256':checksum}
            self.assertEqual(read_league(path,code,info),[example(1)])
            write_gzip(data,[example(2)])
            with self.assertRaisesRegex(ValueError, 'checksum'):
                read_league(path,code,info)

    def test_actual_worker_and_learned_use_only_eligible_results(self):
        def simulate(changed):
            league = League('test','test')
            for i in range(100):
                day = (date(2024,8,1)+timedelta(days=i)).isoformat()
                add_game(league,day+'T10:00:00Z',score=[i%4,i%3])
            for i, day in enumerate(['2024-12-31','2025-01-01','2025-01-02','2025-02-01']):
                add_game(league,day+'T12:00:00Z',score=[0,4] if changed else [3,0])
            league.validate()
            ids, rows = replay_league(league,False)
            checked = check_league(league.results,rows,ids,False)
            self.assertEqual(checked['secondary'],3)
            changed_event = dict(rows[-1]['secondary'], binary=[0.]*len(ids))
            corrupted = rows[:-1]+[dict(rows[-1], secondary=changed_event)]
            with self.assertRaisesRegex(ValueError, 'Card probabilities'):
                check_league(league.results,corrupted,ids,False)
            return ids,rows
        ids, first = simulate(False)
        _, second = simulate(True)
        self.assertEqual(first[:100],second[:100])
        self.assertEqual(first[101]['learnedLatest'],100)
        self.assertEqual(first[101]['latest'],100)
        self.assertEqual(first[101]['learnedTraining'],100)
        self.assertNotEqual(first[101]['actual'],second[101]['actual'])
        for key in ('v1','base','learned'):
            self.assertEqual(first[101][key],second[101][key])
            self.assertNotEqual(first[102][key],second[102][key])
        report = summarize(first[101:],ids)
        self.assertEqual(report['n'],3)
        self.assertEqual(len(report['events']),36)
        self.assertEqual(report['events']['both-yes']['v1']['calibration']['observed'],0.)
        self.assertIsNone(report['score']['paired']['logloss']['interval95'])


class CalibrationTests(unittest.TestCase):
    def test_gradient_matches_finite_differences(self):
        probs = np.array([[.2,.4,.4],[.8,.1,.1],[.35,.25,.4]])
        args = np.log(probs), np.eye(3,dtype=bool), np.array([1.,-.1,.2]), 30
        x = np.array([.9,.05,.11])
        self.assertLess(check_grad(lambda t: objective(t,*args)[0],
                                   lambda t: objective(t,*args)[1],x),1e-5)

    def test_cutoff_leaves_both_validation_periods_and_gap_unseen(self):
        leagues = {'AA':[example(i) for i in range(300)],'BB':[], 'CC':[example(1,'CC')]}
        original = fit_all(leagues,'synthetic')
        for i,day in enumerate([PLAN['trainBefore'],'2024-12-31',PLAN['stability'][0],PLAN['holdout'][0],
                                PLAN['later'][0]],300):
            leagues['AA'].append(example(i,day=day,actual=2,v1=[.9,.05,.05]))
        self.assertEqual(original,fit_all(leagues,'synthetic'))
        self.assertEqual(original['common']['trainingRows'],301)
        self.assertEqual(original['leagues']['BB']['partial']['parameters'],original['common']['parameters'])
        self.assertIsNone(original['leagues']['BB']['specialist'])
        self.assertIsNone(original['leagues']['CC']['specialist'])
        self.assertEqual(original['leagues']['AA']['specialist']['trainingRows'],300)
        row = leagues['AA'][-1]
        estimate = apply_frozen(row,original)
        self.assertEqual(set(estimate),{'partial','specialist','common'})
        self.assertEqual(estimate,apply_frozen({**row,'actual':0},original))
        with self.assertRaisesRegex(ValueError, 'time boundary'):
            fit(leagues['AA'],IDENTITY,1.)
        with self.assertRaisesRegex(ValueError, 'Ineligible'):
            apply_frozen(example(1),original)
        original['common']['latestTrainingDate'] = '2025-01-01'
        with self.assertRaisesRegex(ValueError, 'Future'):
            apply_frozen(row,original)

    def test_thresholds_and_model_versions(self):
        prior = [example(i) for i in range(299)]
        with self.assertRaisesRegex(ValueError,'Insufficient'):
            fit_all({'AA':prior},'synthetic')
        prior.append(example(299))
        with self.assertRaisesRegex(ValueError,'Duplicate'):
            fit_all({'AA':prior+[example(2)]},'synthetic')
        models = fit_all({'AA':prior,'BB':[example(i,'BB') for i in range(100)]},'synthetic')
        self.assertIsNotNone(models['leagues']['BB']['specialist'])
        self.assertEqual(models['planSha256'],PLAN_SHA)
        with self.assertRaisesRegex(ValueError,'Ineligible'):
            apply_frozen(example(400,day='2025-01-01'),{**models,'planSha256':'wrong'})


class ScoringTests(unittest.TestCase):
    def test_worker_style_multiclass_and_binary_losses_and_ties(self):
        summary, losses = outcome_scores([[.6,.2,.2],[.5,.5,0],[.5,.5-5e-13,5e-13]], [0,2,1])
        self.assertAlmostEqual(losses[0,0],.24)
        self.assertAlmostEqual(losses[0,1],-math.log(.6))
        self.assertAlmostEqual(losses[1,0],1.5)
        self.assertAlmostEqual(losses[1,1],-math.log(1e-12))
        self.assertEqual((summary['n'],summary['denominator'],summary['ties'],summary['accuracy']),(3,1,2,1.))
        self.assertIsNone(outcome_scores([[.4,.4,.2]],[0])[0]['accuracy'])
        binary = binary_losses(np.array([.9,0.]),np.array([1,1]))
        self.assertAlmostEqual(binary[0,0],.02)
        self.assertAlmostEqual(binary[1,0],2.)
        for p in ([1,1,0],[-1,1,1],[math.nan,0,1],[1,0],[.2,.3,.1]):
            with self.assertRaises(ValueError):
                outcome_scores([p],[1])
        with self.assertRaises(ValueError):
            outcome_scores([[1,0,0]],[3])

    def test_bins_including_exact_boundaries_and_empty_samples(self):
        values = reliability([0.,.1,.19,1.],[0,1,0,1])
        self.assertEqual([b['n'] for b in values['bins']],[1,2,0,0,0,0,0,0,0,1])
        self.assertAlmostEqual(values['bins'][1]['predicted'],.145)
        self.assertEqual(values['bins'][1]['observed'],.5)
        self.assertLess(values['bins'][1]['wilson95'][0],.5)
        self.assertGreater(values['bins'][1]['wilson95'][1],.5)
        self.assertAlmostEqual(values['ece'],.71/4)
        self.assertIsNone(values['bins'][2]['wilson95'])
        self.assertIsNone(values['bins'][2]['predicted'])
        self.assertIsNone(reliability([],[])['ece'])
        with self.assertRaises(ValueError):
            reliability([float('inf')],[1])

    def test_correlated_weeks_are_resampled_together(self):
        monday = date(2025,1,6)
        rows = [example(i,day=(monday+timedelta(weeks=i,days=j)).isoformat())
                for i in range(8) for j in (0,6)]
        # Opposite effects within every Monday/Sunday pair cancel exactly.
        diff = np.array([[[1.,.5]],[[-1.,-.5]]]*8)
        estimate = paired(rows,diff,['comparison'])
        self.assertEqual(estimate['comparison']['brier'],{'delta':0.,'interval95':[0.,0.]})
        self.assertEqual(estimate,paired(rows,diff,['comparison']))
        self.assertIsNone(paired(rows[2:],diff[2:],['comparison'])['comparison']['brier']['interval95'])
        diff[-1,0,0] = -2.
        changed = paired(rows,diff,['comparison'])['comparison']['brier']
        self.assertAlmostEqual(changed['delta'],-1/16)
        self.assertLess(changed['interval95'][0],0.)

    def test_unique_populations_and_fail_closed_screen(self):
        full = example(1, **{m:[.6,.2,.2] for m in ALL})
        no_specialist = {k:v for k,v in full.items() if k != 'specialist'}
        missing_two = {k:v for k,v in no_specialist.items() if k != 'learned'}
        rows = [full,{**no_specialist,'id':2},
                {**missing_two,'id':3,'learnedReason':'learned_under_100'},
                {'reason':'league_under_15','id':4,'league':'AA'}]
        report = coverage(rows)
        self.assertEqual([report[k] for k in ('targets','availableV1','complete')],[4,3,1])
        self.assertEqual({q['n'] for q in report['matched']['models'].values()},{1})
        self.assertEqual({q['n'] for q in report['eligible']['models'].values()},{3})
        self.assertNotEqual(report['eligible']['fixtureSha256'],report['matched']['fixtureSha256'])
        self.assertEqual(sum(report['missingComparators'].values()),2)
        with self.assertRaisesRegex(ValueError,'Repeated'):
            coverage([full,full])
        empty = evaluate_period({'AA':[]})
        self.assertEqual(empty['total']['matched']['models'],{})
        self.assertFalse(check_gate({'stability':empty,'holdout':empty})['passed'])

    def test_expected_goals_keep_zero_results(self):
        metric = expectation([1.,2.],[0,2])
        self.assertEqual((metric['bias'],metric['mae'],metric['poissonDeviance']),(.5,.5,1.))
        self.assertAlmostEqual(metric['rmse'],math.sqrt(.5))
        with self.assertRaises(ValueError):
            expectation([0.],[0])
