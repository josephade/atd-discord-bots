const escape = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const espnImage = url => /^https:\/\/a\.espncdn\.com\//.test(url || '') ? url : '';
// [label, season-stat key, which way is better (0 = shown, never "won")]. Per-game unless noted.
const SECTIONS = {
  passing: ['Passing', [['PASS YDS', 'passingYards', 1], ['PASS TD', 'passingTouchdowns', 1], ['INT THROWN', 'interceptions', -1], ['CMP %', 'completionPct', 1], ['YDS / ATT', 'yardsPerPassAttempt', 1], ['PASSER RTG', 'QBRating', 1], ['QBR', 'adjQBR', 1]]],
  rushing: ['Rushing', [['CARRIES', 'rushingAttempts', 1], ['RUSH YDS', 'rushingYards', 1], ['RUSH TD', 'rushingTouchdowns', 1], ['YDS / CARRY', 'yardsPerRushAttempt', 1]]],
  receiving: ['Receiving', [['TARGETS', 'receivingTargets', 1], ['RECEPTIONS', 'receptions', 1], ['REC YDS', 'receivingYards', 1], ['REC TD', 'receivingTouchdowns', 1], ['YDS / REC', 'yardsPerReception', 1]]],
  defensive: ['Defense', [['TACKLES', 'totalTackles', 1], ['SOLO TACKLES', 'soloTackles', 1], ['SACKS', 'sacks', 1], ['FORCED FUM', 'fumblesForced', 1], ['INTERCEPTIONS', 'interceptions', 1], ['PASSES DEF', 'passesDefended', 1]]],
  kicking: ['Kicking', [['FG (SEASON)', 'fieldGoalsMade/fieldGoalAttempts', 0], ['FG %', 'fieldGoalPct', 1], ['LONG FG', 'longFieldGoalMade', 1], ['XP (SEASON)', 'extraPointsMade/extraPointAttempts', 0], ['KICK PTS', 'totalKickingPoints', 1]]],
  punting: ['Punting', [['PUNTS', 'punts', 0], ['GROSS AVG', 'grossAvgPuntYards', 1], ['INSIDE 20', 'puntsInside20', 1], ['LONG PUNT', 'longPunt', 1]]],
};
const ORDER = ['passing', 'rushing', 'receiving', 'defensive', 'kicking', 'punting'];
const DEFENSE = new Set(['DE', 'DT', 'NT', 'DL', 'EDGE', 'LB', 'OLB', 'ILB', 'MLB', 'CB', 'S', 'FS', 'SS', 'DB', 'SAF']);
// The same key can mean different things by position (a QB's "interceptions" are thrown,
// a corner's are caught; a QB's "sacks" are taken), so each player only fills the sections
// that belong to their position.
function sectionsFor(position, stats = {}) {
  const pos = String(position || '').toUpperCase();
  if (pos === 'QB') return ['passing', 'rushing'];
  if (['RB', 'FB', 'HB'].includes(pos)) return ['rushing', 'receiving'];
  // Receivers' rushing only when they actually carry the ball, so it isn't a block of zeros.
  if (['WR', 'TE'].includes(pos)) return Number(stats.rushingAttempts) > 0 ? ['receiving', 'rushing'] : ['receiving'];
  if (['PK', 'K'].includes(pos)) return ['kicking'];
  if (pos === 'P') return ['punting'];
  if (DEFENSE.has(pos)) return ['defensive'];
  return ORDER.filter(key => SECTIONS[key][1].some(([, stat]) => stats[stat] !== undefined)).slice(0, 2);
}
const value = v => (/^-?\d+(\.\d+)?$/.test(String(v)) ? Number(v) : null);
// NFL records can carry ties ("5-3-1"); a tie counts as half a win.
const winPct = record => {
  const m = String(record || '').match(/^(\d+)-(\d+)(?:-(\d+))?$/);
  if (!m) return null;
  const [w, l, t] = [m[1], m[2], m[3] || 0].map(Number);
  return w + l + t ? (w + t / 2) / (w + l + t) : null;
};
// Returns 0 or 1 for the better side, or -1 for a tie / nothing to compare.
function leader(a, b, direction) {
  if (!direction || a === null || b === null || a === b) return -1;
  return (a > b) === (direction > 0) ? 0 : 1;
}
function compareHTML({ sides, label }) {
  const colors = sides.map(s => (/^[a-f0-9]{6}$/i.test(s.player.team?.color || '') ? `#${s.player.team.color}` : '#d50a0a'));
  const owned = sides.map(s => new Set(sectionsFor(s.player.position?.abbreviation, s.stats)));
  const shown = ORDER.filter(key => owned.some(set => set.has(key)));
  const wins = [0, 0];
  const row = (title, values, direction) => {
    const best = leader(value(values[0]), value(values[1]), direction);
    if (best >= 0) wins[best]++;
    const cell = i => `<div class="val ${best === i ? 'best' : best >= 0 ? 'dim' : ''} ${i ? 'right' : 'left'}" style="--c:${colors[i]}">${escape(values[i])}</div>`;
    return `<div class="row">${cell(0)}<div class="label">${title}${direction < 0 ? '<small>LOWER IS BETTER</small>' : ''}</div>${cell(1)}</div>`;
  };
  const fp = sides.map(s => s.stats.FP ?? '—');
  const rows = [row('GAMES', sides.map(s => String(s.games)), 0)];
  for (const key of shown) {
    const [title, fields] = SECTIONS[key];
    rows.push(`<div class="section">${escape(title)}</div>`);
    for (const [name, stat, direction] of fields) rows.push(row(name, sides.map((s, i) => owned[i].has(key) ? s.stats[stat] ?? '—' : '—'), direction));
  }
  if (fp.some(v => v !== '—')) rows.push(`<div class="section">Fantasy</div>`, row('FANTASY PTS', fp, 1));
  const recordBest = leader(winPct(sides[0].record), winPct(sides[1].record), 1);
  const head = (s, i) => {
    const team = s.player.team || {};
    const shot = espnImage(s.player.headshot?.href), logo = espnImage(team.logo || team.logos?.[0]?.href);
    return `<div class="player ${i ? 'right' : 'left'}" style="--c:${colors[i]}">${shot ? `<img class="portrait" src="${escape(shot)}">` : '<div class="portrait"></div>'}<h1>${escape(s.player.displayName)}</h1><div class="team">${logo ? `<img src="${escape(logo)}">` : ''}${escape(team.displayName || '')}${s.player.position?.abbreviation ? ` · ${escape(s.player.position.abbreviation)}` : ''}</div>
      <div class="record ${recordBest === i ? 'best' : recordBest >= 0 ? 'dim' : ''}"><b>${escape(s.record || '—')}</b><span>TEAM RECORD</span></div><div class="tally"><b>${wins[i]}</b> categories led</div></div>`;
  };
  return `<!doctype html><html><head><meta charset="utf-8"><style>
    *{box-sizing:border-box}body{margin:0;background:#090d13;font-family:Arial,sans-serif;color:#f3f6fa}main{width:1120px;padding:34px 44px 24px;border-top:5px solid;border-image:linear-gradient(90deg,${colors[0]},${colors[1]}) 1;background:radial-gradient(ellipse at 0% 0%,${colors[0]}33,transparent 45%),radial-gradient(ellipse at 100% 0%,${colors[1]}33,transparent 45%),#090d13}
    .eyebrow{text-align:center;font-size:13px;letter-spacing:3px;color:#8193a9;font-weight:700;margin-bottom:22px}.top{display:grid;grid-template-columns:1fr 70px 1fr;align-items:start}.vs{align-self:center;text-align:center;font-size:26px;font-weight:800;color:#5d7088}
    .player{display:flex;flex-direction:column;align-items:center;text-align:center}.portrait{width:150px;height:150px;border-radius:50%;object-fit:cover;object-position:top;background:#16222f;border:3px solid var(--c)}h1{font-size:33px;margin:16px 0 8px;letter-spacing:-.6px}.team{display:flex;align-items:center;gap:8px;font-size:16px;color:#a5b3c5}.team img{width:24px;height:24px;object-fit:contain}
    .record{margin-top:16px;padding:10px 26px;border-radius:12px;border:1px solid #273749;background:#111b28}.record b{display:block;font-size:28px;font-variant-numeric:tabular-nums}.record span{display:block;font-size:10px;letter-spacing:1.3px;color:#91a4bc;margin-top:4px}.tally{margin-top:12px;font-size:14px;color:#9fb2c9}.tally b{color:#fff;font-size:18px}
    .stats{margin-top:26px;background:#111a26;border:1px solid #243448;border-radius:16px;overflow:hidden}.row{display:grid;grid-template-columns:1fr 220px 1fr;align-items:center;border-top:1px solid #1b2836;min-height:46px}.row:first-child{border-top:none}
    .section{text-align:center;font-size:11px;letter-spacing:2.4px;font-weight:700;color:#e9eef5;background:#0c131c;padding:8px;border-top:1px solid #243448;text-transform:uppercase}
    .label{text-align:center;font-size:12px;letter-spacing:1.6px;color:#8193a9;font-weight:700}.label small{display:block;font-size:8.5px;letter-spacing:1px;color:#5f738b;margin-top:3px}
    .val{font-size:23px;font-variant-numeric:tabular-nums;padding:9px 34px;color:#c7d3e2;height:100%;display:flex;align-items:center}.val.left{justify-content:flex-end}.val.right{justify-content:flex-start}
    .best{color:#fff;font-weight:800;text-shadow:0 0 14px var(--c)}.val.best.left{background:linear-gradient(270deg,color-mix(in srgb,var(--c) 34%,transparent),transparent 85%);box-shadow:inset -4px 0 0 var(--c)}.val.best.right{background:linear-gradient(90deg,color-mix(in srgb,var(--c) 34%,transparent),transparent 85%);box-shadow:inset 4px 0 0 var(--c)}.dim{color:#5a6b80}
    .record.best{border-color:var(--c);box-shadow:0 0 18px color-mix(in srgb,var(--c) 45%,transparent)}.record.dim b{color:#6b7c91}
    footer{margin-top:20px;padding-top:14px;border-top:1px solid #243448;display:flex;justify-content:space-between;gap:20px;color:#71859f;font-size:11px;line-height:1.6}
  </style></head><body><main><div class="eyebrow">NFL LIVE · PLAYER COMPARISON · ${escape(label || 'CURRENT SEASON')}</div>
  <div class="top">${head(sides[0], 0)}<div class="vs">VS</div>${head(sides[1], 1)}</div>
  <div class="stats">${rows.join('')}</div>
  <footer><span>Source: ESPN · per-game regular-season averages; rates, longs and FG/XP from season totals<br>Stats shown by position · team record = current team</span><span>FP: ESPN standard PPR scoring<br>Ties and games played are not highlighted</span></footer></main></body></html>`;
}
module.exports = { compareHTML, leader, sectionsFor, winPct };
