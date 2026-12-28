"""Read server snapshots or run the frozen Worker on the four additional calendars."""
from base64 import b64decode
from collections import defaultdict
from datetime import timedelta
import json
from math import exp, fsum, log
import subprocess

from research.hundred import reproduce
from . import (FD, FINISH, PARAMS, PLAN, ROOT, check, digest, identifier, in_window,
               probabilities, score_pair, strict_load, timestamp, utc, vectors)
from .sources import UPCOMING, verification


def history_pages(pages):
    """Check the cursor chain of v1/history pages. v1/quality is never an input."""
    index = defaultdict(list)
    cursor = None
    for i,body in enumerate(pages):
        packet = strict_load(body)
        check(isinstance(packet,dict) and isinstance(packet.get('items'),list) and
              'nextCursor' in packet and len(packet['items'])<=20,'invalid_history_page')
        check(i==0 or (cursor is not None and packet['items']),'unexpected_history_page')
        last = cursor
        for item in packet['items']:
            check(isinstance(item,dict) and isinstance(item.get('prediction'),dict)
                  and isinstance(item.get('latest',{}),dict),'invalid_history_row')
            prediction = item['prediction']
            identity = prediction.get('fixtureId')
            check(identifier(identity),'invalid_history_identity')
            order = [prediction.get('savedAt'),prediction.get('predictionId')]
            if last is not None and all(isinstance(k,str) for k in last+order):
                check(order<=last,'history_page_order')
            last = order
            index[identity].append(item)
        cursor = packet['nextCursor']
        if cursor is not None:
            check(isinstance(cursor,str) and len(packet['items'])==20 and
                  all(isinstance(k,str) for k in last) and
                  strict_load(b64decode(cursor,validate=True))==last,'wrong_history_cursor')
            cursor = last
    check(cursor is None,'incomplete_history_pages')
    return index


def reference(game, year, inputs, calculated, p):
    """Independently reconstruct v1 from its exact permitted input list."""
    check(p['modelVersion']==PLAN['model'] and digest(p['parameters'])==digest(PARAMS),'wrong_v1_settings')
    control = probabilities(p['probabilities'])
    check(len(inputs)>=PARAMS['minLeagueGames'],'insufficient_history')
    fixture = dict(fixtureId=game['id'],kickoff=game['kickoff'],season=year,
                   homeId=game['homeId'],awayId=game['awayId'])
    # hundred.reproduce assumes Worker admission. Enforce its mass and goal guards too.
    weights = [exp(-log(2)*(timestamp(game['kickoff'])-timestamp(g['utcDate'])).total_seconds()/
                   86400/PARAMS['halfLifeDays'])*(1 if g['__year']==year else PARAMS['priorSeasonWeight'])
               for g in inputs]
    mass = fsum(weights)
    check(mass>=.01,'insufficient_weight')
    check(all(fsum(w*g['score']['fullTime'][side] for w,g in zip(weights,inputs))/mass>=.25
              for side in ('home','away')),'low_goal_mean')
    expected,_,goals = reproduce(fixture,inputs,dict(parameters=PARAMS,frozenAt=utc(calculated)))
    check(max(abs(a-b) for a,b in zip(control,expected,strict=True))<1e-11 and
          len(p['expectedGoals'])==2 and all(type(x) in (int,float) and abs(x-y)<1e-11
          for x,y in zip(p['expectedGoals'],goals,strict=True)),'v1_replay_mismatch')
    return dict(inputSha256=digest(inputs),inputCount=len(inputs),
                latestInputAt=utc(max(timestamp(g['utcDate']) for g in inputs)))


