from datetime import date, timedelta
from unittest import TestCase
from unittest.mock import patch

from research.data import Match
from research.league_coverage import DIVISIONS, collect, evaluate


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
