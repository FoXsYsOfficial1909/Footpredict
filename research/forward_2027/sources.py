"""Project locally supplied season calendars, not the truncated quality endpoint."""
from collections import defaultdict
from email.utils import parsedate_to_datetime
import re

from research.draw_calibration.archive import SCHEDULES, end_score
from research.draw_calibration.linkage import upper_time
from . import FINISH, SERVER, check, checksum, identifier, score_pair, seasons, strict_load, timestamp, utc

UPCOMING = ('TIMED','SCHEDULED')
INCOMPLETE = ('IN_PLAY','PAUSED','EXTRA_TIME','PENALTY_SHOOTOUT')
EXCLUDED = ('CANCELLED','POSTPONED','SUSPENDED','AWARDED')


def source_time(code,year,raw,meta):
    """Use provider fetch time, never the later cache response or filesystem mtime."""
    data = strict_load(meta)
    check(isinstance(data,dict),'invalid_source_metadata')
    if 'sha256' in data:
        check(data['sha256']==checksum(raw),'calendar_digest_mismatch')
    if code in SERVER:
        return timestamp(data.get('X-FootPredict-Fetched-At'))
    check(data.get('url')==f'https://api.openligadb.de/getmatchdata/{code}/{year}' and
          'sha256' in data and isinstance(data.get('asof'),str) and data['asof'].endswith(' GMT'),
          'invalid_source_metadata')
    try:
        at = parsedate_to_datetime(data['asof'])
        check(at.utcoffset() is not None and at.utcoffset().total_seconds()==0,'invalid_source_metadata')
        return timestamp(utc(at))
    except (ValueError,TypeError,OverflowError) as exc:
        raise ValueError('invalid_source_metadata') from exc


def regulation(data):
    check(data.get('duration')=='REGULAR','unverified_regulation_score')
    score = data.get('fullTime') or {}
    h,a = score_pair(score.get('home'),score.get('away'))
    expected = 'HOME_TEAM' if h>a else 'AWAY_TEAM' if a>h else 'DRAW'
    check(data.get('winner') in (None,expected),'contradictory_winner')
    for key in ('halfTime','regularTime'):
        pair = data.get(key) or {}
        if any(pair.get(side) is not None for side in ('home','away')):
            left,right = score_pair(pair.get('home'),pair.get('away'))
            valid = (left<=h and right<=a) if key=='halfTime' else (left,right)==(h,a)
            check(valid,'contradictory_score')
    return [h,a]


def team(row,name):
    return (row.get(name) or {}).get('id')


def football_data(row, code, year, observed):
    check(row.get('competition',{}).get('code',code)==code,'wrong_competition')
    season = row.get('season') or {}
    if 'startDate' in season:
        check(str(season['startDate'])[:4]==str(year),'wrong_season')
    if row.get('stage','REGULAR_SEASON') not in ('REGULAR_SEASON','LEAGUE_STAGE'):
        raise ValueError('not_regular_season')
    status = row.get('status')
    data = row.get('score') or {}
    result = None
    if status=='FINISHED':
        # The final flag and the final score may arrive in separate updates.
        # A blank score makes no claim. A malformed or contradictory one does.
        full = data.get('fullTime') or {}
        if any(full.get(k) is not None for k in ('home','away')) or data.get('winner') is not None:
            result = regulation(data)
        else:
            check(data.get('duration') in (None,'REGULAR'),'unverified_regulation_score')
    elif status in UPCOMING:
        check(data.get('winner') is None and not row.get('goals') and
              all((data.get(field) or {}).get(k) is None for k in ('home','away')
                  for field in ('halfTime','fullTime','regularTime')),'upcoming_with_result')
    elif status not in (*INCOMPLETE,*EXCLUDED):
        raise ValueError('unverified_status')
    if row.get('lastUpdated') is not None:
        updated = timestamp(row['lastUpdated'])
        check(updated<=observed,'future_source_update')
        if status=='FINISHED':
            check(updated>=timestamp(row['utcDate']),'result_updated_before_kickoff')
    return status,result,None


def open_league(row, code, year, observed):
    check(row.get('leagueShortcut')==code and type(row.get('leagueSeason')) is int and
          row['leagueSeason']==year,'wrong_competition')
    check(identifier(row.get('leagueId')) and (year!=2026 or row['leagueId']==SCHEDULES[code][0]),
          'wrong_competition')
    check(type(row.get('matchIsFinished')) is bool,'unverified_status')
    update = row.get('lastUpdateDateTime')
    check(isinstance(update,str) and re.fullmatch(
          r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-](?:(?:0\d|1[0-3]):[0-5]\d|14:00))?',update),
          'invalid_update')
    try:
        changed = upper_time(update)
    except ValueError as error:
        raise ValueError('invalid_update') from error
    if row['matchIsFinished']:
        check(changed>=timestamp(row['matchDateTimeUTC']),'invalid_update')
        if row.get('matchResults') in (None,[]):
            return 'FINISHED',None,utc(changed)
        result = end_score(row)
        check(result is not None,'unverified_regulation_score')
        return 'FINISHED',list(result),utc(changed)
    if row.get('matchResults') or row.get('goals'):
        # Partial scores after kickoff are ordinary pending observations. They
        # must never preferentially exclude games with goals from evaluation.
        check(observed>=timestamp(row['matchDateTimeUTC']),'unfinished_with_events')
        return 'IN_PLAY',None,utc(changed)
    return 'TIMED',None,utc(changed)


