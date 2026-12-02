const { ActionRowBuilder, ButtonBuilder, ButtonStyle, AttachmentBuilder } = require('discord.js');
const AFC = 'nfl-standings-afc', NFC = 'nfl-standings-nfc', REFRESH = 'nfl-standings-refresh';
const escape = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const espnImage = url => /^https:\/\/a\.espncdn\.com\//.test(url || '') ? url : '';
// ESPN's level=3 feed: conference -> division -> teams. playoffSeed is the conference seed
// (1-4 division leaders, 5-7 wild cards); teams sort inside a division by that seed.
function parseStandings(feed) {
  const conferences = {};
  for (const conf of feed.children || []) {
    const label = `${conf.abbreviation || ''} ${conf.name || ''}`;
    const key = /\bAFC\b|American/i.test(label) ? 'afc' : /\bNFC\b|National/i.test(label) ? 'nfc' : null;
    if (!key) continue;
    const divisions = (conf.children || []).map(div => ({
      name: div.name || 'Division',
      teams: (div.standings?.entries || []).map(entry => {
        const stat = name => entry.stats?.find(s => s.name === name || s.type === name);
        const display = name => stat(name)?.displayValue ?? '—';
        return {
          name: entry.team?.displayName || entry.team?.abbreviation || 'Team', abbreviation: entry.team?.abbreviation || '',
          logo: entry.team?.logos?.[0]?.href, seed: Number(stat('playoffSeed')?.value) || 99,
          wins: display('wins'), losses: display('losses'), ties: display('ties'), pct: display('winPercent'),
          home: display('Home'), road: display('Road'), division: display('vs. Div.'), conf: display('vs. Conf.'),
          pf: display('pointsFor'), pa: display('pointsAgainst'), diff: Number(stat('differential')?.value ?? stat('pointDifferential')?.value),
          streak: display('streak'),
        };
      }).sort((a, b) => a.seed - b.seed || a.name.localeCompare(b.name)),
    })).filter(div => div.teams.length);
    if (divisions.length) conferences[key] = { name: conf.name || (key === 'afc' ? 'American Football Conference' : 'National Football Conference'), short: key.toUpperCase(), divisions };
  }
  if (!conferences.afc || !conferences.nfc) throw new Error('NFL standings are unavailable. Please try again shortly.');
  return { season: String(feed.children?.[0]?.children?.[0]?.standings?.seasonDisplayName || feed.season?.displayName || ''), conferences, asOf: new Date().toISOString() };
}
function standingsHTML({ conference, season, asOf, timeZone = 'Europe/Dublin' }) {
  const anyTies = conference.divisions.some(d => d.teams.some(t => Number(t.ties) > 0));
  const head = `<tr><th class="seedh">SEED</th><th class="teamh">TEAM</th><th>W</th><th>L</th>${anyTies ? '<th>T</th>' : ''}<th>PCT</th><th>HOME</th><th>ROAD</th><th>DIV</th><th>CONF</th><th>PF</th><th>PA</th><th>DIFF</th><th>STRK</th></tr>`;
  const blocks = conference.divisions.map(div => {
    const rows = div.teams.map(t => {
      const zone = t.seed <= 4 ? 'leader' : t.seed <= 7 ? 'wild' : 'out';
      const diff = Number.isFinite(t.diff) ? `${t.diff > 0 ? '+' : ''}${t.diff}` : '—';
      const streak = String(t.streak);
      return `<tr class="${zone}"><td class="seed">${t.seed <= 7 ? t.seed : ''}</td><td class="team"><span>${espnImage(t.logo) ? `<img src="${escape(t.logo)}">` : ''}<b>${escape(t.name)}</b></span></td><td class="strong">${escape(t.wins)}</td><td class="strong">${escape(t.losses)}</td>${anyTies ? `<td>${escape(t.ties)}</td>` : ''}<td>${escape(t.pct)}</td><td>${escape(t.home)}</td><td>${escape(t.road)}</td><td>${escape(t.division)}</td><td>${escape(t.conf)}</td><td>${escape(t.pf)}</td><td>${escape(t.pa)}</td><td class="${t.diff > 0 ? 'up' : t.diff < 0 ? 'down' : ''}">${escape(diff)}</td><td class="${/^W/.test(streak) ? 'up' : /^L/.test(streak) ? 'down' : ''}">${escape(streak)}</td></tr>`;
    }).join('');
    return `<tr class="divrow"><td colspan="${anyTies ? 14 : 13}">${escape(div.name)}</td></tr>${rows}`;
  }).join('');
  return `<!doctype html><html><head><meta charset="utf-8"><style>
    *{box-sizing:border-box}body{margin:0;background:#090d13;font-family:Arial,sans-serif;color:#f3f6fa}main{width:1120px;padding:36px 42px 24px;border-top:5px solid #d50a0a;background:radial-gradient(ellipse at 100% 0%,#3a161688,transparent 50%),#090d13}
    header{display:flex;justify-content:space-between;align-items:flex-end;margin-bottom:22px}.eyebrow{font-size:13px;letter-spacing:3px;color:#8193a9;font-weight:700}h1{font-size:42px;margin:10px 0 6px;letter-spacing:-1px}.date{font-size:17px;color:#a5b3c5}.key{display:flex;gap:16px;font-size:12px;color:#9fb2c9;letter-spacing:.5px}.key span{display:flex;align-items:center;gap:7px}.key i{width:12px;height:12px;border-radius:3px;display:inline-block}
    table{width:100%;border-collapse:collapse;background:#111a26;border:1px solid #243448;border-radius:14px;overflow:hidden;font-variant-numeric:tabular-nums}th{font-size:10.5px;letter-spacing:1.2px;color:#8193a9;font-weight:700;padding:10px 6px;text-align:center;background:#0e1620;border-bottom:1px solid #243448}td{font-size:15px;padding:7px 6px;text-align:center;border-top:1px solid #1b2836;color:#c9d5e4}
    th.teamh,td.team{text-align:left}td.seed{width:52px;font-weight:700;color:#8fa3bb;box-shadow:inset 4px 0 0 transparent}td.team{white-space:nowrap}td.team span{display:flex;align-items:center;gap:10px}td.team img{width:28px;height:28px;object-fit:contain}td.team b{font-size:16px;color:#f3f6fa}td.strong{font-weight:700;color:#fff}
    tr.divrow td{text-align:left;font-size:12px;letter-spacing:2px;font-weight:700;color:#e9eef5;background:#0c131c;padding:9px 14px;border-top:1px solid #243448}
    tr.leader td.seed{box-shadow:inset 4px 0 0 #42deb2;color:#42deb2}tr.wild td.seed{box-shadow:inset 4px 0 0 #efc778;color:#efc778}tr.out td{color:#8193a9}tr.out td.team b{color:#a9b7c8}.up{color:#42deb2!important}.down{color:#ff8a8a!important}
    footer{margin-top:18px;padding-top:14px;border-top:1px solid #243448;display:flex;justify-content:space-between;gap:20px;color:#71859f;font-size:11px;line-height:1.6}
  </style></head><body><main><header><div><div class="eyebrow">NFL LIVE · STANDINGS</div><h1>${escape(conference.name)}</h1><div class="date">${escape(season)} season</div></div><div class="key"><span><i style="background:#42deb2"></i>Division leader (1–4)</span><span><i style="background:#efc778"></i>Wild card (5–7)</span></div></header>
  <table><thead>${head}</thead><tbody>${blocks}</tbody></table>
  <footer><span>Source: ESPN · seeds use ESPN's tiebreakers · DIFF = point differential<br>Use the buttons to switch conference or refresh</span><span>Updated ${escape(new Intl.DateTimeFormat('en-GB', { timeZone, day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', timeZoneName: 'short' }).format(new Date(asOf)))}</span></footer></main></body></html>`;
}
class Standings {
  constructor({ data, renderer, timeZone = 'Europe/Dublin', now = Date.now, ttl = 3600000, limit = 100 }) {
    Object.assign(this, { data, renderer, timeZone, now, ttl, limit }); this.entries = new Map();
  }
  owns(id) { return [AFC, NFC, REFRESH].includes(id); }
  prune() {
    for (const [id, entry] of this.entries) if (entry.expires <= this.now()) this.entries.delete(id);
    while (this.entries.size > this.limit) this.entries.delete(this.entries.keys().next().value);
  }
  controls(entry) {
    return [new ActionRowBuilder().addComponents(
      new ButtonBuilder().setCustomId(AFC).setLabel('AFC').setStyle(entry.side === 'afc' ? ButtonStyle.Primary : ButtonStyle.Secondary).setDisabled(entry.side === 'afc'),
      new ButtonBuilder().setCustomId(NFC).setLabel('NFC').setStyle(entry.side === 'nfc' ? ButtonStyle.Primary : ButtonStyle.Secondary).setDisabled(entry.side === 'nfc'),
      new ButtonBuilder().setCustomId(REFRESH).setLabel('Refresh').setStyle(ButtonStyle.Secondary))];
  }
  model(entry) {
    return { type: 'standings', conference: entry.report.conferences[entry.side], season: entry.report.season, asOf: entry.report.asOf, timeZone: this.timeZone };
  }
  async show(entry) {
    const model = this.model(entry);
    await entry.message.edit({ content: '', attachments: [], embeds: [],
      files: [new AttachmentBuilder(await this.renderer.render(model), { name: 'nfl-standings.png', description: `${model.conference.short} standings` })],
      components: this.controls(entry), allowedMentions: { parse: [] } });
  }
  async open(message, side = 'afc') {
    const entry = { message, report: await this.data.standings(), side, expires: this.now() + this.ttl, queue: Promise.resolve() };
    await this.show(entry); this.entries.set(message.id, entry); this.prune();
  }
  async handle(interaction) {
    this.prune(); const entry = this.entries.get(interaction.message.id);
    if (!entry) { await interaction.reply({ content: 'These standings expired or the bot restarted. Run !nfl standings again.', flags: 64 }); return; }
    await interaction.deferUpdate();
    const task = entry.queue.then(async () => {
      if (interaction.customId === REFRESH) entry.report = await this.data.standings({ refresh: true });
      else entry.side = interaction.customId === NFC ? 'nfc' : 'afc';
      await this.show(entry);
    });
    entry.queue = task.catch(() => {});
    try { await task; }
    catch (error) { console.error('Standings:', error.message); await interaction.followUp({ content: 'Could not update the standings just now. Please try again.', flags: 64 }); }
  }
}
module.exports = { Standings, parseStandings, standingsHTML, AFC, NFC, REFRESH };
