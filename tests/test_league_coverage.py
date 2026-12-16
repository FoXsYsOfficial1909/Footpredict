from datetime import date, timedelta
from unittest import TestCase
from unittest.mock import patch

from research.data import Match
from research.league_coverage import DIVISIONS, WORLD, collect, evaluate, live_catalog, parse_world


class LeagueCoverageTests(TestCase):
    def setUp(self):
        start = date(2025, 8, 1)
        self.rows = [Match(start + timedelta(days=i), 2025, 'ABCD'[i % 4],
                           'ABCD'[(i + 1) % 4], i % 4, (i // 4) % 4)
                     for i in range(175)]
        self.as_of = date(2025, 12, 25)

    def test_paired_metrics_and_future_fence(self):
        actual = evaluate(self.rows, self.as_of, 12)
        self.assertEqual(actual['compared'], 12)
        self.assertEqual(set(actual['metrics']), {'v1', 'learnedPoisson', 'leagueFrequency'})
        future = Match(date(2025, 12, 26), 2025, 'A', 'B', 5, 0)
        self.assertEqual(evaluate(self.rows + [future], self.as_of, 12), actual)

    def test_missing_data_is_not_fabricated(self):
        self.assertIsNone(evaluate(self.rows[:5], self.as_of)['metrics'])
        self.assertEqual(len(set(DIVISIONS)), 22)

    def test_source_failure_keeps_available_season(self):
        with patch('research.league_coverage.data.download_season',
                   side_effect=[OSError('unavailable'), (self.rows[:1], {'season': 2025})]):
            rows, sources, skipped = collect('E0', 2024, 2025, 'unused')
        self.assertEqual(len(rows), 1)
        self.assertEqual(sources, [{'season': 2025}])
        self.assertEqual(skipped[0]['season'], 2024)

    def test_world_calendar_and_split_season(self):
        csv_header = 'Country,League,Season,Date,Home,Away,HG,AG,Res\n'
        brazil = csv_header + 'Brazil,Serie A,2024,18/04/2024,A,B,1,1,D\nBrazil,Serie A,2024,25/04/2024,C,D,,,\n'
        russia = csv_header + 'Russia,Premier League,2023/2024,18/04/2024,A,B,2,1,H\n'
        matches, group, excluded = parse_world(brazil.encode(), 'BRA')
        self.assertEqual((matches[0].season, group, excluded['unscored']), (2024, ('Brazil','Serie A'), 1))
        self.assertEqual(parse_world(russia.encode(), 'RUS')[0][0].season, 2023)
        self.assertEqual(len(set(DIVISIONS + WORLD)), 38)

    def test_live_catalog_reports_listing_not_feed_verification(self):
        with patch('research.league_coverage.bounded_read',
                   return_value=b'{"competitions":[{"code":"BSA","type":"LEAGUE"},{"code":"WC","type":"CUP"}]}') as source:
            report = live_catalog()
        source.assert_called_once()
        self.assertEqual(report['status'], 'catalogue_observed')
        self.assertFalse(report['fixtureFeedsVerified'])
        self.assertEqual([x['historyDivision'] for x in report['competitions']], ['BRA', None])

    def test_fixture_probe_stops_on_quota(self):
        import json
        from urllib.error import HTTPError
        body = json.dumps({'competitions':[{'code': c, 'currentSeason': {'startDate': '2025-08-01'}} for c in ('PL','BL1','FL1')]}).encode()
        matches = json.dumps({'matches': [
            {'id': 42, 'competition': {'code':'PL'}, 'status':'FINISHED', 'score':{'fullTime':{'home':2,'away':1}}},
            {'id': 43, 'competition': {'code':'PL'}, 'status':'TIMED', 'utcDate':'2025-12-27T13:00:00Z'}]}).encode()
        quota = HTTPError('https://example.test',429,'quota',{},None)
        with patch('research.league_coverage.bounded_read', side_effect=[body, matches, quota]) as source:
            report = live_catalog(True, as_of=self.as_of)
        self.assertEqual(source.call_count, 3)
        self.assertTrue(source.call_args_list[1].args[0].endswith('/fd/competitions/PL/matches?season=2025'))
        self.assertEqual([x['fixtureStatus'] for x in report['competitions']], ['accessible','rate_limited','skipped_quota'])
        first = report['competitions'][0]
        self.assertEqual((first['completedMatches'], first['scheduledMatches']), (1,1))
