from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import numpy as np

from research.draw_calibration import PLAN, REPORT
from research.draw_calibration.audit_history import align, published
from research.draw_calibration.bin_check import checked_groups, fixed_groups, memberships
from research.draw_calibration.metrics import BROAD, LOSSES, screen
from research.draw_calibration.overlap import audit_overlap
from research.draw_calibration.tables import build
from research.draw_calibration.verify import (
    REPORT_HASHES, calendars, check_transfer, read_reports, replay_current, scheduled, validate_cohort,
)


class OverlapAudit(TestCase):
    def test_names_are_linked_by_schedule_before_checking_scores(self):
        games = [dict(id=11,date='2026-09-05',kickoff='2026-09-05T12:00:00Z',home=1,away=2,result=[1,0])]
        guest = [{**games[0],'home':100,'away':200}]
        self.assertEqual(align(guest,games,True),[11])
        with self.assertRaisesRegex(ValueError,'Conflicting'):
            align(guest,[{**games[0],'result':[2,0]}],True)
        with self.assertRaisesRegex(ValueError,'Ambiguous'):
            align(guest,games+[{**games[0],'id':12,'home':3,'away':4,'result':[0,2]}],True)
        with self.assertRaisesRegex(ValueError,'rescheduled'):
            align(guest,[{**games[0],'kickoff':'2026-09-05T14:00:00Z'}],True)
        with self.assertRaisesRegex(ValueError,'Non-unique'):
            align(guest+guest,games,True)

    def test_nested_snapshot_requires_exact_id_and_kickoff_on_absent_league(self):
        old = dict(fixtureId=17,kickoff='2026-09-11T12:00:00Z')
        root = dict(fixtures=[dict(**old,league='PL')])
        self.assertEqual(published(dict(**root,nightly=dict(fixtures=[old]))),[])
        for changes in (dict(fixtureId=99),dict(kickoff='2026-09-12T12:00:00Z'),dict(league='BL1')):
            with self.assertRaisesRegex(ValueError,'Unclassified'):
                published(dict(**root,prospective=dict(fixtures=[{**old,**changes}])))

    def test_known_log_cannot_be_dropped_or_reassigned_to_another_competition(self):
        groups = calendars()
        games = groups['germany1']['current']
        seen = next(r for r in games if r['id']==83204)
        games.remove(seen)
        with self.assertRaisesRegex(ValueError,'inventory'):
            audit_overlap(groups)
        groups['germany2']['current'].append({**seen,'league':'germany2'})
        with self.assertRaisesRegex(ValueError,'competition'):
            audit_overlap(groups)


class FrozenGroups(TestCase):
    def test_rebinning_and_fixed_groups_measure_different_errors_on_the_same_games(self):
        p = np.array([.19,.21])
        y = np.array([False,True])
        original = memberships(p)
        self.assertEqual(memberships(np.array([0.,.199,.2,.99,1.])).tolist(),[0,1,2,9,9])
        before,_ = fixed_groups(p,y,original,None)
        self.assertAlmostEqual(before['own'],before['fixed'])
        weights = np.array([[1,0],[0,1],[.5,.5]])
        after,reps = fixed_groups(np.array([.21,.21]),y,original,(np.arange(2),weights))
        self.assertEqual((after['up'],after['down']),(1,0))
        self.assertAlmostEqual(after['own'],.29)
        self.assertAlmostEqual(after['fixed'],.50)
        np.testing.assert_allclose(reps,[.21,.79,.50])
        self.assertIsNone(after['bins'][0]['predicted'])
        self.assertLess(after['own'],before['own'])
        self.assertGreater(after['fixed'],before['own'])

    def test_conjunctive_gate_requires_each_prespecified_criterion(self):
        delta = {k:-.001 for k in LOSSES+tuple(PLAN['reliability'])}
        pairs = {k:dict(delta=x,interval95=[-.01,-.0001]) for k,x in delta.items()}
        example = dict(n=2000,draws=350,weeks=20,paired=dict(partial=pairs),
                       macro=dict(supportedLeagues=10,methods=dict(partial=dict(bothLower=6,delta=delta))))
        total = dict(broad=deepcopy(example),matched=deepcopy(example))
        parts = [dict(delta=delta.copy()),dict(delta=delta.copy())]
        self.assertTrue(screen(total,parts,True)['passed'])
        self.assertFalse(screen(total,parts,True)['automaticPromotion'])
        self.assertFalse(screen(total,parts,False)['passed'])
        changes = [
            ('broad.n',1999),('broad.weeks',19),('broad.draws',349),('broad.macro.supportedLeagues',9),
            ('broad.macro.methods.partial.bothLower',5),('broad.macro.methods.partial.delta.drawLogLoss',0),
            ('matched.paired.partial.brier.delta',0),('broad.paired.partial.drawECE.delta',0),
            ('broad.paired.partial.logLoss.interval95',[-.02,0.])]
        for path,value in changes:
            obj = deepcopy(total)
            cursor = obj
            *steps,key = path.split('.')
            for step in steps:
                cursor = cursor[step]
            cursor[key] = value
            self.assertFalse(screen(obj,parts,True)['passed'],path)
        parts[1]['delta']['brier'] = 0
        self.assertFalse(screen(total,parts,True)['passed'])