def server_record(p, game, code, year, now):
    check(p['modelVersion']==PLAN['model'],'wrong_model')
    check(type(p['schemaVersion']) is int and p['schemaVersion']==1 and
          p['provider']==FD and p['trust']=='server-recorded'
          and p['market']==PLAN['market'] and p['predictionId']==f"fd:{game['id']}:{PLAN['model']}",
          'unverified_prediction')
    check((p['fixtureId'],p['homeId'],p['awayId'],p['league'],p['year'])==
          (game['id'],game['homeId'],game['awayId'],code,year) and
          all(identifier(p[k]) for k in ('homeId','awayId','fixtureId','year')),'changed_identity')
    start = timestamp(p['kickoffAt'])
    check(start==timestamp(game['kickoff']),'changed_kickoff')
    saved,created = timestamp(p['savedAt']),timestamp(p['createdAt'])
    check(created<=saved<=now,'invalid_prediction_time')
    check(in_window(start,saved) and in_window(start,created),'outside_server_window')
    checks = p['fixtureChecks']
    age = timedelta(hours=PLAN['maxInputAgeHours'])
    check(len(checks)==2 and all(c['status'] in UPCOMING for c in checks) and
          created-age<=timestamp(checks[0]['fetchedAt'])<=timestamp(checks[1]['fetchedAt'])<=created,
          'unverified_fixture_checks')
    paths = {f'/competitions/{code}/matches?season={y}':y for y in (year,year-1)}
    dates = {}
    for source in p['sources']:
        path = source.get('path')
        check(source.get('provider')==FD and path in paths and paths[path] not in dates,'wrong_input_source')
        at = timestamp(source['fetchedAt'])
        check(at<=created,'future_input_source')
        check(created-at<=age,'stale_input_source')
        dates[paths[path]] = at
    check(year in dates,'missing_current_source')
    seen,teams,legs = set(),set(),set()
    for event in p['inputs']:
        identity,season = event['id'],event['__year']
        h,a = event['homeTeam']['id'],event['awayTeam']['id']
        check(all(identifier(k) for k in (identity,h,a)) and h!=a and
              identity!=game['id'] and identity not in seen,'duplicate_or_target_input')
        seen.add(identity)
        when = timestamp(event['utcDate'])
        check(type(season) is int and season in dates and when+FINISH<=dates[season],'future_input')
        check(when.year in ([season] if code=='BSA' else [season,season+1]) and
              not when.microsecond%1000 and (season,h,a) not in legs,'ambiguous_input')
        legs.add((season,h,a))
        score_pair(event['score']['fullTime']['home'],event['score']['fullTime']['away'])
        check(all((t,when.date()) not in teams for t in (h,a)),'ambiguous_input')
        teams.update((t,when.date()) for t in (h,a))
    info = reference(game,year,p['inputs'],created,p)
    return dict(**info,origin='server-recorded',predictionId=p['predictionId'],createdAt=utc(created),
                savedAt=utc(saved),serverSha256=digest(p),
                sources=[{k:s[k] for k in ('provider','path','fetchedAt')} for s in p['sources']],
                fixtureChecks=[{k:c[k] for k in ('status','fetchedAt')} for c in checks],
                models=vectors(code,p['probabilities']))


def history_check(items,game,now):
    """The latest observation is a veto only. The calendar independently settles every target."""
    if not items:
        return {}
    v1 = [item for item in items if item['prediction'].get('modelVersion')==PLAN['model']]
    if not v1:
        return dict(reason='wrong_model')
    if len(v1)!=1:
        return dict(review='duplicate_server_prediction')
    p = v1[0]['prediction']
    evidence = dict(serverSha256=digest(p))
    observation = v1[0].get('latest') or {}
    state = observation.get('status','pending')
    if state in ('review_required','postponed','cancelled'):
        return dict(**evidence,review='server_'+state)
    try:
        start = timestamp(game['kickoff'])
        if 'kickoffAt' in observation:
            check(timestamp(observation['kickoffAt'])==start,'changed_kickoff')
        if 'checkedAt' in observation:
            check(timestamp(observation['checkedAt'])<=now,'future_result')
        if state=='pending' and observation.get('result') is None and (
                'providerStatus' not in observation or observation['providerStatus'] in UPCOMING):
            return evidence
        if state=='live' and start<=timestamp(observation['checkedAt'])<=now and observation.get('result') is None:
            return evidence
        check(state=='settled' and observation['providerStatus']=='FINISHED' and
              timestamp(observation['kickoffAt'])==start and
              start+FINISH<=timestamp(observation['checkedAt'])<=now,'invalid_server_result')
        h,a = (observation['result'][k] for k in ('home','away'))
        return dict(**evidence,observedScore=score_pair(h,a))
    except (KeyError,TypeError,ValueError,OverflowError):
        return dict(**evidence,review='invalid_server_result')


def open_inputs(games, year, observed, blocked):
    return [dict(id=g['id'],__year=year,status='FINISHED',utcDate=g['kickoff'],
                 homeTeam=dict(id=g['homeId']),awayTeam=dict(id=g['awayId']),
                 score=dict(duration='REGULAR',fullTime=dict(home=g['score'][0],away=g['score'][1])))
            for g in sorted(games,key=lambda x:(x['kickoff'] or '',x['id']))
            if g['id'] not in blocked and verification(g,observed) is None]


def open_records(targets,games,code,year,observed,now,blocked):
    if not targets:
        return {}
    inputs = open_inputs(games,year,observed,blocked)
    payload = dict(inputs=inputs,targets=targets,season=year,calculatedAt=utc(now))
    response = subprocess.run(['node','scripts/forward_v1.mjs'],check=True,cwd=ROOT,
                              input=json.dumps(payload).encode(),stdout=subprocess.PIPE)
    output = {}
    for game,p in zip(targets,strict_load(response.stdout),strict=True):
        check(game['id']==p['id'],'worker_output_mismatch')
        if 'reason' in p:
            output[p['id']] = dict(reason=p['reason'])
            continue
        info = reference(game,year,inputs,now,p)
        output[p['id']] = dict(**info,origin='local-worker',createdAt=utc(now),
                               models=vectors(code,p['probabilities']))
    return output
