"""Fictional fixtures, temporary stores and a test-only clock. No HTTP or D1."""
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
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
from research.forward_2027.report import report, scores
from research.forward_2027.sources import calendar, source_time, verification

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
        bad = deepcopy(p)
        for item in bad['fixtureChecks']:
            item['fetchedAt'] = utc(AT-HOUR)
        with self.assertRaisesRegex(ValueError,'future_input_source'):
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

    def test_bad_winner_half_or_embedded_score_is_excluded(self):
        early = {**fd(score=(1,0)),'lastUpdated':utc(KICK-HOUR)}
        g = calendar(season([early]),'PL',2026,KICK+5*HOUR)['games'][0]
        self.assertIn('result_updated_before_kickoff',g['issues'])
        for patch_score in (dict(winner='HOME_TEAM'),dict(halfTime=dict(home=3,away=0)),
                            dict(regularTime=dict(home=1,away=1)),dict(duration='EXTRA_TIME')):
            row = fd(score=(1,2))
            row['score'].update(patch_score)
            g = calendar(season([row]),'PL',2026,KICK+5*HOUR)['games'][0]
            self.assertTrue(g['issues'])
            self.assertIsNone(g['score'])
        g = fd()
        g['score']['halfTime'] = dict(home=1,away=0)
        self.assertIn('upcoming_with_result',calendar(season([g]),'PL',2026,AT)['games'][0]['issues'])
        for payload in (dict(checkedAt=utc(AT+HOUR)),dict(kickoffAt=utc(KICK+HOUR)),
                        dict(result=dict(home=0,away=0)),dict(providerStatus='FINISHED')):
            items = history_pages(history(status='pending',**payload))[500]
            self.assertEqual(history_check(items,game(),AT)['review'],'invalid_server_result')

    def test_open_metadata_binds_hash_season_source_and_timestamp(self):
        raw = encode([opened(fd())])
        meta = dict(url='https://api.openligadb.de/getmatchdata/bl2/2026',
                    asof='Sat, 02 Jan 2027 15:00:00 GMT',sha256=checksum(raw))
        self.assertEqual(source_time('bl2',2026,raw,encode(meta)),AT)
        for changes in (dict(sha256='bad'),dict(asof='tomorrow'),dict(url='wrong')):
            with self.assertRaises(ValueError):
                source_time('bl2',2026,raw,encode({**meta,**changes}))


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
    def test_concurrent_writers_serialize_and_external_head_guards_against_races(self):
        raw,pages = season(inputs()+[fd()]),history()
        def change(study,at):
            return study.prepare('PL',2026,at,raw,pages,at)
        def race(_):
            try:
                return journal.access(self.store,expect_head=self.genesis,change=change).seq
            except ValueError as exc:
                return str(exc)
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(race,range(2))),[1,'unexpected_head'])
        self.assertEqual(journal.access(self.store).seq,1)
        self.assertEqual(journal.access(self.store).orphan_count,0)

    def test_interrupted_body_without_receipt_cannot_be_recovered_as_a_forecast(self):
        publish = journal.publish
        def interrupted(path,value):
            if path.parent.name=='receipts':
                raise OSError('interrupted')
            publish(path,value)
        with patch.object(journal,'publish',side_effect=interrupted),self.assertRaises(OSError):
            self.add()
        self.assertEqual(self.read().orphan_count,1)
        self.assertEqual(self.read().seq,0)
        late = self.add(KICK+5*HOUR,[fd(score=(1,1))])
        r = report(late)
        self.assertFalse(r['gates']['noOrphans'])
        self.assertEqual(r['coverage']['registered'],0)
        self.assertIsNone(self.read().get('PL',500).prediction)

    def test_calendar_in_one_source_cannot_rescue_missing_forecast_in_another(self):
        self.add(pages=[])
        prior = [opened(g,i+1) for i,g in enumerate(inputs())]
        self.add(code='bl2',pages=[],raw=encode(prior+[opened(fd())]))
        self.add(KICK+6*HOUR,[fd(score=(1,1))])
        self.add(KICK+6*HOUR,code='bl2',pages=[],raw=encode(prior+[opened(fd(score=(1,0)))]))
        r = report(self.read())
        c = r['coverage']
        self.assertEqual((c['verifiedOutcomes'],c['unforecastedOutcomes'],c['unforecastedDraws']),(2,1,1))
        self.assertEqual(c['scoredOfVerified'],.5)
        self.assertEqual(c['pastDeadlineWithRegistration'],1)
        self.assertEqual(r['byProvider'][FD]['total']['broad']['n'],0)
        self.assertEqual(r['byProvider'][OL]['total']['broad']['n'],1)
        self.assertEqual(r['paired']['total']['broad']['draws'],0)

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

    def test_delayed_blank_final_can_mature_but_a_withdrawal_remains_vetoed(self):
        self.add()
        blank = {**fd(),'status':'FINISHED'}
        pending = self.add(KICK+4*HOUR,[blank])
        self.assertEqual(report(pending)['coverage']['reasons'],{'missing_regulation_score':1})
        self.assertIsNone(pending.get('PL',500).result)
        later = self.add(KICK+5*HOUR,[fd(score=(0,0))])
        self.assertEqual(report(later)['coverage']['states']['scored'],1)
        self.add(KICK+6*HOUR,[blank])
        self.add(KICK+7*HOUR,[fd(score=(0,0))])
        self.assertIn('withdrawn_result',self.read().get('PL',500).review)

    def test_open_blank_results_never_become_zero_goals(self):
        row = opened(fd(score=(1,0)))
        row['matchResults'] = []
        g = calendar(encode([row]),'bl2',2026,KICK+5*HOUR)['games'][0]
        self.assertEqual(verification(g,KICK+5*HOUR),'missing_regulation_score')
        self.assertIsNone(g['score'])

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
        trace = self.cli('verify','--store',str(self.store),'--fixture','PL/500')['fixture']
        self.assertEqual(trace['firstRegistration'],before.get('PL',500).prediction)
        self.assertIn('conflicting_snapshot',trace['review'])
        self.assertIsNone(trace['verifiedScore'])
        err = self.cli('verify','--store',str(self.store),'--fixture','PD/500',ok=False)
        self.assertEqual(err['error'],'fixture_not_found')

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


