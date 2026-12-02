const { test } = require('node:test');
const assert = require('node:assert/strict');
const { parse } = require('../commands');
const { ladderEditions, parseLadder, mvpHTML, movement } = require('../mvp');

const page = props => `<html><script id="__NEXT_DATA__" type="application/json">${JSON.stringify({ props: { pageProps: props } })}</script></html>`;
const article = (body, extra = {}) => page({ article: { title: 'Kia MVP Ladder: test', permalink: 'https://www.nba.com/news/kia-mvp-ladder-nov-13-2026', date: '2026-11-13T15:48:23Z', author: { name: 'Shaun Powell' }, contentFiltered: body, ...extra } });
const logo = '<img src="https://cdn.nba.com/logos/nba/1610612747/primary/L/72x72/logo.png" alt="Lakers logo" />';
const top10 = Array.from({ length: 10 }, (_, i) => `<h3>${i + 1}. ${logo} Player ${i + 1}, Team ${i + 1}</h3>
<p><a href="https://www.nba.com/player/1/x"><strong>Season stats:</strong></a> ${30 - i}.1 PPG, 7.5 RPG, 7.6 APG</p>
<p>Words about the player &#8212; with entities.</p>
<p><strong>Last week:</strong> ${i === 0 ? 'No. 3 ⬆️' : i === 1 ? 'Not ranked' : i === 2 ? 'No. 1 ⬇️' : `No. ${i + 1} ↔️`}</p>
<hr />`).join('\n');

test('nba mvp is a reserved command with no arguments', () => {
  assert.deepEqual(parse('nba mvp'), { command: 'mvp' });
  assert.deepEqual(parse('NBA MVP'), { command: 'mvp' });
  assert.throws(() => parse('nba mvp luka'), /!nba mvp/);
});

test('editions list keeps regular-season ladders newest first and drops Finals MVP ladders', () => {
  const items = [
    { permalink: 'https://www.nba.com/news/kia-mvp-ladder-nov-6-2026', date: '2026-11-06T14:00:00Z' },
    { permalink: 'https://www.nba.com/news/finals-mvp-ladder-june-10-2026', date: '2026-06-10T14:00:00Z' },
    { permalink: 'https://www.nba.com/news/kia-mvp-ladder-nov-13-2026', date: '2026-11-13T14:00:00Z' },
  ];
  assert.deepEqual(ladderEditions(page({ category: { latest: { items } } })), [
    'https://www.nba.com/news/kia-mvp-ladder-nov-13-2026', 'https://www.nba.com/news/kia-mvp-ladder-nov-6-2026']);
});

test('parses the top 10 with stats, last week and a numbered next 5', () => {
  const next = Array.from({ length: 5 }, (_, i) => `<p><strong>${11 + i}. ${logo} Next ${11 + i}, Club ${11 + i}</strong></p>`).join('\n');
  const ladder = parseLadder(article(`<p>Intro</p><hr />${top10}<h3>The next 5:</h3>${next}<p>Rankings are updated weekly.</p>`));
  assert.equal(ladder.entries.length, 10);
  assert.deepEqual(ladder.entries[0], { rank: 1, name: 'Player 1', team: 'Team 1', stats: '30.1 PPG, 7.5 RPG, 7.6 APG', lastWeek: 3 });
  assert.equal(ladder.entries[1].lastWeek, 0);
  assert.deepEqual(ladder.others.map(o => [o.rank, o.name, o.team]), [11, 12, 13, 14, 15].map(n => [n, `Next ${n}`, `Club ${n}`]));
  assert.equal(ladder.alphabetical, false);
  assert.equal(ladder.author, 'Shaun Powell');
});

test('parses the older layout: "Last week’s ranking", spelled-out stats and an alphabetical five more', () => {
  const body = `<h3>1. Shai Gilgeous-Alexander, Oklahoma City Thunder</h3>
<p><a href="x"><strong>Last week</strong>’<strong>s ranking:</strong></a> No. 2 ⬆️<br />
<a href="y"><strong>Season stats:</strong></a> 31.1 points, 4.3 rebounds, 6.6 assists</p>
<p><strong>His case:</strong> Text.</p>
${Array.from({ length: 4 }, (_, i) => `<h3>${i + 2}. Other ${i + 2}, Team</h3><p><strong>Season sats:</strong> 20 points and 5 rebounds</p>`).join('')}
<hr /><p><strong>And five more (listed alphabetically):</strong> Jalen Brunson, New York Knicks; Jalen Duren, Detroit Pistons</p><p>* * *</p>`;
  const ladder = parseLadder(article(body));
  assert.deepEqual(ladder.entries[0], { rank: 1, name: 'Shai Gilgeous-Alexander', team: 'Oklahoma City Thunder', stats: '31.1 PPG, 4.3 RPG, 6.6 APG', lastWeek: 2 });
  assert.equal(ladder.entries[1].stats, '20 PPG, 5 RPG');
  assert.equal(ladder.entries[1].lastWeek, null);
  assert.deepEqual(ladder.others.map(o => [o.rank, o.name, o.team]), [[null, 'Jalen Brunson', 'New York Knicks'], [null, 'Jalen Duren', 'Detroit Pistons']]);
  assert.equal(ladder.alphabetical, true);
});

test('a watchlist edition without numbered headings yields no ranking', () => {
  assert.equal(parseLadder(article('<h3>Luka Dončić, Los Angeles Lakers</h3><p>Text</p>')).entries.length, 0);
});

test('movement badges and escaped card', () => {
  assert.deepEqual(movement({ rank: 1, lastWeek: 3 }), { cls: 'up', label: '▲ 2' });
  assert.deepEqual(movement({ rank: 4, lastWeek: 3 }), { cls: 'down', label: '▼ 1' });
  assert.deepEqual(movement({ rank: 4, lastWeek: 4 }), { cls: 'same', label: '—' });
  assert.deepEqual(movement({ rank: 4, lastWeek: 0 }), { cls: 'new', label: 'NEW' });
  const ladder = parseLadder(article(top10));
  ladder.entries[0].name = '<script>x</script>';
  ladder.entries[0].headshot = 'https://evil.example/x.png';
  const html = mvpHTML({ ladder });
  assert.doesNotMatch(html, /<script>x/);
  assert.doesNotMatch(html, /evil\.example/);
  assert.equal((html.match(/class="row/g) || []).length, 10);
  assert.match(html, /13 Nov 2026 edition · by Shaun Powell/);
});
