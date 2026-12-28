"""Fictional fixtures, temporary stores and a test-only clock. No HTTP or D1."""
from base64 import b64encode
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from datetime import timedelta
from io import StringIO
import json
import math
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from research.hundred import reproduce
from research.forward_2027 import (DIVISIONS, FD, OL, PARAMS, PLAN, ROOT, checksum, digest, in_window, seasons,
                                   strict_load, target, timestamp, utc, vectors)
from research.forward_2027 import journal
from research.forward_2027.__main__ import main
from research.forward_2027.forecasts import history_check, history_pages, open_records, server_record
from research.forward_2027.report import report
from research.forward_2027.sources import calendar, verification
from research.forward_2027.study import failure

AT = timestamp('2027-01-02T15:00:00Z')
HOUR = timedelta(hours=1)
KICK = AT+52*HOUR


def encode(value):
    return json.dumps(value,allow_nan=False).encode()


def fd(identity=500, at=KICK, home=1, away=2, score=None):
    result = dict(home=None,away=None) if score is None else dict(home=score[0],away=score[1])
    return dict(id=identity,utcDate=utc(at),homeTeam=dict(id=home),awayTeam=dict(id=away),
                status='TIMED' if score is None else 'FINISHED',
                score=dict(duration='REGULAR',fullTime=result))


def inputs():
    return [fd(100+i,AT-timedelta(days=60-i),1 if i%2 else 10+i,10+i if i%2 else 2,(1+i%3,1))
            for i in range(18)]


def opened(g, round_no=20):
    done = g['status']=='FINISHED'
    changed = timestamp(g['utcDate'])+3*HOUR if done else AT-48*HOUR
    result = g['score']['fullTime']
    return dict(matchID=g['id'],matchDateTimeUTC=g['utcDate'],matchIsFinished=done,
                leagueSeason=2026,leagueShortcut='bl2',leagueId=4938,
                lastUpdateDateTime=utc(changed),group=dict(groupOrderID=round_no),
                team1=dict(teamId=g['homeTeam']['id']),team2=dict(teamId=g['awayTeam']['id']),
                matchResults=[dict(resultTypeKind='After90Minutes',resultTypeID=2,
                              pointsTeam1=result['home'],pointsTeam2=result['away'])] if done else [])


def packet(g=None,at=AT,code='PL'):
    g = fd() if g is None else g
    events = [{**row,'__year':2026} for row in inputs()]
    f = dict(fixtureId=g['id'],kickoff=g['utcDate'],season=2026,
             homeId=g['homeTeam']['id'],awayId=g['awayTeam']['id'])
    p,_,goals = reproduce(f,events,dict(parameters=PARAMS,frozenAt=utc(at)))
    return dict(schemaVersion=1,provider=FD,market=PLAN['market'],league=code,year=2026,
                modelVersion=PLAN['model'],trust='server-recorded',kickoffAt=g['utcDate'],
                fixtureId=g['id'],homeId=f['homeId'],awayId=f['awayId'],createdAt=utc(at),
                predictionId=f"fd:{g['id']}:{PLAN['model']}",savedAt=utc(at),
                sources=[dict(provider=FD,path=f'/competitions/{code}/matches?season=2026',fetchedAt=utc(at))],
                fixtureChecks=[dict(status='TIMED',fetchedAt=utc(at)) for _ in range(2)],
                parameters=dict(PARAMS),inputs=events,probabilities=p,expectedGoals=goals)


def season(games,code='PL',year=2026):
    return encode(dict(competition=dict(code=code),filters=dict(season=year),
                       matches=games,resultSet=dict(count=len(games))))


def page(*items,cursor=None):
    return encode(dict(items=items,nextCursor=cursor))


def history(p=None,**latest):
    return [page(dict(prediction=p or packet(),latest=latest or dict(status='pending')))]


def game():
    return calendar(season([fd()]),'PL',2026,AT)['games'][0]


