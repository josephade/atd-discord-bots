import copy
import hashlib
import json
from pathlib import Path
import random
import unittest
from unittest.mock import patch

import engine
import offense
from test_playoffs import series


def fixture():
    return json.loads(Path(__file__).with_name('opportunity_series_fixture.json').read_text(encoding='utf-8'))


class OpportunityTests(unittest.TestCase):
    def test_saved_20_replay_is_unchanged(self):
        game = engine.simulate(series(), 1, 'legacy-audit-fixture', version='2.0')
        self.assertEqual(hashlib.sha256(json.dumps(game, sort_keys=True).encode()).hexdigest(),
                         'aa06fb54b6df7bb75555ae4090a0f6bfca00d12805d82e988851db145d44841c')

    def test_free_throws_share_current_usage_instead_of_ten_old_roles(self):
        s = fixture()
        results = []
        for version in ('2.0', engine.VERSION):
            totals = [dict(fga=0, fta=0) for _ in range(2)]
            players = {name: dict(fga=0, pts=0) for name in ('Luka Doncic', 'Charles Barkley')}
            capped = 0
            for i in range(250):
                game = engine.simulate(s, 1, 'opportunity-' + str(i), version=version)
                for side, box in enumerate(game['boxes']):
                    capped += sum(r['fta'] for r in box) == 45
                    self.assertEqual(sum(r['pts'] for r in box), game['scores'][side])
                    for row in box:
                        for k in totals[side]: totals[side][k] += row[k]
                        if row['name'] in players:
                            for k in players[row['name']]: players[row['name']][k] += row[k]
                        self.assertEqual(row['pts'], 2 * row['fgm'] + row['tpm'] + row['ftm'])
                        self.assertLessEqual(row['ftm'], row['fta'])
                        self.assertLessEqual(row['fgm'], row['fga'])
                        self.assertLessEqual(row['tpm'], row['tpa'])
                        self.assertLessEqual(row['min'], (40 if game['ot'] else 36) if version == engine.VERSION else 37)
            results.append((totals, players, capped))
        old, new = results
        for a, b in zip(old[0], new[0]):
            self.assertLess(b['fta'], a['fta'] * .85)
            self.assertGreater(b['fga'], a['fga'] * 1.07)
        self.assertLess(new[2], 25)  # No persistent 45-FTA clipping.
        self.assertGreater(new[1]['Luka Doncic']['fga'], old[1]['Luka Doncic']['fga'] * 1.2)
        self.assertGreater(new[1]['Charles Barkley']['fga'], old[1]['Charles Barkley']['fga'] * 1.1)

    def test_coupled_opportunities_do_not_depend_on_made_shots(self):
        players = fixture()['high']['roster']
        context = dict(minutes=[35]*5+[13]*5, fouls=[2]*10, free_throws=1, interior=.2,
            duels=[dict(outside=.2, post=.2, post_exposure=.4) for _ in players],
            physical=[dict(two_bonus=0, three_bonus=0, opportunity=1) for _ in players],
            three_adjustments=[0]*10, motion_volume=[1]*10, motion_system=[0]*10, perimeter=[.2]*10)
        boxes = []
        for hit in (False, True):
            with patch.object(offense, 'conditioned_makes', side_effect=lambda rng, events, score: [hit]*len(events)):
                boxes.append(offense.make_box(random.Random(5), players, 110, context,
                                              engine.offensive_roles(players), coupled=True))
        for a, b in zip(*boxes):
            for k in ('fga', 'tpa', 'fta'): self.assertEqual(a[k], b[k])

    def test_shorter_guard_advantage_is_present_but_does_not_remove_team_help(self):
        s = fixture()
        neutral = copy.deepcopy(s)
        for p in neutral['low']['roster']:
            p['profile'].pop('height_inches', None)
            p['profile'].pop('weight_lbs', None)
        # Each game draws its own shooting form, so compare averages.
        def average(source):
            rows = [engine.simulate(source, 1, 'size-audit-' + str(i))['boxes'][1][0] for i in range(300)]
            return dict(rows[0], **{k: sum(r[k] for r in rows) / len(rows)
                                    for k in ('matchup_three_pct', 'matchup_two_pct')})
        actual, ordinary = average(s), average(neutral)
        self.assertGreater(actual['physical_matchup']['height_edge'], 0)
        self.assertGreater(actual['matchup_three_pct'], ordinary['matchup_three_pct'])
        self.assertGreater(actual['matchup_two_pct'], ordinary['matchup_two_pct'])
        self.assertGreater(actual['interior_resistance'], 0)


if __name__ == '__main__':
    unittest.main()
