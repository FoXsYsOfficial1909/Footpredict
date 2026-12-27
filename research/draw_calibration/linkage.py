"""Link the two past-season histories and the late calendar without score-based choices."""
from collections import Counter, defaultdict
import csv
from datetime import datetime, timedelta, timezone
import json

from research.league_audit.agreement import NAMES_FILE, NAMES_SHA
from . import PLAN, REPORT, digest, verified
from .archive import ACTIVE, COLUMNS, SCHEDULES
from .prepare import load_archives

CATALOG = {SCHEDULES[key][0]:SCHEDULES[key][1] for key in ACTIVE}
INPUTS_SHA = '791eb59946819435787162c41f25b630ce18ad0ef6f207a0c365bcfb2603c19d'
LINKS_SHA = '49b860bcc26a2a7eb834ce6b600d6e33cb41f36e0c595ed651d03374b76b0eef'


def upper_time(raw):
    """Keep even a pessimistic UTC interpretation on the safe side of the cutoff."""
    t = datetime.fromisoformat(raw)
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)+timedelta(hours=14)
    return t.astimezone(timezone.utc)


def projected():
    root = REPORT/'openligadb'
    info = json.loads(verified(root/'inputs.json',INPUTS_SHA))
    data = verified(root/'regulation.csv',info['csvSha256']).decode('utf-8').splitlines()
    reader = csv.DictReader(data)
    if tuple(reader.fieldnames)!=COLUMNS:
        raise ValueError('Wrong projection')
    rows = []
    for record in reader:
        code = CATALOG[int(record['leagueId'])]
        identity, matchday, home, away, h, a = (int(record[k]) for k in
            ('id','round','home','away','homeGoals','awayGoals'))
        start = datetime.fromisoformat(record['kickoff'])
        updated = upper_time(record['lastUpdate'])
        if (min(identity, matchday, home, away)<1 or home==away or min(h,a)<0 or max(h,a)>30 or
                start.utcoffset()!=timedelta(0) or start.date().isoformat()>=PLAN['laterSearch'][1]
                or updated<start or updated.date().isoformat()>=PLAN['laterSearch'][1]):
            raise ValueError('Ineligible archived game')
        rows.append(dict(league=code, id=identity, season=2026, round=matchday, date=record['kickoff'][:10],
                         kickoff=record['kickoff'], updated=updated.isoformat(),
                         home=home, away=away, result=[h,a]))
    actual = Counter(r['league'] for r in rows)
    if actual != {s['league']:s['recorded'] for s in info['schedules'].values() if s['recorded']}:
        raise ValueError('Wrong scheduled cohort')
    return rows


def duplicates(rows):
    """The six divisions have two legs. Remove all copies, never keep a preferred result."""
    seen = defaultdict(list)
    for i,r in enumerate(rows):
        seen['id',r['id']].append(i)
        seen['leg',r['league'],r['home'],r['away']].append(i)
        for t in (r['home'],r['away']):
            seen['day',t,r['date']].append(i)
            seen['round',r['league'],t,r['round']].append(i)
    return {i for group in seen.values() if len(group)>1 for i in group}


def disagreements(rows, reference):
    """One-to-one pairing by day and unordered participants, then venue and score check."""
    lookups = defaultdict(list)
    for i,r in enumerate(rows):
        d = datetime.fromisoformat(r['date'])
        for offset in (-1,0,1):
            lookups[d+timedelta(days=offset),frozenset((r['home'],r['away']))].append(i)
    candidates = [lookups[datetime.fromisoformat(o['date']),frozenset((o['home'],o['away']))]
                  for o in reference]
    counts = Counter(i for group in candidates for i in group)
    ambiguous = {i for group in candidates for i in group if len(group)>1 or counts[i]>1}
    different = set()
    pairs = []
    for other, group in zip(reference,candidates,strict=True):
        if len(group)==1 and group[0] not in ambiguous:
            i = group[0]
            pairs.append(rows[i]['id'])
            if any(rows[i][k]!=other[k] for k in ('home','away','result')):
                different.add(i)
    return ambiguous|different, dict(reference=len(reference), pairs=len(pairs),
                                    pairSha256=digest(sorted(pairs)), ambiguous=len(ambiguous),
                                    conflicts=len(different), unmatched=sum(not c for c in candidates))


def season_history(league, excluded, mapping):
    previous = [g for g in league.results if g.season==2025 and g.key not in excluded]
    roster = {team for g in previous for team in (g.home,g.away)}
    reverse = {name:int(key) for key,name in mapping.items() if name is not None}
    if len(reverse)!=sum(v is not None for v in mapping.values()) or set(reverse)-roster:
        raise ValueError('Unresolved link to prior season')
    # Clubs no longer in this division contribute to the league averages only.
    for i,name in enumerate(sorted(roster-set(reverse)),1):
        reverse[name] = -i
    return [dict(id=-i,season=2025,kickoff=g.kickoff,home=reverse[g.home],away=reverse[g.away],
                 result=[g.home_goals,g.away_goals]) for i,g in enumerate(previous,1)]


def references(links, data, removed):
    catalog = json.loads(verified(NAMES_FILE,NAMES_SHA))
    others = defaultdict(list)
    for key,info in links['otherArchive'].items():
        code = info['league']
        previous = links['previous'][code]
        by_name = {name:int(k) for k,name in previous.items() if name is not None}
        names = {n:by_name[v] for n,v in catalog[key]['teams'].items() if v in by_name}
        names.update(info['extra'])
        if len(set(names.values()))!=len(names) or set(names.values())!={int(k) for k in previous}:
            raise ValueError('Cross-source team identity missing')
        for game in data[key].results:
            if game.season==2026 and game.key not in removed.get(key,set()):
                if game.day.isoformat()>=PLAN['laterSearch'][0]:
                    raise ValueError('Overlap with previous evaluation')
                others[code].append(dict(date=game.day.isoformat(),home=names[game.home],
                    away=names[game.away],result=[game.home_goals,game.away_goals]))
    return others


def linked(charts, openfootball):
    original, removed = load_archives(charts,openfootball)
    links = json.loads(verified(REPORT/'links.json',LINKS_SHA))
    refs = references(links,original['openfootball'],removed['openfootball'])
    rows = projected()
    repeats = duplicates(rows)
    groups = {}
    for code in sorted(CATALOG.values()):
        mapping = links['previous'][code]
        local = [r for r in rows if r['league']==code]
        teams = {r[side] for r in local for side in ('home','away')}
        if teams!={int(k) for k in mapping}:
            raise ValueError('Unclassified club in '+code)
        prior = season_history(original['charts'][code],removed['charts'].get(code,set()),mapping)
        clean = [r for i,r in enumerate(rows) if r['league']==code and i not in repeats]
        discard, pairs = disagreements(clean,refs[code])
        history = sorted((r for i,r in enumerate(clean) if i not in discard),
                         key=lambda r:(r['kickoff'],r['id']))
        stats = dict(recorded=len(local),duplicates=len(local)-len(clean),sourceCheck=pairs,
                     disputed=len(discard),current=len(history),prior=len(prior),clubs=len(mapping),
                     newClubs=sum(v is None for v in mapping.values()),priorSha256=digest(prior),
                     currentSha256=digest(history))
        groups[code] = dict(prior=prior, current=history, coverage=stats)
    return groups
