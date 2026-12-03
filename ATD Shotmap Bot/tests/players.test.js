const test = require('node:test');
const assert = require('node:assert/strict');
const { findPlayer, suggestPlayers } = require('../players');

const players = {
  1: 'Egor Dëmin',          // Latin ë
  2: 'Nikola Jokić',
  3: 'Jalen Williams',
  4: 'Jaylin Williams',
};

test('names without accents match accented names', () => {
  assert.equal(findPlayer(players, 'egor demin').id, '1');
  assert.equal(findPlayer(players, 'Egor Dëmin').id, '1');
  assert.equal(findPlayer(players, 'nikola jokic').id, '2');
});
test('Cyrillic lookalike letters in the source name still match', () => {
  const cyrillic = { 9: 'Egor Dёmin' };  // Cyrillic ё
  assert.equal(findPlayer(cyrillic, 'egor demin').id, '9');
  assert.equal(findPlayer(cyrillic, 'Egor Dëmin').id, '9');
});
test('one close spelling is accepted, ties and distant names are not', () => {
  assert.equal(findPlayer(players, 'egor demn').id, '1');
  assert.equal(findPlayer(players, 'jalin williams'), null);
  assert.equal(findPlayer(players, 'lebron james'), null);
});
test('exact match wins over partial matches', () => {
  assert.equal(findPlayer(players, 'jalen williams').id, '3');
});
test('suggestions share a name part', () => {
  assert.deepEqual(suggestPlayers(players, 'egor smith'), ['Egor Dëmin']);
});
