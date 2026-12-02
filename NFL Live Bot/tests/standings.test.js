const { test } = require('node:test');
const assert = require('node:assert/strict');
const { parse } = require('../commands');
const { Standings, parseStandings, standingsHTML, AFC, NFC } = require('../standings');

const entry = (name, seed, wins, losses, ties = 0, diff = 10) => ({ team: { displayName: name, abbreviation: name.slice(0, 3).toUpperCase() }, stats: [
  { name: 'playoffSeed', value: seed }, { name: 'wins', displayValue: String(wins) }, { name: 'losses', displayValue: String(losses) },
  { name: 'ties', displayValue: String(ties) }, { name: 'winPercent', displayValue: '.500' }, { name: 'streak', displayValue: 'W2' },
  { name: 'differential', value: diff }, { name: 'vs. Div.', displayValue: '1-1' }, { name: 'pointsFor', displayValue: '200' },
] });
const division = (name, teams) => ({ name, standings: { seasonDisplayName: '2026', entries: teams } });
const feed = { children: [
  { name: 'American Football Conference', abbreviation: 'AFC', children: [
    division('AFC East', [entry('Miami Dolphins', 14, 1, 8, 0, -90), entry('Buffalo Bills', 1, 8, 1, 0, 88)]),
    division('AFC West', [entry('Denver Broncos', 5, 7, 2), entry('Kansas City Chiefs', 2, 7, 2)]),
  ] },
  { name: 'National Football Conference', abbreviation: 'NFC', children: [
    division('NFC East', [entry('New York Giants', 3, 5, 3, 1), entry('Philadelphia Eagles', 16, 2, 7)]),
  ] },
] };

test('nfl standings parses with an optional conference', () => {
  assert.deepEqual(parse('nfl standings'), { command: 'standings', side: 'afc' });
  assert.deepEqual(parse('nfl standings NFC'), { command: 'standings', side: 'nfc' });
  assert.throws(() => parse('nfl standings east'), /AFC \/ NFC/);
});

test('standings group by division and sort by playoff seed', () => {
  const report = parseStandings(feed);
  assert.equal(report.season, '2026');
  assert.deepEqual(report.conferences.afc.divisions.map(d => d.name), ['AFC East', 'AFC West']);
  assert.deepEqual(report.conferences.afc.divisions[0].teams.map(t => t.name), ['Buffalo Bills', 'Miami Dolphins']);
  assert.throws(() => parseStandings({ children: [] }), /standings are unavailable/);
  const afc = standingsHTML({ conference: report.conferences.afc, season: report.season, asOf: '2026-11-16T12:00:00Z' });
  assert.equal((afc.match(/<tr class="leader/g) || []).length, 2);
  assert.equal((afc.match(/<tr class="wild/g) || []).length, 1);
  assert.equal((afc.match(/<tr class="out/g) || []).length, 1);
  assert.doesNotMatch(afc, /<th>T<\/th>/);
  assert.match(afc, /\+88/); assert.match(afc, /-90/);
  // A tied team adds the T column.
  assert.match(standingsHTML({ conference: report.conferences.nfc, season: '2026', asOf: '2026-11-16T12:00:00Z' }), /<th>T<\/th>/);
});

test('opens on the requested conference and buttons flip without refetching', async () => {
  const edits = [], calls = [];
  const data = { standings: async options => { calls.push(options); return parseStandings(feed); } };
  const standings = new Standings({ data, renderer: { render: async model => Buffer.from(model.conference.short) } });
  const message = { id: 'm1', edit: async body => edits.push(body) };
  await standings.open(message, 'nfc');
  assert.equal(edits.at(-1).files[0].description, 'NFC standings');
  const press = id => standings.handle({ customId: id, message, deferUpdate: async () => {}, followUp: async () => {} });
  await press(AFC);
  assert.equal(edits.at(-1).files[0].description, 'AFC standings');
  await press(NFC);
  assert.equal(edits.at(-1).files[0].description, 'NFC standings');
  assert.equal(calls.length, 1);
});
