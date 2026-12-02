const { test } = require('node:test');
const assert = require('node:assert/strict');
const { parse } = require('../commands');
const { NFLData } = require('../data');
const { compareHTML, leader, sectionsFor, winPct } = require('../compare_layout');

const roster = [
  { id: 'ja', displayName: 'Josh Allen' }, { id: 'pm', displayName: 'Patrick Mahomes' },
  { id: 'jac', displayName: "Ja'Marr Chase" }, { id: 'jj', displayName: 'Justin Jefferson' },
];
const data = () => { const d = new NFLData(); d.players = async () => roster; return d; };
const side = (id, pos, stats, games = 9, record = '8-1') => ({ player: { id, displayName: id, position: { abbreviation: pos }, team: { displayName: 'Team' } }, stats, games, record });

test('nfl compare is a reserved subcommand that needs players', () => {
  assert.deepEqual(parse('nfl compare Josh Allen vs Patrick Mahomes'), { command: 'compare', query: 'Josh Allen vs Patrick Mahomes' });
  assert.throws(() => parse('nfl compare'), /Name two players/);
});

test('two names split on vs, comma or pipe, or by trying every split point', async () => {
  const d = data();
  for (const q of ['Josh Allen vs Patrick Mahomes', 'Josh Allen, Patrick Mahomes', 'Josh Allen | Patrick Mahomes', 'Josh Allen Patrick Mahomes']) {
    assert.deepEqual((await d.comparePlayers(q)).map(s => s.player.id), ['ja', 'pm'], q);
  }
  await assert.rejects(data().comparePlayers('Josh Allen vs Zzzzzz'), /No current NFL player matches “Zzzzzz”/);
  await assert.rejects(data().comparePlayers('Allen'), /Name two players/);
});

test('sections follow position', () => {
  assert.deepEqual(sectionsFor('QB'), ['passing', 'rushing']);
  assert.deepEqual(sectionsFor('WR', { rushingAttempts: '0.4' }), ['receiving', 'rushing']);
  assert.deepEqual(sectionsFor('WR', { rushingAttempts: '0.0' }), ['receiving']);
  assert.deepEqual(sectionsFor('RB'), ['rushing', 'receiving']);
  assert.deepEqual(sectionsFor('CB'), ['defensive']);
  assert.deepEqual(sectionsFor('PK'), ['kicking']);
  assert.deepEqual(sectionsFor('OT', { rushingYards: '1.0' }), ['rushing']);
});

test('ties count as half a win in team records', () => {
  assert.equal(winPct('8-1'), 8 / 9);
  assert.equal(winPct('5-3-1'), 5.5 / 9);
  assert.equal(winPct(''), null);
});

test('QB vs QB highlights the better side; interceptions thrown are lower-is-better', () => {
  assert.equal(leader(2, 3, -1), 0); assert.equal(leader(4, 4, 1), -1); assert.equal(leader(9, 2, 0), -1);
  const html = compareHTML({ label: '2026 Regular Season', sides: [
    side('A', 'QB', { passingYards: '247.0', interceptions: '0.8', FP: '24.7' }),
    side('B', 'QB', { passingYards: '210.0', interceptions: '0.5', FP: '20.1' }, 9, '5-3-1'),
  ] });
  assert.match(html, /val best left[^>]*>247\.0</);
  assert.match(html, /val best right[^>]*>0\.5</);
  assert.match(html, /record best"><b>8-1</);
  assert.match(html, />Passing</); assert.match(html, />Rushing</); assert.doesNotMatch(html, />Receiving</);
});

test('a QB never fills defensive rows with sacks taken or interceptions thrown', () => {
  const html = compareHTML({ sides: [
    side('QB', 'QB', { sacks: '2.0', interceptions: '0.8' }),
    side('DE', 'DE', { sacks: '1.0', interceptions: '0.0', FP: '—' }),
  ] });
  // In the Defense section the QB side is blank, so nothing is "won" there.
  const defense = html.slice(html.indexOf('>Defense<'));
  assert.match(defense, /val  left[^>]*>—<\/div><div class="label">SACKS/);
  assert.doesNotMatch(defense, /val best/);
  // Neither side has fantasy points, so the Fantasy section is left out.
  assert.doesNotMatch(html, />Fantasy</);
});
