"""Load pinned, licensed results locally. Never combine overlapping sources."""
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass, field
from datetime import date, datetime
from hashlib import sha256
import json
import re
import unicodedata

from research.data import Match
from research.league_coverage import DIVISIONS, WORLD, LIVE
from . import PLAN, digest


# Metadata only. The PR #3 downloader is not called by this offline experiment.
CHARTS = dict(zip(DIVISIONS + WORLD, (
    'premier', 'cha', 'eng1', 'eng2', 'national', 'scot-premier', 'scot-champ', 'scot1',
    'scot2', 'germany1', 'germany2', 'italy1', 'italy2', 'spain1', 'spain2', 'france1',
    'france2', 'holland1', 'belgium1', 'portugal1', 'turkey1', 'greece1', None, 'austria1',
    'brazil1', 'china', 'denmark1', 'finland1', 'ireland1', 'japan1', None, 'norway',
    'poland1', 'romania1', 'russia', 'sweden1', 'swiss1', None), strict=True))
OPEN = dict(E0='en.1', E1='en.2', E2='en.3', E3='en.4', SC0='sco.1', D1='de.1', D2='de.2',
            I1='it.1', I2='it.2', SP1='es.1', SP2='es.2', F1='fr.1', F2='fr.2', N1='nl.1',
            B1='be.1', P1='pt.1', T1='tr.1', G1='gr.1', ARG='ar.1', AUT='at.1', BRA='br.1',
            CHN='cn.1', JPN='jp.1', MEX='mx.1', USA='mls')


def normalized(text):
    return ' '.join(unicodedata.normalize('NFC', text).casefold().split())


@dataclass(frozen=True)
class Result(Match):
    kickoff: str  # UTC ISO string or YYYY-MM-DD when there is no reliable clock.


@dataclass
class League:
    code: str
    name: str
    country: str = ''
    results: list[Result] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    issues: Counter = field(default_factory=Counter)
    raw: int = 0

    def add(self, *, season, kickoff, home, away, score, split_season):
        self.raw += 1
        try:
            day = date.fromisoformat(kickoff[:10])
            if day.isoformat() != kickoff[:10]:
                raise ValueError()
            if len(kickoff) != 10:
                datetime.strptime(kickoff, '%Y-%m-%dT%H:%M:%SZ')
        except (TypeError, ValueError):
            self.issues['invalid_time'] += 1
            return
        if day.isoformat() >= PLAN['asOfExclusive']:
            self.issues['future'] += 1
            return
        # Some split seasons (Egypt 2023-24) finish in August. The season
        # label constrains the two years, not a uniform European end date.
        in_season = (date(season, 6, 1) <= day < date(season+2, 1, 1)
                     if split_season else day.year == season)
        if not in_season:
            self.issues['outside_season'] += 1
            return
        if not all(isinstance(t, str) and t.strip() and t == t.strip() and t != 'N.N.'
                   for t in (home, away)) or normalized(home) == normalized(away):
            self.issues['invalid_teams'] += 1
            return
        if isinstance(score, dict):
            if any(k in score for k in ('et', 'p', 'aet', 'pens')):
                self.issues['extra_time_or_penalties'] += 1
                return
            score = score.get('ft')
        if score is None:
            self.issues['unscored'] += 1
            return
        if not isinstance(score, list) or len(score) != 2 or any(type(x) != int or not 0 <= x <= 30 for x in score):
            self.issues['invalid_score'] += 1
            return
        self.results.append(Result(day, season, home, away, *score, kickoff))

    def validate(self):
        # Reject all scored appearances involved in a conflict. No use of the
        # later row's result to decide which version of a fixture to keep.
        counts = Counter((r.day, normalized(t)) for r in self.results for t in (r.home, r.away))
        clean = []
        for r in self.results:
            if max(counts[r.day, normalized(t)] for t in (r.home, r.away)) > 1:
                self.issues['repeated_team_day'] += 1
            else:
                clean.append(r)
        self.results = sorted(clean, key=lambda r: (r.kickoff, r.home, r.away))
        if len(self.results) + sum(self.issues.values()) != self.raw:
            raise ValueError('Source accounting mismatch for ' + self.code)

    def describe(self, mapping):
        days = [r.day for r in self.results]
        code = next((key for key, value in mapping.items() if value == self.code), None)
        app = next((key for key, value in LIVE.items() if code and value == code), None)
        return dict(league=self.code, name=self.name, country=self.country, archiveCode=code,
                    appCode=app, files=self.files, raw=self.raw, excluded=dict(self.issues),
                    accepted=len(days), seasonCounts=dict(Counter(str(r.season) for r in self.results)),
                    firstDate=min(days).isoformat() if days else None,
                    lastDate=max(days).isoformat() if days else None,
                    ageDays=(date.fromisoformat(PLAN['asOfExclusive'])-max(days)).days if days else None,
                    acceptedSha256=digest([(r.kickoff, r.season, r.home, r.away, r.home_goals, r.away_goals)
                                           for r in self.results]))


