from collections import Counter
from datetime import datetime, timezone
import gzip
import json
from unittest import TestCase

from research.draw_calibration import PLAN, REPORT
from research.draw_calibration.archive import end_score, late_counts
from research.draw_calibration.linkage import projected, duplicates, disagreements, upper_time
from research.draw_calibration.later import verify
from research.draw_calibration.overlap import BOUNDS, OBSERVED, REVIEW, check_window, target


def row(identity, day, home, away, score, round_id=1):
    return dict(id=identity, date=day, league='sample', season=2026, round=round_id,
                kickoff=day+'T14:00:00Z',updated=day+'T20:00:00Z',home=home,away=away,result=score)


class LateSources(TestCase):
    def test_schedule_covers_unfinished_and_invalid_without_labeling_missing_results(self):
        games = [dict(matchDateTimeUTC=day+'T15:00:00Z',matchIsFinished=finished) for day,finished in
                 [('2026-10-26',True),('2026-10-27',False),('2026-12-22',True),
                  ('2026-12-26',True),('2026-12-27',True)]]
        rows = [(1,12,1,games[i]['matchDateTimeUTC']) for i in (0,2,4)]
        self.assertEqual(late_counts(games,rows),dict(scheduled=3,unfinished=1,invalid=1,recorded=1))
        with self.assertRaisesRegex(ValueError,'Impossible'):
            late_counts(games,rows*3)

    def test_regulation_only_and_no_inferred_or_disputed_scores(self):
        final = dict(resultTypeKind='After90Minutes',resultTypeID=2,pointsTeam1=1,pointsTeam2=0)
        game = dict(matchIsFinished=True,matchResults=[final])
        self.assertEqual(end_score(game),(1,0))
        for changes in (dict(matchIsFinished=False),dict(matchResults=[]),
                        dict(matchResults=[final,{**final,'pointsTeam1':2}]),
                        dict(matchResults=[{**final,'resultTypeKind':'AfterExtraTime'}]),
                        dict(matchResults=[{**final,'pointsTeam2':True}]),
                        dict(goals=[dict(scoreTeam1=1,scoreTeam2=1)])):
            self.assertIsNone(end_score({**game,**changes}))

    def test_both_sides_of_repetition_are_removed_even_when_dates_differ(self):
        a = row(100,'2026-09-25',1,2,[0,1])
        b = row(101,'2026-10-20',1,2,[1,1],4)
        c = row(102,'2026-10-15',2,1,[1,3],3)
        self.assertEqual(duplicates([a,b,c]),{0,1})
        self.assertEqual(duplicates([a,c]),set())
        self.assertEqual(duplicates([a,{**c,'date':a['date'],'league':'other'}]),{0,1})
        self.assertEqual(duplicates([a,{**c,'id':100}]),{0,1})

    def test_conflicts_are_detected_from_both_scores_before_history(self):
        a = row(1,'2026-09-01',10,20,[1,1])
        b = row(2,'2026-09-02',10,20,[2,2])
        rejected, counts = disagreements([a],[b])
        self.assertEqual(rejected,{0})  # same result class is still a disputed score
        self.assertEqual(counts['conflicts'],1)
        self.assertEqual(disagreements([a],[a,b])[1]['ambiguous'],1)
        self.assertEqual(disagreements([a],[{**a,'home':20,'away':10}])[0],{0})
        self.assertEqual(disagreements([a],[{**b,'date':'2026-09-04'}])[1]['pairs'],0)

    def test_conservative_time_guard_and_independent_crosscheck(self):
        self.assertEqual(upper_time('2026-09-30T12:45:00'),datetime(2026,10,1,2,45,tzinfo=timezone.utc))
        self.assertEqual(upper_time('2026-09-30T12:45:00+02:00'),datetime(2026,9,30,10,45,tzinfo=timezone.utc))
        earlier = row(11,'2026-09-10',1,2,[0,0])
        game = row(12,'2026-11-01',3,4,[1,2],2)
        earlier['updated'] = '2026-10-31T14:00:00.001Z'
        group = dict(current=[earlier,game],prior=[])
        response = dict(id=12,inputIds=[],delayed=1,reason='league_under_15')
        _, stats = verify(group,[response],False)
        self.assertEqual(stats['delayedTargets'],1)
        with self.assertRaisesRegex(ValueError,'Mismatched late Worker history'):
            verify(group,[{**response,'inputIds':[11]}],False)
        with self.assertRaisesRegex(ValueError,'Mismatched late Worker history'):
            verify(group,[{**response,'inputIds':[12]}],False)

    def test_project_log_embargo_is_uniform_half_open_and_cannot_move_a_reviewed_game(self):
        check_window(REVIEW)
        for changes in [dict(gapCalendarDays=3),dict(independentConfirmation=True),
                        dict(bounds=PLAN['laterSearch']),dict(postHoc=False)]:
            with self.assertRaisesRegex(ValueError,'Unregistered'):
                check_window({**REVIEW,**changes})
        for day, eligible in [('2026-10-26',False),('2026-10-27',True),
                              ('2026-12-26',True),('2026-12-27',False)]:
            self.assertEqual(target(dict(id=42,date=day)),eligible)
        for key in OBSERVED['openLigaDBIds']:
            with self.assertRaisesRegex(ValueError,'Previously reviewed'):
                target(dict(id=key,date=BOUNDS[0]))

    def test_real_fixture_and_week_counts_are_not_a_claim_of_independence(self):
        results = json.loads(gzip.decompress((REPORT/'openligadb.json.gz').read_bytes()))
        data = projected()
        repeated = duplicates(data)
        self.assertEqual(len(repeated),2)
        self.assertEqual({data[i]['league'] for i in repeated},{'germany-north'})
        self.assertEqual(len(data),867)
        self.assertGreater(PLAN['laterSearch'][0],PLAN['periods']['oldTail'][1])
        population = Counter(r['league'] for i,r in enumerate(data) if i not in repeated and target(r))
        self.assertEqual(sum(population.values()),336)
        self.assertEqual(sum(r['reviewed'] for r in results['overlap'].values()),11)
        self.assertEqual(sum(r['excluded'] for r in results['overlap'].values()),182)
        self.assertTrue(results['previouslyReviewed'])
        self.assertFalse(results['independentConfirmation'])
        phases = results['periods']
        self.assertEqual({k:g['results'] for k,g in phases['withPrior']['byLeague'].items()},population)
        for key,n,count,draws in [('withPrior',324,288,68),('currentOnly',299,263,62),
                                  ('priorOnCommon',299,263,62)]:
            total=phases[key]['total']['broad']
            self.assertEqual(phases[key]['bounds'],BOUNDS)
            self.assertEqual(total['n'],n)
            self.assertEqual(total['draws'],draws)
            self.assertEqual(total['weeks'],9)
            self.assertEqual(phases[key]['total']['matched']['n'],count)
            self.assertFalse(phases[key]['screen']['passed'])
            self.assertFalse(phases[key]['screen']['checks']['independent'])
        for kind in ('broad','matched'):
            a,b = (phases[key]['total'][kind] for key in ('currentOnly','priorOnCommon'))
            self.assertEqual(a['fixtureSha256'],b['fixtureSha256'])
            self.assertEqual(a['draws'],b['draws'])
        self.assertEqual(sum(m['withPrior']['priorOnlyForecasts'] for m in results['coverage'].values()),24)
        self.assertEqual(sum(m['sourceCheck']['pairs'] for m in results['coverage'].values()),99)
