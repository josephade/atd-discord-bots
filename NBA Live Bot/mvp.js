const { ActionRowBuilder, ButtonBuilder, ButtonStyle, AttachmentBuilder } = require('discord.js');
// NBA.com's weekly Kia MVP Ladder: a category page lists the editions, each edition is an
// article whose Top 10 are <h3>N. Player, Team</h3> headings (plus 11-15 or "five more").
const CATEGORY = 'https://www.nba.com/news/category/kia-race-to-the-mvp-ladder';
const escape = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const image = url => /^https:\/\/(a\.espncdn\.com|cdn\.nba\.com)\//.test(url || '') ? escape(url) : '';
const decode = s => String(s)
  .replace(/&#(\d+);/g, (_, n) => String.fromCodePoint(Number(n)))
  .replace(/&#x([0-9a-f]+);/gi, (_, n) => String.fromCodePoint(parseInt(n, 16)))
  .replace(/&nbsp;/g, ' ').replace(/&quot;/g, '"').replace(/&#39;|&apos;/g, "'")
  .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
const text = s => decode(String(s).replace(/<br\s*\/?>|<\/p>/gi, '\n').replace(/<[^>]+>/g, ''))
  .replace(/[ \t ]+/g, ' ').replace(/ *\n */g, '\n').trim();

function nextData(page) {
  const m = String(page).match(/<script id="__NEXT_DATA__"[^>]*>([\s\S]*?)<\/script>/);
  if (!m) throw new Error('The NBA.com MVP Ladder page changed format.');
  return JSON.parse(m[1]);
}
// Newest first; Finals MVP ladders live in the same category and are left out.
function ladderEditions(page) {
  const items = nextData(page).props?.pageProps?.category?.latest?.items || [];
  return items.filter(item => /\/news\/kia-mvp-ladder-/.test(item.permalink || ''))
    .sort((a, b) => Date.parse(b.date) - Date.parse(a.date)).map(item => item.permalink);
}
const splitName = s => {
  const at = s.lastIndexOf(', ');
  return at > 0 ? { name: s.slice(0, at).trim(), team: s.slice(at + 2).trim() } : { name: s.trim(), team: '' };
};
// "31.1 points, 4.3 rebounds" and "31.1 PPG, 4.3 RPG" both come out as PPG / RPG.
const shortStats = s => s.replace(/\b(points|rebounds|assists|steals|blocks)\b/gi, w => ({ points: 'PPG', rebounds: 'RPG', assists: 'APG', steals: 'SPG', blocks: 'BPG' }[w.toLowerCase()]))
  .replace(/\s+and\s+/g, ', ').replace(/\.$/, '').trim();
function parseLadder(page, url = '') {
  const article = nextData(page).props?.pageProps?.article;
  const body = article?.contentFiltered || '';
  const heads = [...body.matchAll(/<h3[^>]*>([\s\S]*?)<\/h3>/gi)];
  const entries = [], others = [];
  heads.forEach((h, i) => {
    const m = text(h[1]).match(/^(\d{1,2})\.\s*(.+)$/);
    if (!m) return;
    const end = Math.min(...[heads[i + 1]?.index, body.indexOf('<hr', h.index + h[0].length)].filter(n => n > h.index), body.length);
    const section = body.slice(h.index + h[0].length, end), plain = text(section);
    const last = plain.match(/Last week(?:[’']s)?(?: ranking)?:\s*(No\.\s*(\d+)|Not ranked|Unranked|NR)/i);
    const stats = plain.match(/Season\s+s[a-z]*ts?:?\s*([^\n]+)/i)?.[1];
    // Player links in these articles are sometimes wrong, so faces come from ESPN by name instead.
    const entry = { rank: Number(m[1]), ...splitName(m[2]),
      stats: stats ? shortStats(stats) : '', lastWeek: last ? (last[2] ? Number(last[2]) : 0) : null };
    (entry.rank > 10 ? others : entries).push(entry);
  });
  // "The next 5" as numbered paragraphs, or "And five more (listed alphabetically): A, Team; B, Team".
  const tail = body.slice(heads.filter(h => /^\d{1,2}\./.test(text(h[1]))).at(-1)?.index ?? 0);
  let alphabetical = false;
  for (const p of tail.matchAll(/<p[^>]*>([\s\S]*?)<\/p>/gi)) {
    const line = text(p[1]);
    const numbered = line.match(/^(1[1-9]|20)\.\s*(.+)$/);
    if (numbered && !others.some(o => o.rank === Number(numbered[1]))) {
      others.push({ rank: Number(numbered[1]), ...splitName(numbered[2]) });
      continue;
    }
    const list = !others.length && line.match(/^(?:and\s+)?(?:the\s+)?(?:next|\w+\s+more|honorable mentions?)[^:]*:\s*(.+;.+)$/i);
    if (list) {
      alphabetical = /alphabetical/i.test(line);
      others.push(...list[1].split(';').map(s => ({ rank: null, ...splitName(s) })).filter(o => o.name));
    }
  }
  entries.sort((a, b) => a.rank - b.rank); others.sort((a, b) => (a.rank ?? 99) - (b.rank ?? 99));
  return { title: decode(article?.title || 'Kia MVP Ladder'), url: article?.permalink || url, date: article?.date,
    author: article?.author?.name || '', entries, others, alphabetical };
}
function movement(entry) {
  if (entry.lastWeek === null) return { cls: 'none', label: '' };
  if (!entry.lastWeek) return { cls: 'new', label: 'NEW' };
  const d = entry.lastWeek - entry.rank;
  return d > 0 ? { cls: 'up', label: `▲ ${d}` } : d < 0 ? { cls: 'down', label: `▼ ${-d}` } : { cls: 'same', label: '—' };
}
function mvpHTML({ ladder, timeZone = 'Europe/Dublin' }) {
  const date = ladder.date ? new Intl.DateTimeFormat('en-GB', { timeZone, day: 'numeric', month: 'short', year: 'numeric' }).format(new Date(ladder.date)) : '';
  const initials = name => name.split(/\s+/).map(w => w[0]).join('').slice(0, 2);
  const rows = ladder.entries.map(e => {
    const move = movement(e);
    return `<div class="row${e.rank === 1 ? ' top' : ''}"><div class="rank">${e.rank}</div><div class="move ${move.cls}">${escape(move.label)}</div>
      <div class="face">${image(e.headshot) ? `<img src="${image(e.headshot)}">` : `<span>${escape(initials(e.name))}</span>`}</div>
      <div class="who"><b>${escape(e.name)}</b><span>${image(e.logo) ? `<img src="${image(e.logo)}">` : ''}${escape(e.team)}</span></div>
      <div class="stats">${e.stats ? e.stats.split(/,\s*/).map(s => { const [n, ...l] = s.split(' '); return `<i><b>${escape(n)}</b>${escape(l.join(' '))}</i>`; }).join('') : ''}</div></div>`;
  }).join('');
  const others = ladder.others.length ? `<div class="others"><h2>${ladder.alphabetical ? 'ALSO IN THE RACE · ALPHABETICAL' : 'NEXT UP'}</h2><div class="chips">${ladder.others.map(o =>
    `<div class="chip">${o.rank ? `<em>${o.rank}</em>` : ''}${image(o.logo) ? `<img src="${image(o.logo)}">` : ''}<b>${escape(o.name)}</b></div>`).join('')}</div></div>` : '';
  return `<!doctype html><html><head><meta charset="utf-8"><style>
    *{box-sizing:border-box}body{margin:0;background:#090d13;font-family:Arial,sans-serif;color:#f3f6fa}main{width:1120px;padding:36px 42px 24px;border-top:5px solid #e8b44a;background:radial-gradient(ellipse at 100% 0%,#4a3a1666,transparent 50%),#090d13}
    header{display:flex;justify-content:space-between;align-items:flex-end;margin-bottom:22px}.eyebrow{font-size:13px;letter-spacing:3px;color:#8193a9;font-weight:700}h1{font-size:42px;margin:10px 0 6px;letter-spacing:-1px}.date{font-size:17px;color:#a5b3c5}.trophy{font-size:58px;line-height:1}
    .list{background:#111a26;border:1px solid #243448;border-radius:14px;overflow:hidden}.row{display:grid;grid-template-columns:54px 62px 62px 1fr auto;align-items:center;gap:14px;padding:10px 20px 10px 14px;border-top:1px solid #1b2836}.row:first-child{border-top:0}
    .row.top{background:linear-gradient(90deg,#e8b44a22,transparent 60%)}.rank{font-size:30px;font-weight:800;text-align:center;color:#c9d5e4;font-variant-numeric:tabular-nums}.top .rank{color:#e8b44a}
    .move{font-size:13px;font-weight:700;text-align:center;border-radius:6px;padding:4px 0}.up{color:#42deb2;background:#42deb21a}.down{color:#ff8a8a;background:#ff8a8a1a}.same{color:#71859f}.new{color:#efc778;background:#efc7781a}
    .face{width:58px;height:58px;border-radius:50%;overflow:hidden;background:#1d2a3a;display:flex;align-items:center;justify-content:center}.face img{width:100%;height:100%;object-fit:cover;object-position:top}.face span{font-weight:700;color:#8193a9;font-size:18px}
    .who b{display:block;font-size:21px}.who span{display:flex;align-items:center;gap:7px;font-size:14px;color:#9fb2c9;margin-top:5px}.who span img{width:20px;height:20px;object-fit:contain}
    .stats{display:flex;gap:8px}.stats i{font-style:normal;display:flex;flex-direction:column;align-items:center;min-width:62px;padding:6px 8px;background:#0e1620;border:1px solid #243448;border-radius:8px;font-size:10.5px;letter-spacing:1px;color:#8193a9;font-weight:700}.stats i b{font-size:19px;color:#f3f6fa;letter-spacing:0;margin-bottom:2px;font-variant-numeric:tabular-nums}
    .others{margin-top:18px}.others h2{font-size:12px;letter-spacing:2px;color:#8193a9;margin:0 0 10px}.chips{display:flex;flex-wrap:wrap;gap:10px}.chip{display:flex;align-items:center;gap:8px;padding:8px 14px;background:#111a26;border:1px solid #243448;border-radius:999px;font-size:15px}.chip em{font-style:normal;color:#8193a9;font-weight:700}.chip img{width:20px;height:20px;object-fit:contain}
    footer{margin-top:18px;padding-top:14px;border-top:1px solid #243448;display:flex;justify-content:space-between;gap:20px;color:#71859f;font-size:11px;line-height:1.6}
  </style></head><body><main><header><div><div class="eyebrow">NBA LIVE · KIA MVP LADDER</div><h1>MVP Race</h1><div class="date">${escape([date && `${date} edition`, ladder.author && `by ${ladder.author}`].filter(Boolean).join(' · '))}</div></div><div class="trophy">🏆</div></header>
  <div class="list">${rows}</div>${others}
  <footer><span>Source: NBA.com Kia MVP Ladder · updated weekly · rankings are the writer's opinion<br>Arrows show the move since last week's ladder</span><span>Season stats as of publication</span></footer></main></body></html>`;
}
function mvpPayload(png, ladder) {
  const row = /^https:\/\/www\.nba\.com\//.test(ladder.url || '') ? [new ActionRowBuilder().addComponents(
    new ButtonBuilder().setStyle(ButtonStyle.Link).setURL(ladder.url).setLabel('Read the full ladder on NBA.com'))] : [];
  return { content: '', files: [new AttachmentBuilder(png, { name: 'nba-mvp-ladder.png', description: 'Kia MVP Ladder top 10' })],
    components: row, allowedMentions: { parse: [] } };
}
module.exports = { CATEGORY, ladderEditions, parseLadder, mvpHTML, mvpPayload, movement };