class EntryPointTests(OfflineStore):
    def test_server_metadata_uses_original_fetch_time_not_cache_delivery(self):
        store = ['--store',str(self.store)]
        raw = season(inputs()+[fd()])
        meta = {'X-FootPredict-Fetched-At':utc(AT-25*HOUR),'Date':'Sat, 02 Jan 2027 15:00:00 GMT'}
        self.cli('ingest',*store,'--league','PL','--season','2026',
                 '--calendar',self.save(raw),'--metadata',self.save(encode(meta)),
                 '--history',self.save(history()[0]))
        r = report(self.read())
        self.assertEqual(r['calendars']['PL/2026']['metadataTimes'],1)
        self.assertEqual(r['coverage']['registered'],0)
        self.assertEqual(r['coverage']['reasons'],{'stale_calendar':1})

    def test_all_unforecasted_calendar_rows_remain_visible_over_two_hundred(self):
        rows = [fd(500+i,home=3000+2*i,away=3001+2*i) for i in range(241)]
        self.add(raw=season(rows),pages=[])
        self.clock.return_value = KICK
        r = report(self.read())
        self.assertEqual(r['coverage']['observed'],241)
        self.assertEqual(r['coverage']['states']['missed'],241)
        self.assertEqual(r['coverage']['reasons'],{'history_unavailable':241})
        self.assertEqual(r['calendars']['PL/2026']['state'],'needs_review')
        self.assertFalse(r['gates']['allCalendarsConsistent'])

    def test_module_entrypoint_rejects_injected_clock_and_stays_local(self):
        root = self.root/'subprocess-store'
        cmd = [sys.executable,'-m','research.forward_2027']
        result = subprocess.run(cmd+['init','--store',str(root)],cwd=ROOT,capture_output=True,check=True)
        init = json.loads(result.stdout)
        self.assertEqual(init['observations'],0)
        result = subprocess.run(cmd+['report','--store',str(root),'--expect-head',init['head']],
                                cwd=ROOT,capture_output=True,check=True)
        data = json.loads(result.stdout)
        self.assertEqual(data['coverage']['observed'],0)
        self.assertEqual(data['paired']['total']['broad']['models'],{})
        self.assertIsNone(data['coverage']['registeredFraction'])
        self.assertEqual(len(data['coverageByLeague']),13)
        self.assertEqual(len(data['calendars']),25)
        self.assertEqual(data['consistentSeasonCalendars'],0)
        self.assertFalse(data['confirmed'])
        result = subprocess.run(cmd+['verify','--store',str(root),'--now',utc(AT)],cwd=ROOT,capture_output=True)
        self.assertNotEqual(result.returncode,0)

    def test_cli_server_chain_from_initial_inspection_to_original_replay(self):
        store = ['--store',str(self.store)]
        source = ['--league','PL','--season','2026']
        p = self.save(history()[0])
        initial = [*source,'--calendar',self.save(season(inputs()+[fd()])),
                   '--observed-at',utc(AT),'--history',p]
        checked = self.cli('inspect',*initial)
        self.assertEqual(checked['historyByRecord'],{'schema_and_replay_ok':1})
        self.assertEqual(checked['registrations'],0)
        self.assertEqual(self.cli('verify',*store)['head'],self.genesis)
        forecast = self.cli('ingest',*store,*initial,'--expect-head',self.genesis)
        self.clock.return_value = KICK+5*HOUR
        final = self.cli('ingest',*store,*source,'--observed-at',utc(KICK+5*HOUR),
                         '--calendar',self.save(season(inputs()+[fd(score=(1,1))])),
                         '--expect-head',forecast['head'])
        audit = [*store,'--expect-head',final['head']]
        for raw in self.originals.values():
            audit.extend(['--original',str(raw)])
        self.assertTrue(self.cli('verify',*audit)['originalsReplayed'])
        r = self.cli('report',*audit)
        self.assertEqual(r['coverage']['states']['scored'],1)
        self.assertEqual(r['coverageByLeague']['PL']['registered'],1)
        self.assertEqual(r['byProvider'][OL]['total']['broad']['n'],0)
        self.assertEqual(r['byProvider'][FD]['total']['broad']['n'],1)
        total = r['paired']['total']
        self.assertEqual(total['broad']['fixtureSha256'],total['matched']['fixtureSha256'])
        self.assertEqual(total['broad']['evidenceSha256'],total['matched']['evidenceSha256'])
        self.assertEqual(total['broad']['draws'],1)
        before = self.read().get('PL',500).prediction
        for model,metrics in total['matched']['models'].items():
            h,d,a = before['models'][model]
            self.assertAlmostEqual(metrics['brier'],h*h+(d-1)**2+a*a)
            self.assertAlmostEqual(metrics['drawBrier'],2*(1-d)**2)
            self.assertAlmostEqual(metrics['logLoss'],-math.log(d))
            self.assertAlmostEqual(metrics['drawLogLoss'],-math.log(d))
            self.assertAlmostEqual(metrics['drawBias'],d-1)
            self.assertAlmostEqual(metrics['drawECE'],1-d)
            self.assertAlmostEqual(metrics['ece'],(h+1-d+a)/3)
            self.assertEqual(sum(b['n'] for b in metrics['calibration']['draw']['bins']),1)
            self.assertIsNone(metrics['drawBiasInterval95'])
        self.assertFalse(r['gates']['sampleSufficient'])
        self.assertFalse(r['confirmed'])
        self.assertFalse(r['automaticPromotion'])

    def test_local_worker_uses_same_id_namespace_only_within_source(self):
        self.add()
        prior = [opened(g,i+1) for i,g in enumerate(inputs())]
        def read_local(at,row):
            self.clock.return_value = at
            return self.cli('ingest','--store',str(self.store),'--league','bl2','--season','2026',
                            '--observed-at',utc(at),'--calendar',self.save(encode(prior+[row])))
        read_local(AT,opened(fd()))
        self.assertEqual(self.read().get('bl2',500).prediction['origin'],'local-worker')
        partial = opened(fd())
        partial.update(matchResults=[dict(resultTypeID=1)],lastUpdateDateTime=utc(KICK+HOUR))
        read_local(KICK+HOUR,partial)
        self.assertFalse(self.read().get('bl2',500).review)
        self.assertIsNone(self.read().get('bl2',500).result)
        read_local(KICK+5*HOUR,opened(fd(score=(0,1))))
        self.add(KICK+5*HOUR,[fd(score=(2,0))])
        r = report(self.read())
        self.assertEqual(r['coverage']['observed'],2)
        self.assertEqual(r['coverage']['registered'],2)
        self.assertEqual(r['paired']['total']['broad']['n'],2)
        for key in (FD,OL):
            self.assertEqual(r['byProvider'][key]['total']['broad']['n'],1)
            self.assertEqual(r['byProvider'][key]['total']['broad']['draws'],0)

    def test_missing_and_unusable_sources_are_distinct(self):
        source = ['--store',str(self.store),'--league','bl2','--season','2026']
        bad = self.cli('ingest',*source,'--observed-at','bad','--calendar',self.save(b'[]'),ok=False)
        self.assertEqual(bad['error'],'invalid_utc_time')
        self.assertEqual(self.read().seq,0)
        self.cli('unavailable',*source,'--reason','invalid_time')
        empty = self.cli('report','--store',str(self.store))
        self.assertEqual(empty['calendars']['bl2/2026']['technicalErrors'],{'invalid_time':1})
        self.assertEqual(empty['calendars']['bl2/2026']['state'],'no_calendar')
        self.cli('ingest',*source,'--observed-at',utc(AT),'--calendar',self.save(encode([opened(fd())])))
        r = report(self.read())
        self.assertEqual(r['coverage']['reasons'],{'insufficient_history':1})
        self.assertEqual(r['calendars']['bl2/2026']['technicalErrors'],{'invalid_time':1})
        self.assertEqual(r['paired']['total']['broad']['n'],0)

    def test_fallback_is_counted_and_never_imputes_a_specialist(self):
        p = history(packet(code='PPL'))
        self.add(code='PPL',pages=p)
        self.add(KICK+4*HOUR,[fd(score=(0,1))],code='PPL',pages=p)
        total = report(self.read())['paired']['total']
        self.assertEqual(total['broad']['n'],1)
        self.assertEqual(total['broad']['fallback'],1)
        self.assertEqual(total['broad']['models']['partial'],total['broad']['models']['common'])
        self.assertEqual(total['matched']['n'],0)
        self.assertEqual(total['noSpecialist'],1)


