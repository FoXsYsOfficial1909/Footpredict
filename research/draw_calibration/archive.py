"""Offline projection of cached replies. Never fetch fixtures or non-data assets."""
import argparse
from collections import Counter
import csv
from datetime import date, datetime
from hashlib import sha1, sha256
import json
from pathlib import Path
import re
from urllib.parse import quote

from research.league_audit.report import write_json
from . import PLAN, REPORT, verified
from .overlap import BOUNDS, OVERLAP_SHA

SCHEDULES = {
    'bl1':(4937,'germany1'), 'bl2':(4938,'germany2'), 'bl3':(4939,'germany3'),
    'ffb1':(5972,'wgermany1'), 'rln':(5998,'germany-north'), 'ere':(6027,'holland1'),
    'bl2h':(5958,'germany2'), 'BLÖ':(5990,'austria1'), 'öbl':(6032,'austria1')
}
ACTIVE = ('bl1', 'bl2', 'bl3', 'ffb1', 'rln', 'ere')
FILE_INDEX = '90134db5961f977f3ee1377cef9d4959011036c11c57c8c2d6e612299b70d927'
COLUMNS = ('leagueId','id','round','kickoff','lastUpdate','home','away','homeGoals','awayGoals')


def inventory_national(root):
    """Count dated, scored matches in the two formats found in these exact CC0 blobs."""
    info = {}
    files = json.loads(verified(REPORT/'openfootball-files.json',FILE_INDEX))
    for item in files:
        path = item['repo'].split('/')[1]+'-'+item['path'].replace('/','-')
        raw = (root/path).read_bytes()
        blob = sha1(b'blob '+str(len(raw)).encode()+b'\x00'+raw).hexdigest()
        if blob != item['sha'] or len(raw)!=item['size']:
            raise ValueError('Unpinned national archive')
        days = []
        year, day = 2026, None
        for line in raw.decode('utf-8').splitlines():
            label = re.fullmatch(r'\s*[A-Za-z]{3} ([A-Za-z]{3}) (\d{1,2})(?: (20\d\d))?\s*',line)
            if label:
                year = int(label[3] or year)
                month = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split().index(label[1])+1
                day = date(year,month,int(label[2])).isoformat()
            elif ((' v ' in line and re.search(r'\s\d+-\d+(?: \(\d+-\d+\))?\s*$',line))
                  or re.search(r'  \d+-\d+ (?:\(\d+-\d+\))? ',line)):
                if day is None:
                    raise ValueError('Undated result')
                days.append(day)
        if not days or max(days) >= PLAN['laterSearch'][0]:
            raise ValueError('Unclassified candidate for the later period')
        info[path] = dict(scored=len(days),last=max(days),later=0)
    return info


def end_score(game):
    if game.get('matchIsFinished') is not True:
        return None
    final = []
    halves = set()
    for row in game['matchResults']:
        pair = row['pointsTeam1'],row['pointsTeam2']
        if any(type(v) is not int or not 0<=v<=30 for v in pair):
            return None
        if row['resultTypeKind']=='After90Minutes' and row['resultTypeID']==2:
            final.append(pair)
        elif row['resultTypeKind']=='HalfTime' and row['resultTypeID']==1:
            halves.add(pair)
        else:
            return None
    if len(final)!=1 or len(halves)>1:
        return None
    # Optional event logs are corroboration only. Never derive missing goals
    # from event counts. Some feeds include the starting (0,0) position.
    if any(a>final[0][0] or b>final[0][1] for a,b in halves):
        return None
    states = {(g['scoreTeam1'],g['scoreTeam2']) for g in game.get('goals',[])}
    if states:
        steps = sorted(states|{(0,0)},key=sum)
        if (steps[0]!=(0,0) or steps[-1]!=final[0] or
                any((h-i,a-j) not in ((1,0),(0,1)) for (i,j),(h,a) in zip(steps,steps[1:]))):
            return None
    return final[0]