def fixture_identity(league, game):
    """A date and BOTH participants, independent of division, score or venue order."""
    country = league.country or league.code.split('.')[0]
    return (normalized(country), game.day, *sorted((normalized(game.home),normalized(game.away))))


def exclude_shared_fixtures(leagues):
    """Do not assign a promotion play-off to one of two competing divisions."""
    memberships = defaultdict(set)
    for code, league in leagues.items():
        for game in league.results:
            memberships[fixture_identity(league,game)].add(code)
    ambiguous = {identity for identity, codes in memberships.items() if len(codes) > 1}
    for league in leagues.values():
        clean = []
        for game in league.results:
            if fixture_identity(league,game) in ambiguous:
                league.issues['cross_division_fixture'] += 1
            else:
                clean.append(game)
        league.results = clean
        league.validate()
    return leagues


def load_charts(root):
    source = PLAN['sources']['charts']
    for name, checksum in source['sha256'].items():
        if sha256((root/name).read_bytes()).hexdigest() != checksum:
            raise ValueError('Unexpected Football Charts snapshot: ' + name)
    with (root/'leagues.csv').open(encoding='utf-8-sig', newline='') as f:
        catalog = {r['league']: r for r in csv.DictReader(f)}
    if len(catalog) != source['leagues'] or set(CHARTS.values()) - {None} - set(catalog):
        raise ValueError('League coverage changed')
    leagues = {code: League(code, r['league_name'], r['country'], files=['football_results.csv'])
               for code, r in catalog.items()}
    goals, seasons = Counter(), defaultdict(set)
    with (root/'football_results.csv').open(encoding='utf-8-sig', newline='') as f:
        for row in csv.DictReader(f):
            code = row['league']
            league = leagues[code]
            if (row['league_name'], row['country']) != (league.name, league.country):
                raise ValueError('League identity changed: ' + code)
            season = row['season']
            if not re.fullmatch(r'20\d\d(?:-20\d\d)?', season) or (
                    '-' in season and int(season[-4:]) != int(season[:4])+1):
                raise ValueError('Invalid season: ' + season)
            home, away = int(row['home_goals']), int(row['away_goals'])
            goals[code] += home + away
            seasons[code].add(season)
            if (row['ft_result'] != f'{home}:{away}' or home + away != int(row['total_goals'])
                    or row['result'] != ('H' if home > away else 'D' if home == away else 'A')):
                league.raw += 1
                league.issues['score_disagreement'] += 1
                continue
            if not row['kickoff_utc'] or row['kickoff_utc'] != row['match_date']+'T'+row['time']+':00Z':
                league.raw += 1
                league.issues['missing_or_inconsistent_utc'] += 1
                continue
            league.add(season=int(season[:4]), kickoff=row['kickoff_utc'], home=row['home_team'],
                       away=row['away_team'], score=[home, away], split_season='-' in season)
    if sum(l.raw for l in leagues.values()) != source['rawRows']:
        raise ValueError('Wrong total size')
    for code, league in leagues.items():
        expected = catalog[code]
        if (league.raw != int(expected['matches']) or goals[code] != int(expected['goals'])
                or seasons[code] != set(expected['seasons'].split())):
            raise ValueError('League totals disagree: ' + code)
    return exclude_shared_fixtures(leagues)


def load_openfootball(root):
    source = PLAN['sources']['openfootball']
    paths = [p.relative_to(root) for p in sorted(root.glob('20*/*.json'))
             if p.parent.name >= '2022' and '-full' not in p.stem
             and p.stem not in {'copa.l', 'uefa.cl', 'de.cup', 'at.cup'}]
    manifest = ''.join(sha256((root/p).read_bytes()).hexdigest()+'  '+p.as_posix()+'\n' for p in paths)
    if len(paths) != source['files'] or sha256(manifest.encode()).hexdigest() != source['manifestSha256']:
        raise ValueError('Unexpected OpenFootball snapshot')
    leagues = {}
    for path in paths:
        season = path.parent.name
        contents = json.loads((root/path).read_bytes())
        code = path.stem
        league = leagues.setdefault(code, League(code, code))
        league.name = contents['name'].replace(season, '').strip()
        league.files.append(path.as_posix())
        for g in contents['matches']:
            league.add(season=int(season[:4]), kickoff=g.get('date'), home=g.get('team1'),
                       away=g.get('team2'), score=g.get('score'), split_season='-' in season)
    if set(OPEN.values()) - set(leagues):
        raise ValueError('Missing OpenFootball league')
    return exclude_shared_fixtures(leagues)