class CommittedReports(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.saved = read_reports()

    def test_offline_worker_reconstructs_late_results_and_uncertainty(self):
        replay_current(self.saved['openligadb'])

    def test_headline_losses_intervals_and_coverage_match_the_machine_readable_report(self):
        document = (REPORT/'README.md').read_text(encoding='utf-8')
        def two_sided(pair):
            def signed(v):
                return f'{v:+.6f}'.replace('.',',').replace('-','−')
            text = signed(pair['delta'])
            if pair['interval95']:
                text += ' ['+' … '.join(map(signed,pair['interval95']))+']'
            return text
        for source,key in [('charts','stability'),('charts','oldHoldout'),
                           ('openfootball','oldHoldout'),('openfootball','oldTail'),
                           ('openligadb','withPrior')]:
            group = self.saved[source]['periods'][key]['total']['broad']
            counts = f"{group['draws']:,} / {group['n']:,}".replace(',',' ')
            changes = [two_sided(group['paired']['partial'][k]) for k in ('drawBrier','drawLogLoss')]
            ece = ' → '.join(f"{group['models'][k]['drawECE']:.6f}".replace('.',',') for k in ('v1','partial'))
            self.assertIn('| '+' | '.join([counts,*changes,ece])+' |',document)
        periods = self.saved['openligadb']['periods']
        measures = ('drawBrier','drawLogLoss','drawECE','brier','logLoss')
        for model in periods['withPrior']['total']['matched']['models'].values():
            self.assertIn('| '+' | '.join(f'{model[k]:.6f}'.replace('.',',') for k in measures)+' |',document)
        calendar = scheduled()
        for code,g in periods['withPrior']['byLeague'].items():
            counts = [calendar[code]['scheduled'],g['results'],g['broad']['n'],g['broad']['draws'],
                      g['matched']['n'],periods['currentOnly']['byLeague'][code]['broad']['n']]
            self.assertIn('| '+' | '.join(map(str,counts))+' |',document)

    def test_unchanged_bins_and_insufficient_periods(self):
        groups = checked_groups(self.saved)
        for name,periods in self.saved.items():
            for key,period in periods['periods'].items():
                self.assertFalse(period['screen']['passed'])
                self.assertFalse(period['screen']['checks']['independent'])
                for scope in ('broad','matched'):
                    g = groups[name][key][scope]
                    if not g['n']:
                        self.assertFalse(g['methods'])
                        continue
                    self.assertEqual(g['methods']['v1']['up']+g['methods']['v1']['down'],0)
                    intervals = g['methods']['partial']['interval95']
                    self.assertEqual(intervals is None,g['weeks']<PLAN['bootstrap']['minWeeks'])

    def test_stored_transfer_cannot_be_overstated(self):
        data = deepcopy(self.saved['openligadb'])
        data['independentConfirmation'] = True
        with self.assertRaisesRegex(ValueError,'transfer sample'):
            check_transfer(data)
        data['independentConfirmation'] = False
        data['periods']['priorOnCommon']['total']['broad']['fixtureSha256'] = 'different'
        with self.assertRaisesRegex(ValueError,'Different late targets'):
            check_transfer(data)

    def test_reliability_denominators_and_sample_integrity_fail_closed(self):
        broad = self.saved['charts']['periods']['oldHoldout']['total']['broad']
        damaged = deepcopy(broad)
        damaged['models']['v1']['calibration']['draw']['bins'][1]['n'] += 1
        with self.assertRaisesRegex(ValueError,'denominator'):
            validate_cohort(damaged,BROAD)
        damaged = deepcopy(broad)
        damaged['paired']['common']['drawBrier']['delta'] = .5
        with self.assertRaisesRegex(ValueError,'metric'):
            validate_cohort(damaged,BROAD)

    def test_stored_tables_are_reproducible_and_mutations_are_rejected(self):
        build(REPORT,check=True)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for name in REPORT_HASHES:
                filename = name+'.json.gz'
                (root/filename).write_bytes((REPORT/filename).read_bytes())
            (root/'bin-check.json').write_bytes((REPORT/'bin-check.json').read_bytes())
            build(root)
            (root/'summary.csv').write_bytes(b'incomplete')
            with self.assertRaisesRegex(ValueError,'Changed output'):
                build(root,check=True)
            (root/'openligadb.json.gz').write_bytes(b'invalid')
            with self.assertRaisesRegex(ValueError,'Unexpected input'):
                read_reports(root)