class MetricTests(unittest.TestCase):
    def rows(self,code,n,weeks):
        values = vectors(code,[.4,.4,.2])
        output = []
        for i in range(n):
            day = (AT+timedelta(weeks=i%weeks)).date().isoformat()
            output.append(dict(id=i+1,league=DIVISIONS[code],date=day,kickoff=day+'T15:00:00Z',
                               actual=1 if i%5==0 else 0 if i%2 else 2,
                               v1=values['v1'],stored=values,receipt='test-only'))
        return output

    def test_weekly_pair_intervals_and_scores_include_tied_maxima(self):
        for weeks in (7,8):
            groups = dict(premier=self.rows('PL',40,weeks))
            total = scores(groups)['total']
            for name in ('broad','matched'):
                cohort = total[name]
                self.assertEqual(cohort['n'],40)
                self.assertEqual(cohort['draws'],8)
                self.assertAlmostEqual(cohort['models']['v1']['drawBias'],.2)
                for delta in cohort['paired']['partial'].values():
                    self.assertEqual(delta['interval95'] is None,weeks<8)
        wrong = self.rows('PL',10,8)
        wrong[0]['stored'] = {**wrong[0]['stored'],'partial':[.1,.8,.1]}
        with self.assertRaisesRegex(ValueError,'stored_vector_score_mismatch'):
            scores(dict(premier=wrong))

    def test_numeric_threshold_never_enables_independence_or_promotion(self):
        groups = {DIVISIONS[c]:self.rows(c,200,20) for c in list(DIVISIONS)[:10]}
        result = scores(groups)
        broad = result['total']['broad']
        self.assertEqual((broad['n'],broad['draws'],broad['weeks']),(2000,400,20))
        self.assertEqual(broad['macro']['supportedLeagues'],10)
        self.assertTrue(result['screen']['checks']['sample'])
        self.assertFalse(result['screen']['checks']['independent'])
        self.assertFalse(result['screen']['passed'])
        self.assertFalse(result['screen']['automaticPromotion'])
        groups['premier'].pop()
        self.assertFalse(scores(groups)['screen']['checks']['sample'])