def project(games, shortcut):
    league_id, league = SCHEDULES[shortcut]
    rows, rejected = [], Counter()
    later_n = 0
    start, end = PLAN['laterSearch']
    for g in games:
        if (g['leagueId'],g['leagueSeason'],g['leagueShortcut'])!=(league_id,2026,shortcut):
            raise ValueError('Incorrect competition')
        kickoff = g['matchDateTimeUTC']
        day = datetime.strptime(kickoff,'%Y-%m-%dT%H:%M:%SZ').date().isoformat()
        if not '2026-06-01' <= day or day >= end:
            rejected['outsideWindow'] += 1
            continue
        later_n += int(day >= start)
        if not g['matchIsFinished']:
            rejected['unfinished'] += 1
            continue
        score = end_score(g)
        if score is None:
            rejected['invalidRegulationResult'] += 1
            continue
        update = g['lastUpdateDateTime']
        if not update or datetime.fromisoformat(update).date().isoformat()<day:
            rejected['invalidUpdate'] += 1
            continue
        rows.append((league_id,g['matchID'],g['group']['groupOrderID'],kickoff,update,
                     g['team1']['teamId'],g['team2']['teamId'],*score))
    if rows and shortcut not in ACTIVE:
        raise ValueError('Additional source needs an explicit conflict audit')
    stats = dict(league=league, leagueId=league_id, total=len(games), recorded=len(rows),
                 laterScheduled=later_n, laterRecorded=sum(r[3][:10]>=start for r in rows),
                 rejected=dict(rejected))
    return stats,rows


def late_counts(games, entries):
    """Count scheduled but unscored rows too, before the two duplicate exclusions."""
    selected = [g for g in games if BOUNDS[0]<=g['matchDateTimeUTC'][:10]<BOUNDS[1]]
    finished = sum(g['matchIsFinished'] is True for g in selected)
    recorded = sum(BOUNDS[0]<=row[3][:10]<BOUNDS[1] for row in entries)
    if not 0<=recorded<=finished:
        raise ValueError('Impossible match count')
    return dict(scheduled=len(selected),unfinished=len(selected)-finished,
                invalid=finished-recorded,recorded=recorded)


def archive(root, output):
    output.mkdir(parents=True,exist_ok=True)
    sources = root/'openligadb'
    catalog = (sources/'getavailableleagues.json').read_bytes()
    known = {(r['leagueShortcut'],r['leagueId']) for r in json.loads(catalog)
             if str(r['leagueSeason'])=='2026' and r['sport']['sportName']=='Fußball'}
    entries, stats, late = [], {}, {}
    for code,(league_id,_) in SCHEDULES.items():
        if (code,league_id) not in known:
            raise ValueError('Unknown schedule')
        file = sources/('getmatchdata-'+quote(code)+'-2026.json')
        raw = file.read_bytes()
        meta = json.loads(file.with_suffix('.meta').read_bytes())
        if (sha256(raw).hexdigest()!=meta['sha256'] or
                meta['url']!='https://api.openligadb.de/getmatchdata/'+quote(code)+'/2026'):
            raise ValueError('Wrong input snapshot')
        games = json.loads(raw)
        info,rows = project(games,code)
        stats[code] = {**info,**meta}
        if code in ACTIVE:
            late[info['league']] = late_counts(games,rows)
        entries.extend(rows)
    projection = output/'regulation.csv'
    with projection.open('w',encoding='utf-8',newline='') as f:
        writer = csv.writer(f,lineterminator='\n')
        writer.writerow(COLUMNS)
        writer.writerows(sorted(entries))
    manifest = dict(license='ODbL-1.0',source='https://www.openligadb.de',schedules=stats,
                    catalogSha256=sha256(catalog).hexdigest(),national=inventory_national(root/'openfootball'),
                    csvSha256=sha256(projection.read_bytes()).hexdigest())
    write_json(output/'inputs.json',manifest)
    write_json(output/'late-window.json',dict(inputSha256=sha256((output/'inputs.json').read_bytes()).hexdigest(),
               bounds=BOUNDS, overlapSha256=OVERLAP_SHA, schedules=late))


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    archive(args.input,args.output)
