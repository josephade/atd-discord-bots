'use strict';

// Render locally: no voter answers or private resume links leave the browser.
window.PriceReviewShare = (() => {
  const size = 12;
  let ballot, page = 0, root, canvas, pageLabel, previous, next, feedback, order;
  const node = (tag, text, className) => {
    const el = document.createElement(tag);
    if (text) el.textContent = text;
    if (className) el.className = className;
    return el;
  };
  function setup() {
    root = node('section', '', 'playbook-share');
    root.hidden = true;
    const heading = node('div', '', 'playbook-share-heading');
    const intro = node('div');
    intro.append(node('p', 'YOUR CALL. YOUR PRICES.', 'eyebrow'), node('h2', 'Your price playbook'),
      node('p', 'Made to share. Save a card or screenshot it.', 'fine'));
    order = node('select'); order.setAttribute('aria-label', 'Order players on share cards');
    for (const [value, label] of [['highest', 'Highest price first'], ['name', 'Player name A–Z'], ['original', 'Ballot order']]) {
      const option = node('option', label); option.value = value; order.append(option);
    }
    order.onchange = () => { page = 0; draw(); };
    heading.append(intro, order);
    canvas = node('canvas'); canvas.width = 900; canvas.height = 1380;
    canvas.setAttribute('role', 'img');
    const navigation = node('div', '', 'playbook-navigation');
    previous = node('button', '← Previous', 'secondary'); previous.type = 'button';
    next = node('button', 'Next →', 'secondary'); next.type = 'button';
    previous.onclick = () => { page--; draw(); }; next.onclick = () => { page++; draw(); };
    pageLabel = node('span'); pageLabel.setAttribute('aria-live', 'polite');
    navigation.append(previous, pageLabel, next);
    const actions = node('div', '', 'playbook-downloads');
    const download = node('button', 'Save card as PNG ↓', 'primary'); download.type = 'button';
    download.onclick = () => {
      const link = node('a'); link.href = canvas.toDataURL('image/png');
      link.download = `TFM-price-playbook-${page + 1}.png`; link.click();
      feedback.textContent = 'Image ready. On mobile, check Downloads or use Share card to save it to Photos.';
    };
    const share = node('button', 'Share card ↗', 'secondary'); share.type = 'button';
    share.hidden = !navigator.canShare;
    share.onclick = async () => {
      const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
      const file = new File([blob], `TFM-price-playbook-${page + 1}.png`, {type: 'image/png'});
      if (!navigator.canShare({files: [file]})) { download.click(); return; }
      try { await navigator.share({files: [file], title: 'My TFM price playbook'}); }
      catch (err) { if (err.name !== 'AbortError') feedback.textContent = 'Sharing is unavailable here. Use Save card as PNG instead.'; }
    };
    actions.append(download, share);
    feedback = node('p', '', 'fine'); feedback.setAttribute('role', 'status');
    root.append(heading, canvas, navigation, actions, feedback);
    document.getElementById('review-report-metrics').after(root);
  }
  function draw() {
    const players = ballot.players.filter(p => p.choice !== null);
    if (order.value === 'highest') players.sort((a,b) => b.choice-a.choice || a.name.localeCompare(b.name));
    if (order.value === 'name') players.sort((a,b) => a.name.localeCompare(b.name));
    const pages = Math.max(1, Math.ceil(players.length / size));
    page = Math.max(0, Math.min(page, pages - 1));
    previous.disabled = page === 0; next.disabled = page === pages - 1;
    pageLabel.textContent = `Card ${page + 1} of ${pages}`;
    const slice = players.slice(page * size, (page + 1) * size);
    canvas.setAttribute('aria-label', `${ballot.username || 'Your'} price playbook, card ${page + 1} of ${pages}. ${slice.map(p=>`${p.name}: $${p.choice}`).join('; ')}. Full editable answers below.`);
    const ctx = canvas.getContext('2d');
    const text = (value, x, y, font = '24px', color = '#eaf0fa', align = 'left') => {
      ctx.font = `${font} system-ui, sans-serif`; ctx.fillStyle = color; ctx.textAlign = align; ctx.fillText(value, x, y);
    };
    const fit = (value, x, y, maxWidth, font, color) => {
      ctx.font = `${font} system-ui, sans-serif`;
      let displayed = value;
      while (ctx.measureText(displayed).width > maxWidth && displayed.length) displayed = displayed.slice(0,-1);
      if (displayed !== value) displayed = displayed.trimEnd().slice(0,-1)+'…';
      text(displayed, x, y, font, color);
    };
    const box = (x,y,w,h,color,radius=14) => {
      ctx.fillStyle=color; ctx.beginPath(); ctx.roundRect(x,y,w,h,radius);ctx.fill();
    };
    ctx.fillStyle='#0b1320';ctx.fillRect(0,0,900,1380);
    const gradient=ctx.createLinearGradient(0,0,900,360);
    gradient.addColorStop(0,'#183e49');gradient.addColorStop(1,'#132031');
    ctx.fillStyle=gradient;ctx.fillRect(0,0,900,350);
    ctx.strokeStyle='#5ce2ce';ctx.lineWidth=5;ctx.beginPath();ctx.moveTo(40,0);ctx.lineTo(860,0);ctx.stroke();
    text('TFM  /  COMMUNITY PRICE REVIEW',44,58,'700 21px','#8de8da');
    text(`CARD ${String(page+1).padStart(2,'0')} / ${String(pages).padStart(2,'0')}`,856,58,'600 18px','#a8b9ca','right');
    text('MY PRICE PLAYBOOK.',44,137,'900 58px');
    fit(ballot.username || 'Community GM',44,192,810,'600 30px','#a6b9ca');
    const prices=players.map(p=>p.choice);
    [['REVIEWED',`${ballot.answered} / ${ballot.total}`],['HIGHEST',prices.length?`$${Math.max(...prices)}`:'—'],['LOWEST',prices.length?`$${Math.min(...prices)}`:'—']].forEach(([label,value],i)=>{
      box(44+i*276,227,260,94,'#0c1a27');text(label,62+i*276,255,'700 15px','#99b1c2');text(value,62+i*276,298,'800 35px',i?'#8de8da':'#ffffff');
    });
    text(order.options[order.selectedIndex].text.toUpperCase(),44,385,'700 17px','#97adbf');
    text('MY PRICE',856,385,'700 17px','#97adbf','right');
    slice.forEach((p,i)=>{
      const y=404+i*72;
      box(36,y,828,64,i%2?'#101e2e':'#162637',9);
      text(String(page*size+i+1).padStart(2,'0'),52,y+37,'600 20px','#7c95aa');
      fit(p.name,104,y+28,590,'700 26px','#edf4fc');
      text(`OPTIONS  ${p.prices.map(v=>'$'+v).join('  /  ')}`,104,y+51,'500 15px','#8fa8bd');
      box(754,y+10,92,44,'#1a4847',10);text('$'+p.choice,800,y+40,'800 27px','#9af0da','center');
    });
    if (!slice.length) text('Your saved prices will appear here.',44,480,'25px','#a6b9ca');
    ctx.strokeStyle='#294051';ctx.lineWidth=1;ctx.beginPath();ctx.moveTo(44,1297);ctx.lineTo(856,1297);ctx.stroke();
    text('PERSONAL PICKS · NOT COMMUNITY RESULTS',44,1331,'600 16px','#8ba4b8');
    text('TFM ADP',856,1331,'800 20px','#8de8da','right');
    text('tfm-adp-pricing.fly.dev',44,1357,'16px','#8ba4b8');
    feedback.textContent = `${slice.length} players on this card. ${players.length} saved prices across ${pages} ${pages===1?'card':'cards'}.`;
  }
  return {render(data) {
    if (!root) setup();
    root.hidden = data.mode !== 'confirm';
    if (root.hidden) return;
    if (!ballot || ballot.username !== data.username) page = 0;
    ballot = data; draw();
  }};
})();
