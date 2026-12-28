"""Reduce source observations in receipt order. Never select a replacement forecast."""
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from . import (DAY, DIVISIONS, FINISH, MIN_LEAD, PLAN, PLAN_HASH, SERVER, check, checksum, digest,
               in_window, provider, seasons, target, timestamp, utc, vectors)
from .forecasts import history_check, history_pages, open_records, server_record
from .sources import UPCOMING, calendar, source_time, verification

ERRORS = ('no_calendar','source_unavailable','invalid_file','invalid_time','incomplete_export',
          'no_authorized_access','history_unavailable','local_error')


def in_scope(g):
    return bool(g['kickoff'] and target(g['kickoff'][:10]))


def slots(code,year,game):
    if game['homeId'] is None or game['kickoff'] is None:
        return
    yield ('repeated_leg',code,year,game['homeId'],game['awayId'])
    for team in (game['homeId'],game['awayId']):
        yield ('duplicate_team_day',provider(code),team,game['kickoff'][:10])
        if 'round' in game:
            yield ('duplicate_round',code,year,team,game['round'])


def unique_games(games,observed):
    """Count each provider ID once, retaining conflicts even across a year boundary."""
    grouped = defaultdict(list)
    for game in games:
        grouped[game['id']].append(game)
    for identity,group in sorted(grouped.items()):
        first = next((g for g in group if in_scope(g)),group[0])
        row = dict(first,issues=sorted({i for g in group for i in g['issues']}))
        yield identity,dict(row,resultCheck=verification(row,observed))


@dataclass
class Season:
    rows: dict = field(default_factory=dict)
    ever: set = field(default_factory=set)
    unmatched: set = field(default_factory=set)
    errors: Counter = field(default_factory=Counter)
    with_metadata: int = 0
    competition: str|int|None = None
    observed: datetime|None = None
    last_fresh: datetime|None = None
    imports: int = 0
    fresh: int = 0
    stale: int = 0
    peak: int = 0
    dropped: int = 0
    reconfirm: bool = False


@dataclass
class Match:
    code: str
    year: int
    game: dict
    first_seen: datetime
    review: set = field(default_factory=set)
    scoped: bool = False
    undated: bool = False
    observed_in_window: bool = False
    missing: bool = False
    seen_score: list|None = None
    result: list|None = None
    pending: str = 'no_finished_result'
    server_hash: str|None = None
    prediction: dict|None = None
    reason: str|None = None

    def compare(self,code,year,game):
        issues = set(game['issues'])
        if (self.code,self.year,self.game['homeId'],self.game['awayId'])!=(
                code,year,game['homeId'],game['awayId']):
            issues.add('changed_identity')
        if self.game['kickoff']!=game['kickoff']:
            issues.add('changed_kickoff')
        if self.seen_score is not None and game['score'] is not None and self.seen_score!=game['score']:
            issues.add('conflicting_result')
        if self.result is not None and (game['status']!='FINISHED' or game['score'] is None):
            issues.add('withdrawn_result')
        return issues

    def corroborate(self,score):
        if self.seen_score is not None and self.seen_score!=score:
            self.review.add('conflicting_result')
        else:
            self.seen_score = score

    def observe(self,code,year,game,fresh,at):
        self.scoped |= in_scope(game)
        self.undated |= game['kickoff'] is None
        self.review.update(self.compare(code,year,game))
        if game['score'] is not None:
            self.corroborate(game['score'])
        if not fresh:
            if self.result is None:
                self.pending = 'stale_calendar'
            if not self.prediction and not self.reason:
                self.reason = 'stale_calendar'
            return
        self.missing = False
        self.pending = game['resultCheck']
        if self.pending is None and not self.review and self.result is None:
            self.result = game['score']
        if game['kickoff'] and timestamp(game['kickoff'])-at<MIN_LEAD and not self.reason and not self.prediction:
            self.reason = 'missed_registration_window'


def failure(code,year,reason,at):
    check(type(year) is int and year in seasons(code) and reason in ERRORS,'invalid_failure')
    return dict(kind='unavailable',league=code,season=year,provider=provider(code),
                preparedAt=utc(at),reason=reason)


