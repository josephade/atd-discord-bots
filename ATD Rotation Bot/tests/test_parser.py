import unittest
from parser import parse_rotation_body


class RotationNameTests(unittest.TestCase):
    roster=['Ja Morant','Michael Jordan','Joe Johnson','Paul Millsap','Moses Malone','Karl Malone']

    def test_full_names_from_reported_line(self):
        _,segments,error=parse_rotation_body(['12 Ja Morant Michael Jordan Joe Johnson Paul Millsap Moses Malone'],self.roster)
        self.assertIsNone(error)
        self.assertEqual([p['player'] for p in segments[0]['positions'].values()],self.roster[:5])
        self.assertEqual(segments[0]['minutes'],12)

    def test_mixed_full_names_surnames_and_declared_nicknames(self):
        _,segments,error=parse_rotation_body(['MJ=Michael Jordan','12 Ja Morant MJ Johnson Millsap Moses Malone'],self.roster)
        self.assertIsNone(error)
        self.assertEqual([p['player'] for p in segments[0]['positions'].values()],self.roster[:5])

    def test_existing_single_word_nicknames_still_work(self):
        _,segments,error=parse_rotation_body(['MJ=Michael Jordan','MM=Moses Malone','12 Morant MJ Johnson Millsap MM'],self.roster)
        self.assertIsNone(error)
        self.assertEqual(len(segments[0]['positions']),5)

    def test_not_on_roster_or_wrong_player_count_fails(self):
        for line in ('12 Ja Morant Michael Jordan Joe Johnson Paul Millsap',
                     '12 Ja Morant Michael Jordan Joe Johnson Paul Millsap Unknown Player',
                     '12 Ja Morant Michael Jordan Joe Johnson Paul Millsap Moses Malone Karl Malone'):
            self.assertIsNotNone(parse_rotation_body([line],self.roster)[2])

    def test_ambiguous_surname_requires_fuller_name(self):
        self.assertIsNotNone(parse_rotation_body(['12 Morant Jordan Johnson Millsap Malone'],self.roster)[2])


if __name__=='__main__':
    unittest.main()
