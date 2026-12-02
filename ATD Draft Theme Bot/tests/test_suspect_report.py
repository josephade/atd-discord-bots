import sys
from pathlib import Path
import unittest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from suspect_report import render_report, render_penalties


class ReportTests(unittest.TestCase):
    def test_penalty_report_handles_empty_duos_and_unavailable_logos(self):
        summary = [dict(names=['First GM', 'Second GM'], caught_wins=5, market_wins=10,
                        bought_guesses=2, total_wins=15)]
        catches = [dict(target_name='First GM', guesser_name='Accuser', team='Los Angeles Lakers',
                        logo='<:Lakers:1234>', penalty_kind='wins', penalty_amount=5),
                   dict(target_name='Playoff GM', guesser_name='Another accuser', team='Chicago Bulls',
                        logo=':Bulls:', penalty_kind='odds_percent', penalty_amount=10)]
        for data in (dict(summary=[], catches=[]), dict(summary=summary, catches=catches)):
            output = render_penalties('ATD 114 - Anon Budget', data, {'1234': b'bad image'})
            picture = Image.open(output)
            self.assertEqual(picture.format, 'PNG')
            self.assertEqual(picture.width, 1600)
            self.assertFalse(getattr(picture, 'is_animated', False))

    def test_all_rows_fit_one_image_including_large_roster_and_empty_report(self):
        for count in (0, 16, 17, 60):
            stats = dict(used=54, correct=3, wrong=51, accuracy=100*3/54, bought=28, market_cost=140,
                         gms=[dict(user_id=i, name='A very long GM username ' * 3, used=i, correct=0, bought=0)
                              for i in range(count)])
            image = Image.open(render_report('ATD 114 — Anon Budget', stats))
            self.assertEqual(image.format, 'PNG')
            self.assertEqual(image.width, 1600)
            self.assertLess(image.height, 2100)
            self.assertFalse(getattr(image, 'is_animated', False))


if __name__ == '__main__':
    unittest.main()
