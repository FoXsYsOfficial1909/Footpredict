"""Local prospective evaluation of the draw shifts frozen in PR #6. No network."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from math import isfinite
import re

from research.draw_calibration import PLAN as DESIGN, PLAN_SHA, ROOT, digest, verified
from research.draw_calibration.historical import frozen, FROZEN
from research.draw_calibration.models import adjust, shifts
from research.league_audit import PLAN as SCORER
from research.league_audit.sources import CHARTS, LIVE
from research.prospective import primary_window

HERE = ROOT/'docs/research/forward-2027'
PLAN_HASH = '693c1f7709fe3c60495338da6ebe6e22df6cb9179fb0e3d87c496391f5b08061'
PLAN = json.loads(verified(HERE/'plan.json',PLAN_HASH))
MODEL = frozen('charts')
SERVER = PLAN['serverLeagues']
OPEN = PLAN['openLeagues']
DIVISIONS = {**SERVER,**OPEN}
FD = 'football-data.org'
OL = 'openligadb.de'
PARAMS = dict(priorSeasonWeight=.35, halfLifeDays=120, regularizationGames=5, minLeagueGames=15,
              minTeamSideGames=2, finishSafetyHours=4, goalCap=5, poissonMax=20)
MIN_LEAD = timedelta(hours=PLAN['minLeadHours'])
MAX_LEAD = timedelta(hours=PLAN['maxLeadHours'])
DAY = timedelta(hours=PLAN['maxCalendarAgeHours'])
FINISH = timedelta(hours=PLAN['minResultHours'])


def check(condition,reason):
    if not condition:
        raise ValueError(reason)


def bindings():
    """Refuse silent model, calendar mapping or decision-rule drift."""
    check(PLAN_SHA==PLAN['drawPlanSha256'] and FROZEN['charts']==PLAN['chartsModelSha256']
          and PLAN['window']==DESIGN['prospective'] and PLAN['model']==DESIGN['modelVersion']
          and all(PLAN[k]==DESIGN[k] for k in ('control','primary','descriptive'))
          and PLAN['minPerLeague']==DESIGN['minimum']['league']
          and PLAN['minConfirmation']==DESIGN['minimum']['confirmation']
          and PLAN['agreementShare']==DESIGN['minimum']['agreementShare']
          and not PLAN['automaticPromotion'] and PLAN['minLeadHours']==24
          and PLAN['independentAuditRequired'],'wrong_frozen_design')
    check(SERVER=={k:CHARTS[v] for k,v in LIVE.items() if v} and
          len(set(DIVISIONS.values()))==len(DIVISIONS) and
          sum(len(seasons(c)) for c in DIVISIONS)==PLAN['minimumCompleteSeasonCalendars'],
          'wrong_league_map')
    check(DESIGN['bins']==SCORER['bins'] and DESIGN['probabilityFloor']==SCORER['probabilityFloor']
          and DESIGN['bootstrap']==dict(SCORER['bootstrap'],minWeeks=SCORER['minWeeksForInterval']),
          'wrong_score_or_bootstrap_settings')
    for name,field in [('worker/index.mjs','workerSha256'),('research/draw_calibration/models.py','adjustmentSha256'),
                       ('research/draw_calibration/metrics.py','scoringSha256')]:
        verified(ROOT/name,PLAN[field])


def seasons(code):
    check(code in DIVISIONS,'unknown_league')
    return [2027] if code in PLAN['calendarYearLeagues'] else PLAN['seasonStarts']


def provider(code):
    return FD if code in SERVER else OL


def timestamp(value):
    # Strict format prevents local-time defaults, truncated submicroseconds and invalid dates.
    check(isinstance(value,str) and re.fullmatch(
        r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)',value),'invalid_utc_time')
    try:
        return datetime.fromisoformat(value)
    except ValueError as error:
        raise ValueError('invalid_utc_time') from error


def utc(value):
    return value.astimezone(timezone.utc).isoformat().replace('+00:00','Z')


def in_window(kickoff,at):
    return primary_window(kickoff,at,maximum=MAX_LEAD)


def target(day):
    return PLAN['window'][0]<=day<PLAN['window'][1]


def identifier(v):
    return type(v) is int and 0<v<=9007199254740991


def score_pair(home,away):
    check(all(type(v) is int and 0<=v<=30 for v in (home,away)),'invalid_regulation_score')
    return [home,away]


def reject_constant(value):
    raise ValueError('nonfinite_json_number')


def unique_fields(pairs):
    obj = dict(pairs)
    check(len(obj)==len(pairs),'duplicate_json_field')
    return obj


def strict_load(body):
    return json.loads(body,object_pairs_hook=unique_fields,parse_constant=reject_constant,
                      parse_float=lambda s: float(s) if isfinite(float(s)) else reject_constant(s))


def checksum(raw):
    return sha256(raw).hexdigest()


def probabilities(values):
    check(type(values) is list and len(values)==3 and
          all(type(x) in (int,float) and 0<=x<=1 for x in values)
          and abs(sum(values)-1.)<1e-10,'invalid_probabilities')
    return values


def vectors(code,control):
    local = shifts(MODEL,DIVISIONS[code])
    result = {'v1':probabilities(control)}
    for method in ('common','partial','league'):
        if local[method] is not None:
            result[method] = probabilities(adjust([control],local[method])[0].tolist())
    return result


bindings()