class Study:
    def __init__(self):
        self.seq,self.head,self.at = -1,None,None
        self.orphan_count,self.replayed = 0,False
        self.matches = {}
        self.index = {}
        self.catalog = {(code,y):Season() for code in DIVISIONS for y in seasons(code)}

    def get(self,code,identity):
        return self.matches.get((provider(code),identity))

    def blocked(self,code,year,game):
        m = self.get(code,game['id'])
        if game['issues'] or (m and (m.review or m.compare(code,year,game))):
            return True
        return any(self.index.get(s,game['id'])!=game['id'] for s in slots(code,year,game))

    def crosscheck(self,p,code,year,rows):
        """Historical server inputs must agree with any known independent calendar."""
        for g in p['inputs']:
            season = g['__year']
            source = self.catalog.get((code,season))
            known = rows if season==year else source.rows if source and source.fresh else None
            if known is None:
                continue
            row = known.get(g['id'])
            check(row is not None and not self.blocked(code,season,row) and row['resultCheck'] is None,
                  'unconfirmed_server_input')
            score = g['score']['fullTime']
            check((row['homeId'],row['awayId'],row['kickoff'],row['score'])==(
                  g['homeTeam']['id'],g['awayTeam']['id'],utc(timestamp(g['utcDate'])),
                  [score['home'],score['away']]),'conflicting_server_input')

    def prepare(self,code,year,observed,raw,pages,at,meta=None):
        """Derive a deterministic change set, including negative evidence, without mutating state."""
        if meta is not None:
            check(source_time(code,year,raw,meta)==observed,'metadata_time_mismatch')
        check(observed<=at,'future_calendar')
        data = calendar(raw,code,year,observed)
        cal = self.catalog[code,year]
        check(not cal.observed or cal.observed<=observed,'calendar_time_reversed')
        check(not cal.competition or data['competition'] in (None,cal.competition),'changed_competition_id')
        check(not pages or code in SERVER,'history_for_local_league')
        records = history_pages(pages)
        rows = dict(unique_games(data['games'],observed))
        fresh = at-observed<=DAY
        blocked = {i for i,g in rows.items() if self.blocked(code,year,g)}
        evidence,local = {},[]
        for identity,g in rows.items():
            old = self.get(code,identity)
            if not in_scope(g) and not (old and old.scoped):
                continue
            items = records.get(identity,[])
            proof = history_check(items,g,at) if items else {}
            if proof:
                evidence[identity] = proof
            if (not fresh or identity in blocked or (old and old.prediction) or
                    g['status'] not in UPCOMING or not in_scope(g) or
                    not in_window(timestamp(g['kickoff']),at)):
                continue
            proof = evidence.setdefault(identity,proof)
            proof['opportunity'] = True
            if 'review' in proof or 'reason' in proof:
                continue
            if g['updated'] and timestamp(g['updated'])>observed:
                proof['reason'] = 'update_not_yet_confirmed'
            elif code not in SERVER:
                local.append(g)
            elif not items:
                proof['reason'] = 'missing_server_prediction' if pages else 'history_unavailable'
            else:
                p = next(i['prediction'] for i in items if i['prediction'].get('modelVersion')==PLAN['model'])
                try:
                    forecast = server_record(p,g,code,year,at)
                    self.crosscheck(p,code,year,rows)
                    proof['prediction'] = forecast
                except (ValueError,KeyError,TypeError,ArithmeticError,AttributeError,IndexError) as exc:
                    reason = str(exc) if type(exc) is ValueError else ''
                    proof['reason'] = reason if reason.isidentifier() else 'invalid_server_record'
        for identity,item in open_records(local,list(rows.values()),code,year,observed,at,blocked).items():
            if 'reason' in item:
                evidence[identity].update(item)
            else:
                evidence[identity]['prediction'] = item
        # The union of calendar IDs is independent of the server forecast list.
        # Flag omitted server IDs as a separate completeness diagnostic.
        unmatched = []
        for identity,items in records.items():
            if identity in rows:
                continue
            old = self.get(code,identity)
            if old and old.scoped and (old.code,old.year)==(code,year):
                evidence[identity] = history_check(items,old.game,at)
            if any(p.get('league')==code and p.get('year')==year and
                   str(p.get('kickoffAt',''))[:4]=='2027' and p.get('modelVersion')==PLAN['model']
                   for p in (i['prediction'] for i in items)):
                unmatched.append(identity)
        # Store only changed projections. Repeated calendars still have a receipt
        # and can mature a too-early result without changing the score itself.
        changed = [g for i,g in rows.items() if cal.reconfirm or g!=cal.rows.get(i)]
        return dict(kind='calendar',league=code,season=year,provider=provider(code),preparedAt=utc(at),
                    observedAt=utc(observed),calendarSha256=data['calendarSha256'],
                    metadataSha256=checksum(meta) if meta is not None else None,
                    historySha256s=[checksum(raw_page) for raw_page in pages],competition=data['competition'],
                    rowsRead=len(data['games']),unique=len(rows),changes=changed,
                    removed=sorted(set(cal.rows)-set(rows)),unmatched=sorted(unmatched),
                    evidence=[dict(id=i,**p) for i,p in sorted(evidence.items())])

    def register(self,m,proof,row,event,fresh,at,head):
        if 'review' in proof:
            m.review.add(proof['review'])
        if 'serverSha256' in proof:
            if m.server_hash is not None and m.server_hash!=proof['serverSha256']:
                m.review.add('conflicting_snapshot')
            else:
                m.server_hash = proof['serverSha256']
        if 'observedScore' in proof:
            m.corroborate(proof['observedScore'])
        if 'opportunity' in proof and fresh:
            m.observed_in_window |= in_window(timestamp(m.game['kickoff']),at)
        if proof.get('reason') and not m.prediction:
            m.reason = proof['reason']
        if 'prediction' not in proof:
            return
        check(m.prediction is None,'forecast_replacement')
        p = proof['prediction']
        prepared = timestamp(event['preparedAt'])
        kickoff = timestamp(m.game['kickoff'])
        check(row and in_scope(row) and row['status'] in UPCOMING and row['score'] is None and
              proof.get('opportunity') and not proof.get('reason') and in_window(kickoff,prepared),
              'invalid_registration')
        check(timestamp(p['createdAt'])<=prepared and in_window(kickoff,timestamp(p['createdAt'])) and
              timestamp(p['latestInputAt'])+FINISH<=timestamp(p['createdAt']),
              'invalid_snapshot_time')
        if m.code in SERVER:
            check(p['origin']=='server-recorded' and p['serverSha256']==proof['serverSha256'] and
                  timestamp(p['createdAt'])<=timestamp(p['savedAt'])<=prepared and
                  event['historySha256s'],'invalid_server_provenance')
        else:
            check(p['origin']=='local-worker' and timestamp(p['createdAt'])==prepared and
                  not event['historySha256s'],'invalid_local_provenance')
        check(digest(vectors(m.code,p['models']['v1']))==digest(p['models']),'changed_adjustments')
        if not fresh or not in_window(kickoff,at):
            m.reason = 'stale_calendar' if not fresh else 'missed_commit_cutoff'
        elif not m.review:
            m.prediction = dict(**p,registeredAt=utc(at),receipt=head,modelVersion=PLAN['model'],
                                league=m.code,season=m.year,fixtureId=m.game['id'],kickoff=m.game['kickoff'],
                                homeId=m.game['homeId'],awayId=m.game['awayId'],
                                provider=event['provider'],observedAt=event['observedAt'],
                                calendarSha256=event['calendarSha256'],planSha256=PLAN_HASH)
            m.reason = None

    def calendar_event(self,event,at,head):
        code,year = event['league'],event['season']
        cal = self.catalog[code,year]
        observed = timestamp(event['observedAt'])
        check((not cal.observed or cal.observed<=observed) and observed<=timestamp(event['preparedAt']),
              'invalid_calendar_time')
        check(not cal.competition or event['competition'] in (None,cal.competition),'changed_competition_id')
        cal.competition = cal.competition or event['competition']
        cal.observed = observed
        cal.imports += 1
        cal.with_metadata += int(event.get('metadataSha256') is not None)
        fresh = at-observed<=DAY
        cal.reconfirm = not fresh
        cal.unmatched.update(event['unmatched'])
        if fresh:
            cal.fresh += 1
            cal.last_fresh = observed
        else:
            cal.stale += 1
        for i in event['removed']:
            del cal.rows[i]
        if fresh:
            cal.dropped += len(event['removed'])
        for g in event['changes']:
            i = g['id']
            check(g['resultCheck']==verification(g,observed),'invalid_result_check')
            cal.ever.add(i)
            cal.rows[i] = g
            m = self.get(code,i)
            if not m:
                m = self.matches[provider(code),i] = Match(code,year,g,at)
            m.observe(code,year,g,fresh,at)
            for slot in slots(code,year,g):
                other = self.index.setdefault(slot,i)
                if other!=i:
                    m.review.add(slot[0])
                    self.get(code,other).review.add(slot[0])
        check(len(cal.rows)==event['unique']<=event['rowsRead'],'invalid_calendar_delta')
        if fresh:
            cal.peak = max(cal.peak,len(cal.rows))
            for i in cal.ever-cal.rows.keys():
                self.get(code,i).missing = True
        for proof in event['evidence']:
            self.register(self.get(code,proof['id']),proof,cal.rows.get(proof['id']),event,fresh,at,head)

    def apply(self,event,at,head):
        if self.seq==-1:
            check(event['kind']=='init','missing_genesis')
            self.created = at
        else:
            code,year = event['league'],event['season']
            check((code,year) in self.catalog and event['provider']==provider(code),'unknown_source')
            if event['kind']=='calendar':
                self.calendar_event(event,at,head)
            else:
                check(event['kind']=='unavailable' and event['reason'] in ERRORS,'invalid_event')
                self.catalog[code,year].errors[event['reason']] += 1
        self.seq += 1
        self.at,self.head,self.as_of = at,head,at