def project(row,code,year,observed):
    check(isinstance(row,dict),'invalid_calendar_row')
    server = code in SERVER
    identity = row.get('id' if server else 'matchID')
    check(identifier(identity),'missing_fixture_id')
    game = dict(id=identity,kickoff=None,homeId=None,awayId=None,status=None,score=None,updated=None,
                issues=[])
    try:
        start = timestamp(row.get('utcDate' if server else 'matchDateTimeUTC'))
        game['kickoff'] = utc(start)
        check(start.microsecond%1000==0,'unsupported_kickoff_precision')
        check(start.year in ([year] if code=='BSA' else [year,year+1]),'kickoff_outside_season')
        if server:
            h,a = team(row,'homeTeam'),team(row,'awayTeam')
        else:
            h,a = (row[k]['teamId'] for k in ('team1','team2'))
            game['round'] = row['group']['groupOrderID']
            check(identifier(game['round']),'invalid_round')
        check(identifier(h) and identifier(a) and a!=h,'invalid_teams')
        game.update(homeId=h,awayId=a)
        status,score,changed = (football_data if server else open_league)(row,code,year,observed)
        game.update(status=status,score=score,updated=changed)
        if status in EXCLUDED:
            game['issues'].append(status.lower())
        if status=='FINISHED' and observed<start:
            game['issues'].append('result_before_kickoff')
        if status in INCOMPLETE and observed<start:
            game['issues'].append('started_before_kickoff')
    except ValueError as error:
        game['issues'].append(str(error))
    except (AttributeError,KeyError,TypeError,OverflowError):
        game['issues'].append('invalid_calendar_row')
    return game


def calendar(raw,code,year,observed):
    check(type(year) is int and year in seasons(code),'season_not_registered')
    data = strict_load(raw)
    if code in SERVER:
        check(isinstance(data,dict) and isinstance(data.get('competition'),dict) and
              data['competition'].get('code')==code and isinstance(data.get('filters'),dict)
              and str(data['filters'].get('season'))==str(year),'wrong_calendar')
        rows = data.get('matches')
        check(isinstance(rows,list),'invalid_calendar')
        if 'resultSet' in data:
            check(isinstance(data['resultSet'],dict) and type(data['resultSet'].get('count')) is int
                  and data['resultSet']['count']==len(rows),'incomplete_calendar_page')
        filters = set(data.get('filters',{}))
        check(not (filters-{'season','permission'}),'filtered_calendar')
        competition = code
    else:
        check(isinstance(data,list),'invalid_calendar')
        rows = data
        codes = {r['leagueId'] for r in rows if isinstance(r,dict) and identifier(r.get('leagueId'))}
        check(len(codes)<=1,'mixed_competition_ids')
        competition = next(iter(codes),None)
    games = [project(row,code,year,observed) for row in rows]
    # Remove every copy of an ambiguous target or historical input from eligibility.
    seen = defaultdict(set)
    for i,g in enumerate(games):
        seen['duplicate_fixture',g['id']].add(i)
        if not g['homeId'] or not g['kickoff']:
            continue
        seen['repeated_leg',g['homeId'],g['awayId']].add(i)
        for t in (g['homeId'],g['awayId']):
            seen['duplicate_team_day',t,g['kickoff'][:10]].add(i)
            if 'round' in g:
                seen['duplicate_round',t,g['round']].add(i)
    for key,indexes in seen.items():
        if len(indexes)>1:
            for i in indexes:
                if key[0] not in games[i]['issues']:
                    games[i]['issues'].append(key[0])
    return dict(league=code,season=year,competition=competition,calendarSha256=checksum(raw),games=games)


def verification(game,observed):
    """Only accept a score known at the recorded source time, never from a later import clock."""
    if game['issues']:
        return game['issues'][0]
    start = timestamp(game['kickoff'])
    if game['updated'] and timestamp(game['updated'])>observed:
        return 'update_not_yet_confirmed'
    if game['status']!='FINISHED':
        return 'no_finished_result'
    if game['score'] is None:
        return 'missing_regulation_score'
    if observed<start+FINISH:
        return 'too_early_to_verify'
    return None
