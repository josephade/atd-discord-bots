// Match a typed player name against the source's { id: name } list.

// Cyrillic letters that look like Latin ones (e.g. "Dёmin" written with a
// Cyrillic ё). Accent stripping alone turns them into spaces.
const LOOKALIKES = {
  а: 'a', в: 'b', е: 'e', ё: 'e', к: 'k', м: 'm', н: 'h', о: 'o',
  р: 'p', с: 'c', т: 't', у: 'y', х: 'x', і: 'i', ј: 'j',
};

function norm(s) {
  return (s || '').toLowerCase()
    .replace(/[а-яёіј]/g, c => LOOKALIKES[c] || c)
    .normalize('NFD').replace(/[̀-ͯ]/g, '')
    .replace(/[^a-z0-9 ]/g, ' ').replace(/\s+/g, ' ').trim();
}

function distance(a, b) {
  let prev = Array.from({ length: b.length + 1 }, (_, i) => i);
  for (let i = 1; i <= a.length; i++) {
    const cur = [i];
    for (let j = 1; j <= b.length; j++) {
      cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
    }
    prev = cur;
  }
  return prev[b.length];
}

// Returns { id, name } or null. Exact match first, then containment, then a
// single closest spelling within 2 edits (for odd characters and typos).
function findPlayer(playerMap, playerName) {
  const target = norm(playerName);
  if (!target) return null;
  const entries = Object.entries(playerMap).map(([id, name]) => ({ id, name, key: norm(name) }));

  const exact = entries.find(e => e.key === target);
  if (exact) return { id: exact.id, name: exact.name };

  const partial = entries.find(e => e.key && (e.key.includes(target) || target.includes(e.key)));
  if (partial) return { id: partial.id, name: partial.name };

  let best = null, bestDist = Infinity, tied = false;
  for (const e of entries) {
    const d = distance(target, e.key);
    if (d < bestDist) { best = e; bestDist = d; tied = false; }
    else if (d === bestDist) tied = true;
  }
  if (best && bestDist <= 2 && !tied) return { id: best.id, name: best.name };
  return null;
}

function suggestPlayers(playerMap, playerName, limit = 3) {
  const parts = norm(playerName).split(' ').filter(p => p.length > 2);
  return Object.values(playerMap).filter(n => parts.some(p => norm(n).includes(p))).slice(0, limit);
}

module.exports = { norm, findPlayer, suggestPlayers };