class InputTests(unittest.TestCase):
    def test_registered_mappings_and_exact_boundaries(self):
        self.assertEqual(len(DIVISIONS),13)
        self.assertEqual(sum(len(seasons(c)) for c in DIVISIONS),25)
        self.assertEqual(seasons('BSA'),[2027])
        self.assertEqual([target(d) for d in ('2026-12-31','2027-01-01','2027-12-31','2028-01-01')],
                         [False,True,True,False])
        for hours,yes in [(23.999,False),(24,True),(168,True),(168.001,False)]:
            self.assertEqual(in_window(AT+hours*HOUR,AT),yes)
        for value in ('2027-02-29T00:00:00Z','2027-01-01T00:00:00','2027-01-02',
                      '2027-01-01T00:00:00.1234567Z','2027-01-01T00:00:00+01:00',None):
            with self.assertRaisesRegex(ValueError,'invalid_utc_time'):
                timestamp(value)
        for raw in (b'{"a":1,"a":2}',b'1e999',b'NaN'):
            with self.assertRaises(ValueError):
                strict_load(raw)

    def test_raw_calendar_identity_and_score_controls(self):
        for bad in (dict(utcDate='tomorrow'),dict(homeTeam=dict(id=True)),
                    dict(status='IN_PLAY'),dict(status='SUSPENDED'),
                    dict(lastUpdated=utc(AT+HOUR)),dict(status='FINISHED'),dict(stage='FINAL')):
            games = calendar(season([{**fd(),**bad}]),'PL',2026,AT)['games']
            self.assertTrue(games[0]['issues'])
        for raw in (season([fd()],'SA'),season([fd()],'PL',2027),season([{**fd(),'id':-1}]),
                    encode({**json.loads(season([fd()])),'resultSet':{'count':2}}),
                    encode({**json.loads(season([fd()])),'filters':{'season':2026,'status':'FINISHED'}})):
            with self.assertRaises(ValueError):
                calendar(raw,'PL',2026,AT)
        for duplicate in (fd(),fd(600,at=KICK+HOUR),fd(600,home=5)):
            rows = calendar(season([fd(),duplicate]),'PL',2026,AT)['games']
            self.assertTrue(all(g['issues'] for g in rows))
        final = calendar(season([fd(score=(0,0))]),'PL',2026,KICK+2*HOUR)['games'][0]
        self.assertEqual(verification(final,KICK+2*HOUR),'too_early_to_verify')
        self.assertIsNone(verification(final,KICK+4*HOUR))

    def test_history_pages_preserve_duplicates_and_refuse_truncated_quality(self):
        items = [dict(prediction=dict(fixtureId=i,predictionId=str(i),savedAt=utc(AT)))
                 for i in range(120,100,-1)]
        cursor = b64encode(encode([utc(AT),'101'])).decode()
        first = page(*items,cursor=cursor)
        for pages in ([first],[first,page()],[first,page(items[0])],[page(*items,cursor='!!!')],
                      [encode(dict(fixtures=[]))],[page({})],[page(),page()]):
            with self.assertRaises(ValueError):
                history_pages(pages)
        self.assertEqual(len(history_pages([first,page(dict(prediction=dict(
            fixtureId=100,predictionId='100',savedAt=utc(AT))))])),21)
        duplicate = dict(prediction=packet())
        both = history_pages([page(duplicate,duplicate)])[500]
        self.assertEqual(history_check(both,game(),AT)['review'],'duplicate_server_prediction')

    def test_independent_v1_replay_and_temporal_fence(self):
        p = packet()
        record = server_record(p,game(),'PL',2026,AT)
        self.assertEqual(record['models']['v1'],p['probabilities'])
        self.assertEqual(record['serverSha256'],digest(p))
        self.assertEqual(set(record['models']),{'v1','common','partial','league'})
        self.assertNotIn('league',vectors('PPL',p['probabilities']))
        for key,value in [('modelVersion','v2'),('trust','browser'),('market','scores'),('year',2027),
                          ('kickoffAt',utc(KICK+HOUR)),('savedAt',utc(AT+HOUR)),('homeId',True),
                          ('probabilities',[.3,.5,.2]),('probabilities',[True,0,0]),
                          ('sources',[]),('inputs',p['inputs']*2)]:
            with self.subTest(key=key),self.assertRaises(ValueError):
                server_record({**p,key:value},game(),'PL',2026,AT)
        for path,value in [('id',500),('id',101),('utcDate',utc(AT-3*HOUR))]:
            bad = deepcopy(p)
            bad['inputs'][0][path] = value
            with self.assertRaises(ValueError):
                server_record(bad,game(),'PL',2026,AT)
        for when in (AT+HOUR,AT-25*HOUR):
            bad = deepcopy(p)
            bad['sources'][0]['fetchedAt'] = utc(when)
            with self.assertRaises(ValueError):
                server_record(bad,game(),'PL',2026,AT)

    def test_local_worker_is_exact_and_skips_unconfirmed_inputs(self):
        rows = [opened(g,i+1) for i,g in enumerate(inputs())]+[opened(fd())]
        games = calendar(encode(rows),'bl2',2026,AT)['games']
        result = open_records(games[-1:],games,'bl2',2026,AT,AT,set())[500]
        self.assertEqual(result['inputCount'],18)
        self.assertEqual(result['origin'],'local-worker')
        for actual,expected in zip(result['models']['v1'],packet()['probabilities']):
            self.assertAlmostEqual(actual,expected,places=12)
        rows[0]['lastUpdateDateTime'] = utc(AT+HOUR)
        rows[1]['lastUpdateDateTime'] = utc(AT-HOUR)[:-1]  # no offset, apply +14h
        rows[2]['matchResults'] *= 2
        games = calendar(encode(rows),'bl2',2026,AT)['games']
        self.assertEqual(verification(games[1],AT),'update_not_yet_confirmed')
        self.assertTrue(games[2]['issues'])
        result = open_records(games[-1:],games,'bl2',2026,AT,AT,{103})[500]
        self.assertEqual(result,dict(reason='insufficient_history'))


