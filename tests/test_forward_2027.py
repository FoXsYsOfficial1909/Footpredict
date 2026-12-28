"""Fictional fixtures, temporary stores and a test-only clock. No HTTP or D1."""
from base64 import b64encode
from copy import deepcopy
from datetime import timedelta
import json
import unittest

from research.hundred import reproduce
from research.forward_2027 import (DIVISIONS, FD, PARAMS, PLAN, check, digest, in_window, seasons,
                                   strict_load, target, timestamp, utc, vectors)
from research.forward_2027.forecasts import history_check, history_pages, open_records, server_record
from research.forward_2027.sources import calendar, verification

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
