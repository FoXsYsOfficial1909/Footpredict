"""Tests for the post-hoc, score-independent linkage and separate draw diagnostics."""
from datetime import date
import json
import math
import unittest
from unittest.mock import patch

from research.league_audit import PLAN_FILE
from research.league_audit.agreement import compare, filtered, match_fixtures
from research.league_audit.draws import draw_metrics
from research.league_audit.sources import League, Result, CHARTS
from research.league_audit.supplement import render, versus_v1


def game(day,home='H',away='A',score=(1,0)):
    d = date(2025,1,day)
    return Result(d,2024,home,away,*score,d.isoformat())


class AgreementTests(unittest.TestCase):
    def test_one_to_one_alignment_never_looks_at_score(self):
        names = dict(h='H',a='A')
        left = [game(1),game(9)]
        right = [game(2,'h','a',(2,0)),game(9,'h','a',(0,0))]
        self.assertEqual(match_fixtures(left,right,names),[(0,0),(1,1)])
        self.assertEqual(match_fixtures(left,[game(1,'a','h')],names),[])
        self.assertEqual(match_fixtures(left,[game(3,'h','a')],names),[])
        self.assertEqual(match_fixtures(left,right+[game(1,'h','a')],names),[(1,1)])
        self.assertEqual(match_fixtures(left+[game(3)],right,names),[(1,1)])
        with self.assertRaisesRegex(ValueError,'one-to-one'):
            match_fixtures(left,right,dict(a='H',h='H'))

    def test_same_outcome_different_score_excluded_before_replay_in_both_sources(self):
        # Space repeat pairings beyond the one-day time-zone tolerance.
        rows = [game(1),game(5),game(9)]
        charts = League('fc','FC',results=rows,raw=3)
        other = League('of','OF',results=[game(1,score=(2,0)),game(5,score=(0,1)),game(9)],raw=3)
        original = {'charts':{'fc':charts},'openfootball':{'of':other}}
        stats,excluded = compare(original,{'of':dict(chartsCode='fc',teams=dict(H='H',A='A'))})
        self.assertEqual((stats['of']['differentScore'],stats['of']['differentOutcome']),(2,1))
        for source, league in [('charts',charts),('openfootball',other)]:
            manifest = dict(leagues={league.code:league.describe(CHARTS)},eventIds=[])
            with patch('research.league_audit.agreement.read_manifest',return_value=manifest), \
                 patch('research.league_audit.agreement.replay_league',return_value=([],[])) as replay, \
                 patch('research.league_audit.agreement.check_league'):
                filtered(source,original[source],excluded[source],None)
                replayed = replay.call_args.args[0]
                self.assertEqual(replayed.results,[game(9)])
                self.assertEqual(replayed.issues['disputed_score'],2)
                self.assertEqual(len(league.results),3)
                self.assertFalse(league.issues)

    def test_draw_is_binary_event_even_when_never_top(self):
        rows = [dict(league='aa',date='2025-01-01',kickoff='2025-01-01',id=i,actual=i,
                     v1=[.6,.25,.15],base=[.5,.1,.4]) for i in (0,1)]
        stats = draw_metrics(rows,('v1','base'))
        self.assertEqual((stats['n'],stats['draws']),(2,1))
        self.assertEqual(stats['models']['v1']['bias'],-.25)
        self.assertAlmostEqual(stats['models']['v1']['brier'],.25**2+.75**2)
        self.assertAlmostEqual(stats['models']['v1']['logloss'],-math.log(.25*.75)/2)
        self.assertIsNone(stats['models']['v1']['biasInterval95'])
        self.assertEqual(draw_metrics([],('v1','base'))['models'],{})
        with self.assertRaisesRegex(ValueError,'duplicate'):
            draw_metrics(rows+rows,('v1','base'))

    def test_reversed_contrast_reverses_interval(self):
        pair = {k:{'delta':-.02,'interval95':[-.03,-.01]} for k in ('brier','logloss')}
        self.assertEqual(versus_v1({'v1-base':pair},'base'),['0,020000 [0,010000 … 0,030000]']*2)

    def test_separate_cohorts_and_generated_outputs(self):
        folder = PLAN_FILE.parent
        result = json.loads((folder/'source-check.json').read_bytes())
        draws = json.loads((folder/'draws.json').read_bytes())
        self.assertEqual(len(result['divisions']),28)
        self.assertEqual([result['totals'][k] for k in ('pairs','differentScore','differentOutcome')],
                         [15463,184,129])
        self.assertTrue(result['exploratory'])
        for source,n,available,matched,clean,before,after in [
                ('charts',76560,23105,23019,22836,5959,5906),
                ('openfootball',21382,4613,4149,3966,1084,1040)]:
            self.assertFalse(result[source]['screen']['passed'])
            self.assertEqual(result[source]['accepted'],n)
            self.assertEqual(result[source]['periods']['holdout']['eligible']['n'],available)
            main = draws[source]['primary']['holdout']['matched']
            sensitive = draws[source]['sensitivity']['holdout']['matched']
            self.assertEqual([main['n'],sensitive['n'],main['draws'],sensitive['draws']],
                             [matched,clean,before,after])
            self.assertNotEqual(main['fixtureSha256'],sensitive['fixtureSha256'])
            for cohort in (main,sensitive):
                self.assertEqual(len(cohort['models']),6)
                for key,v in cohort['models'].items():
                    self.assertAlmostEqual(v['calibration']['observed'],cohort['draws']/cohort['n'])
                    if key != 'v1':
                        for metric in ('brier','logloss'):
                            self.assertAlmostEqual(cohort['paired'][key][metric]['delta'],
                                                   v[metric]-cohort['models']['v1'][metric])
        for name,contents in render(folder).items():
            self.assertEqual((folder/name).read_bytes(),contents.encode(),name)