class OfflineStore(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = self.root/'ledger'
        clock = patch.object(journal,'clock',return_value=AT)
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.genesis = journal.initialize(self.store).head
        self.originals = {}

    def save(self,data):
        sha = checksum(data)
        path = self.root/(sha+'.json')
        path.write_bytes(data)
        self.originals[sha] = path
        return str(path)

    def add(self,at=AT,games=None,pages=None,code='PL',year=2026,observed=None,raw=None,expect=None):
        self.clock.return_value = at
        if raw is None:
            raw = season(inputs()+([fd()] if games is None else games),code,year)
        pages = history() if pages is None else pages
        for body in [raw,*pages]:
            self.save(body)
        return journal.access(self.store,expect_head=expect,
            change=lambda s,t:s.prepare(code,year,observed or at,raw,pages,t))

    def read(self):
        return journal.access(self.store,archive=self.originals)

    def cli(self,*args,ok=True):
        out,err = StringIO(),StringIO()
        with redirect_stdout(out),redirect_stderr(err):
            result = main(list(args))
        self.assertEqual(result,0 if ok else 2,err.getvalue())
        return json.loads((out if ok else err).getvalue())


class JournalTests(OfflineStore):
    def test_every_import_counts_but_one_match_has_exactly_one_forecast(self):
        first = self.add(expect=self.genesis)
        before = deepcopy(first.get('PL',500).prediction)
        self.assertEqual(before['registeredAt'],utc(AT))
        self.assertEqual(before['receipt'],first.head)
        self.assertEqual(before['provider'],FD)
        self.assertEqual(before['fixtureId'],500)
        self.assertEqual(before['savedAt'],utc(AT))
        self.add(AT+HOUR)
        self.add(KICK+2*HOUR,[fd(score=(1,1))])
        interim = report(self.read())
        self.assertEqual(interim['coverage']['reasons'],{'too_early_to_verify':1})
        self.assertEqual(interim['paired']['total']['broad']['models'],{})
        self.add(KICK+4*HOUR,[fd(score=(1,1))])
        after = self.read()
        self.assertEqual(after.get('PL',500).prediction,before)
        self.assertEqual(after.seq,4)
        self.assertEqual(after.get('PL',500).result,[1,1])
        self.assertEqual(report(after)['coverage']['observed'],1)
        self.assertTrue(after.replayed)

    def test_wrong_time_fails_before_commit(self):
        with self.assertRaisesRegex(ValueError,'future_calendar'):
            self.add(observed=AT+HOUR)
        one = self.add()
        with self.assertRaisesRegex(ValueError,'calendar_time_reversed'):
            self.add(AT+HOUR,observed=AT-HOUR)
        with self.assertRaisesRegex(ValueError,'clock_reversed'):
            self.add(AT-HOUR)
        self.clock.return_value = AT
        self.assertEqual(self.read().head,one.head)
        with self.assertRaisesRegex(ValueError,'study_closed'):
            self.add(journal.CLOSE)
        self.assertEqual(report(self.read())['phase'],'closed')
        self.assertEqual(self.read().seq,1)

    def test_post_write_time_controls_admission(self):
        self.clock.side_effect = [KICK-24*HOUR,KICK-24*HOUR+timedelta(microseconds=1)]
        # The server was ready 52h early. The local write missed by 1 microsecond.
        self.add(KICK-24*HOUR)
        self.clock.side_effect = None
        self.clock.return_value = KICK
        study = self.read()
        self.assertIsNone(study.get('PL',500).prediction)
        self.assertEqual(report(study)['coverage']['reasons'],{'missed_commit_cutoff':1})

    def test_stale_receipt_cannot_establish_a_result_or_forecast(self):
        stale = self.add(observed=AT-25*HOUR)
        self.assertIsNone(stale.get('PL',500).prediction)
        self.assertEqual(stale.get('PL',500).reason,'stale_calendar')
        self.add()
        self.add(KICK+31*HOUR,[fd(score=(1,0))],observed=KICK+6*HOUR)
        self.assertIsNone(self.read().get('PL',500).result)
        self.add(KICK+32*HOUR,[fd(score=(1,0))])
        study = self.read()
        self.assertEqual(study.get('PL',500).result,[1,0])
        self.assertEqual(report(study)['calendars']['PL/2026']['stale'],2)

    def test_late_delivery_never_backfills_even_with_valid_server_timestamp(self):
        self.add(KICK+6*HOUR,[fd(score=(0,0))])
        study = self.read()
        self.assertIsNone(study.get('PL',500).prediction)
        self.assertEqual(report(study)['coverage']['reasons'],{'missed_registration_window':1})

    def test_seal_mismatch_and_external_truncation_anchor(self):
        first = self.add()
        with self.assertRaisesRegex(ValueError,'store_not_empty'):
            journal.initialize(self.store)
        with self.assertRaisesRegex(ValueError,'unexpected_head'):
            self.add(AT+HOUR,expect=self.genesis)
        self.assertEqual(self.read().seq,1)
        receipt = self.store/'receipts/00000001.json'
        original = json.loads(receipt.read_bytes())
        receipt.chmod(0o600)
        receipt.write_bytes(encode({**original,'head':'f'*64}))
        with self.assertRaisesRegex(ValueError,'broken_receipt_chain'):
            self.read()
        receipt.unlink()
        with self.assertRaisesRegex(ValueError,'unexpected_head'):
            journal.access(self.store,expect_head=first.head)
        self.assertEqual(self.read().orphan_count,1)

    def test_modified_body_and_missing_original_are_rejected(self):
        self.add()
        with self.assertRaisesRegex(ValueError,'missing_original'):
            journal.access(self.store,archive={})
        receipt = json.loads((self.store/'receipts/00000001.json').read_bytes())
        body = self.store/'bodies'/(receipt['entry']['bodySha256']+'.json')
        event = json.loads(body.read_bytes())
        event['evidence'][0]['prediction']['models']['partial'] = [.8,.1,.1]
        body.chmod(0o600)
        body.write_bytes(encode(event))
        with self.assertRaisesRegex(ValueError,'body_mismatch'):
            self.read()

    def test_inconsistent_confirmations_are_sticky_even_for_two_draws(self):
        self.add()
        first = self.add(KICK+4*HOUR,[fd(score=(1,1))])
        self.add(KICK+5*HOUR,[fd(score=(2,2))])
        self.add(KICK+6*HOUR,[fd(score=(1,1))])
        study = self.read()
        self.assertEqual(study.get('PL',500).prediction,first.get('PL',500).prediction)
        self.assertEqual(study.get('PL',500).review,{'conflicting_result'})
        self.assertEqual(study.get('PL',500).result,[1,1])
        self.assertEqual(report(study)['paired']['total']['broad']['n'],0)

    def test_server_observation_is_a_veto_never_a_label(self):
        self.add()
        settled = history(status='settled',checkedAt=utc(KICK+4*HOUR),kickoffAt=utc(KICK),
                          providerStatus='FINISHED',result=dict(home=3,away=0))
        study = self.add(KICK+5*HOUR,pages=settled)
        self.assertIsNone(study.get('PL',500).result)
        self.add(KICK+6*HOUR,[fd(score=(2,0))])
        self.assertIn('conflicting_result',self.read().get('PL',500).review)

    def test_mutated_server_snapshot_after_kickoff_cannot_replace_first(self):
        before = self.add()
        changed = packet()
        changed['probabilities'] = [.9,.05,.05]
        self.add(KICK+4*HOUR,[fd(score=(1,0))],history(changed))
        study = self.read()
        self.assertEqual(study.get('PL',500).prediction,before.get('PL',500).prediction)
        self.assertIn('conflicting_snapshot',study.get('PL',500).review)
        self.assertEqual(report(study)['coverage']['states']['excluded'],1)

    def test_server_history_conflict_is_checked_before_freeze(self):
        games = inputs()
        games[8]['score']['fullTime']['home'] += 1
        initial = self.add(raw=season(games+[fd()]))
        self.assertEqual(initial.get('PL',500).reason,'conflicting_server_input')
        self.assertIsNone(initial.get('PL',500).prediction)
        corrected = self.add(AT+HOUR)
        self.assertIsNone(corrected.get('PL',500).prediction)
        self.assertIn('conflicting_result',corrected.get('PL',108).review)

    def test_missing_wrong_version_and_malformed_do_not_become_forecasts(self):
        early = self.add(pages=[])
        self.assertEqual(early.get('PL',500).reason,'history_unavailable')
        self.assertEqual(self.add(pages=[page()]).get('PL',500).reason,'missing_server_prediction')
        wrong = {**packet(),'modelVersion':'other'}
        self.assertEqual(self.add(pages=history(wrong)).get('PL',500).reason,'wrong_model')
        invalid = {**packet(),'inputs':[None]*20}
        self.assertEqual(self.add(pages=history(invalid)).get('PL',500).reason,'invalid_server_record')
        self.clock.return_value = KICK
        summary = report(self.read())
        self.assertEqual(summary['coverage']['states']['missed'],1)
        self.assertEqual(summary['coverage']['registered'],0)

    def test_calendar_union_keeps_missing_malformed_and_reappearing_fixture(self):
        self.add(games=[fd(),{**fd(501),'utcDate':'bad'}])
        missing = report(self.add(AT+HOUR,games=[]))
        self.assertEqual(missing['coverage']['observed'],1)
        self.assertEqual(missing['coverage']['undated'],1)
        self.assertEqual(missing['coverage']['states']['missing'],1)
        self.assertEqual(missing['calendars']['PL/2026']['currentlyMissing'],2)
        self.add(KICK+4*HOUR,[fd(score=(2,0))])
        self.assertEqual(report(self.read())['coverage']['states']['scored'],1)

    def test_postponement_and_time_or_side_changes_never_reenter(self):
        self.add()
        self.add(AT+HOUR,[{**fd(),'status':'POSTPONED'}])
        self.add(AT+2*HOUR,[fd(at=KICK+HOUR,away=4)])
        self.add(KICK+6*HOUR,[fd(score=(1,2))])
        study = self.read()
        self.assertTrue({'postponed','changed_kickoff','changed_identity'}<=study.get('PL',500).review)
        self.assertEqual(report(study)['coverage']['states']['excluded'],1)

    def test_reissued_id_and_duplicate_calendar_quarantine_all_participants(self):
        self.add()
        self.add(AT+HOUR,[fd(501,at=KICK+48*HOUR)])
        self.add(AT+2*HOUR,[fd(502,home=40,away=41),fd(502,home=40,away=41)])
        study = self.read()
        for i in (500,501):
            self.assertIn('repeated_leg',study.get('PL',i).review)
        self.assertIn('duplicate_fixture',study.get('PL',502).review)
        self.assertEqual(report(study)['coverage']['states']['excluded'],3)
