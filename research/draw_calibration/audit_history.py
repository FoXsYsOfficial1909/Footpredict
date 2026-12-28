"""Optional overlap provenance check. Read only pinned local copies, never contact APIs."""
import argparse
from collections import defaultdict
import io
import json
from pathlib import Path
import subprocess
import tarfile

from research.league_audit import ROOT
from research.league_audit.crosscheck import require
from research.league_audit.replay import SOURCES
from . import PLAN, verified
from .linkage import projected
from .overlap import OBSERVED, REVIEW

SOURCES_USED = REVIEW['inputs']
SIDES = ('home','away')


def signatures(rows):
    by_team = defaultdict(set)
    for g in rows:
        for side in SIDES:
            item = g['date'],side
            require(item not in by_team[g[side]], 'Non-unique log entry')
            by_team[g[side]].add(item)
    return by_team


def align(observations, games, exact_kickoff):
    """Require unique team schedules before examining any scores."""
    a,b = signatures(observations),signatures(games)
    mapping = {}
    for club,dates in a.items():
        possible = [team for team,calendar in b.items() if dates.issubset(calendar)]
        require(len(possible)==1, 'Ambiguous team history')
        mapping[club] = possible[0]
    require(len(set(mapping.values()))==len(mapping) and set(mapping.values())==b.keys(),
            'Team rosters do not agree')
    index = {(g['date'],g['home'],g['away']):g for g in games}
    pairs = []
    for r in observations:
        goal = index.get((r['date'],mapping[r['home']],mapping[r['away']]))
        require(goal is not None and (not exact_kickoff or r['kickoff']==goal['kickoff']),
                'Missing or rescheduled fixture')
        pairs.append((r,goal))
    require(len({g['id'] for _,g in pairs})==len(pairs), 'Repeated history fixture')
    require(all(r['result']==g['result'] for r,g in pairs), 'Conflicting observed result')
    return sorted(g['id'] for _,g in pairs)


def logs(revision, directory):
    # Read pinned JSONs from the object store. Nothing is extracted to disk.
    data = subprocess.check_output(['git','archive','--format=tar',revision,directory],cwd=ROOT)
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        return [json.load(archive.extractfile(f)) for f in archive if f.isfile()]


def published(quality):
    # Older nested projections omit the league. Match both ID and kickoff
    # against the same snapshot, never infer PL from missing metadata.
    codes = {(str(f['fixtureId']),f['kickoff']):f['league'] for f in quality['fixtures']}
    items = []
    for projection in (quality,quality.get('prospective',{}),quality.get('nightly',{})):
        for f in projection.get('fixtures',[]):
            key = str(f['fixtureId']),f['kickoff']
            league = f.get('league',codes.get(key))
            require(league in ('BL1','PL') and codes.get(key,league)==league, 'Unclassified published league')
            if league=='BL1':
                items.append(key)
    return items


def check_logs():
    snapshots = logs(SOURCES_USED['availability'],'state/snapshots')
    require(len(snapshots)==SOURCES_USED['availabilitySnapshots'] and
            all(json.loads(d['payload'])['fixture']['competition']=='PL' for d in snapshots),
            'Unclassified availability fixture')
    records = logs(SOURCES_USED['trainer'],'sources')
    reviewed = [published(r) for r in records]
    require(len(records)==SOURCES_USED['qualitySnapshots'] and all(len(r)==1 for r in reviewed) and
            len({r[0] for r in reviewed})==1, 'Published history changed')
    print('PASS local Git snapshots',len(records),'quality,',len(snapshots),'availability')
    return reviewed[0][0]


def row(home,away,when,result):
    goals = [result[k] for k in SIDES]
    require(all(type(g) is int and 0<=g<=30 for g in goals), 'Invalid log result')
    return dict(home=home,away=away,date=when[:10],kickoff=when,result=goals)


def check_history(directory, charts, target):
    quality = json.loads(verified(directory/'guest-quality.json',SOURCES_USED['guestQualitySha256']))
    history = json.loads(verified(directory/'history.json',SOURCES_USED['historySha256']))
    listed = [v for v in history['items'] if v['prediction']['league']!='PL']
    require(len(listed)==1 and published(quality)==[target], 'Unclassified guest record')
    p,s = listed[0]['prediction'],listed[0]['latest']
    require(p['league']=='BL1' and (str(p['fixtureId']),p['kickoffAt'])==target and
            p['modelVersion']==PLAN['modelVersion'] and p['savedAt']<p['kickoffAt'] and
            s['status']=='settled' and s['providerStatus']=='FINISHED' and
            s['kickoffAt']==p['kickoffAt'] and s['checkedAt']==REVIEW['latestKnownCheck'],
            'Unknown guest target')
    seasons = {2025:[],2026:[]}
    for r in p['inputs']:
        require(r['status']=='FINISHED' and r['score']['duration']=='REGULAR' and r['utcDate']<p['savedAt'],
                'Invalid guest history')
        seasons[int(r['__year'])].append(row(r['homeTeam']['id'],r['awayTeam']['id'],r['utcDate'],
                                            r['score']['fullTime']))
    seasons[2026].append(row(p['homeId'],p['awayId'],p['kickoffAt'],s['result']))
    league = OBSERVED['league']
    current = [r for r in projected() if r['league']==league]
    prior = [dict(date=g.day.isoformat(),home=g.home,away=g.away,id=g.key,result=[g.home_goals,g.away_goals])
             for g in SOURCES['charts'][0](charts)[league].results if g.season==2025]
    earlier = align(seasons[2025],prior,False)
    aligned = align(seasons[2026],current,True)
    require(len(earlier)==OBSERVED['earlierSeasonAligned'] and aligned==OBSERVED['openLigaDBIds'] and
            next(g['kickoff'] for g in current if g['id']==OBSERVED['openLigaDBTarget'])==p['kickoffAt'],
            'Unaccounted guest overlap')
    print('PASS local log',len(earlier),'prior,',len(aligned),'current, zero conflicts')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--guest',type=Path)
    parser.add_argument('--charts',type=Path)
    args = parser.parse_args()
    if bool(args.guest)!=bool(args.charts):
        parser.error('provide both --guest and --charts, or neither')
    key = check_logs()
    if args.guest:
        check_history(args.guest,args.charts,key)
