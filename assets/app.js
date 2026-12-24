/* Avalanche L1s front end. No framework; uPlot for time series, SVG and HTML for the rest.
   Every number comes from data/*.json. Chain names are untrusted text and always pass through esc(). */
(function () {
  'use strict';
  const D = {}, charts = new Map();
  const S = { range: 365, grain: 'd', cur: 'avax' };
  const Q = new URLSearchParams(location.search);
  const EAGER = Q.get('render') === 'all';      // test mode: draw everything at once
  const $ = (s, r = document) => r.querySelector(s);
  const DAY = 86400;

  // ---------------------------------------------------------------- format
  const cmp = new Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 2 });
  const int = new Intl.NumberFormat('en', { maximumFractionDigits: 0 });
  const NA = 'n/a';
  const bad = v => v == null || !isFinite(v);
  const num = v => bad(v) ? NA : v === 0 ? '0' : Math.abs(v) < 1 ? v.toPrecision(2) : Math.abs(v) < 100 ? String(Math.round(v * 10) / 10) : Math.abs(v) < 10000 ? int.format(v) : cmp.format(v);
  const pct = (p, d = 0) => bad(p) ? NA : (p > 0 ? '+' : '') + p.toFixed(d) + '%';
  const fmt = (v, u) => u === 'usd' ? '$' + num(v) : u === 'avax' ? num(v) + ' AVAX' : num(v);
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const tsOf = d => Date.UTC(+d.slice(0, 4), +d.slice(5, 7) - 1, +d.slice(8, 10)) / 1000;
  const dOf = ts => new Date(ts * 1000).toISOString().slice(0, 10);
  const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  const chg = p => bad(p) ? `<span>${NA}</span>` : `<span class="${p >= 0.05 ? 'up' : p <= -0.05 ? 'down' : ''}">${pct(p, Math.abs(p) < 10 ? 1 : 0)}</span>`;
  const kind = r => r.state === 'active' ? (r.senders_min >= D.summary.threshold ? 'users' : r.senders30 == null || r.senders30 >= D.summary.threshold ? 'maybe' : 'tx') : r.state;
  const label = r => r.state === 'active' && r.senders30 == null ? 'Senders not read' : { users: 'Active', maybe: 'Not confirmed', tx: 'Low activity', zero: 'Confirmed zero', nodata: 'No public data' }[kind(r)];
  const partial = r => r.senders_from_hub ? '<small title="Builder Hub count, can be broader than transaction senders">Hub count</small>' : r.state === 'active' && r.senders30 != null && r.senders_days < 30 ? `<small>${r.senders_days} of 30 days</small>` : '';

  // ---------------------------------------------------------------- time series
  // agg: how days become ISO weeks. sum for flows, mean for daily distinct counts.
  const SPECS = {
    tx: { file: 'activity', title: 'Transactions', unit: 'count', series: [{ k: 'l1_all', label: 'All L1s with public data', color: '--s1', agg: 'sum' }, { k: 'l1_long', label: 'L1s with full history', color: '--s3', agg: 'sum' }, { k: 'cchain', label: 'C-Chain', color: '--s2', agg: 'sum' }, { k: 'gunz', label: 'GUNZ (legacy subnet)', color: '--s9', agg: 'sum' }],
      def: 'Transactions in blocks per UTC day, successful and failed. "All L1s with public data" starts on the first day for which every large L1 could be read.', notes: () => `"L1s with full history" holds the ${D.summary.coverage.long_history} of ${D.summary.coverage.public_l1s} L1s whose every day since 2024-12-16 was read, so its level is lower than the full total. Chains that stopped before today and have no public source are missing from the past.`, src: 'Builder Hub, Routescan and blocks read from each public RPC' },
    senders: { file: 'activity', title: 'Daily senders, summed over chains', unit: 'count', series: [{ k: 'l1_senders', label: 'L1s, summed', color: '--s1', agg: 'mean' }, { k: 'c_senders', label: 'C-Chain', color: '--s2', agg: 'mean' }],
      def: 'Distinct addresses that sent a transaction on each chain that day, added over L1s.', notes: () => 'Not unique across chains: an address that sends on two L1s counts twice. Addresses are not people. Weekly view is the average day.' + (D.summary.coverage.senders_left_out.length ? ` ${esc(D.summary.coverage.senders_left_out.join(' and '))} is left out until enough of its days have been read.` : ''), src: 'Blocks read from each public RPC; Builder Hub for Dexalot and the C-Chain' },
    fees_l1: { file: 'fees', title: 'L1 validator fees', unit: 'cur', endKey: 'l1_last', bars: true, series: [{ k: 'l1', usd: 'l1_usd', label: 'L1 validator fees', color: '--s1', agg: 'sum' }],
      def: 'AVAX charged to L1 validators by the P-Chain. The fee is burned.', notes: () => 'Single source. This feed runs about a month late and its newest day is partial, so that day is left out. USD uses the AVAX close of the same day.', src: 'Builder Hub primary network feed' },
    fees_c: { file: 'fees', title: 'C-Chain fees, for comparison', unit: 'cur', bars: true, series: [{ k: 'c', usd: 'c_usd', label: 'C-Chain fees', color: '--s2', agg: 'sum' }],
      def: 'Transaction fees paid on the C-Chain. All of it is burned.', notes: () => 'The scale is different from the L1 chart beside it.', src: 'Builder Hub, checked daily against Routescan' },
    icm: { file: 'icm', title: 'ICM messages on the C-Chain', unit: 'count', series: [{ k: 'in', label: 'Received', color: '--s1', agg: 'sum' }, { k: 'out', label: 'Sent', color: '--s2', agg: 'sum' }],
      def: 'Interchain messages delivered to and sent from the C-Chain.', notes: () => 'L1 to L1 messages are not included. When Builder Hub returns no value for a day, the day is counted from the contract logs.', src: 'Builder Hub, checked against Teleporter contract logs' },
    ops: { file: 'validators', path: 'ops', title: 'Top-ups and disabled validators', unit: 'count', fixed: true, series: [{ k: 'topUp', label: 'Balance top-ups', color: '--s1', agg: 'sum' }, { k: 'disable', label: 'Validators disabled', color: '--s2', agg: 'sum' }],
      def: 'P-Chain operations on L1 validators per UTC day, whole network.', notes: () => `The source keeps about 30 days. This site stores each day, so the history grows from ${D.validators.ops.dates[0]}.`, src: 'Builder Hub P-Chain feed' },
  };
  const unitOf = spec => spec.unit === 'cur' ? S.cur : spec.unit;
  const col = (b, k) => { if (!Array.isArray(b[k])) throw new Error('missing column ' + k); return b[k]; };

  function frame(spec) {
    const b = spec.path ? D[spec.file][spec.path] : D[spec.file], dates = col(b, 'dates');
    let n = dates.length;
    if (spec.endKey) n = dates.indexOf(D[spec.file][spec.endKey]) + 1;
    let ys = spec.series.map(s => col(b, S.cur === 'usd' && s.usd ? s.usd : s.k).slice(0, n)), x = dates.slice(0, n);
    if (S.grain === 'w' && !spec.fixed) {
      const wk = [], at = [];
      x.forEach((d, i) => { if (new Date(tsOf(d) * 1000).getUTCDay() === 1 && i + 7 <= n) { wk.push(d); at.push(i); } });
      ys = ys.map((y, j) => at.map(i => { const w = y.slice(i, i + 7); if (w.some(v => v == null)) return null; const t = w.reduce((a, v) => a + v, 0); return spec.series[j].agg === 'mean' ? t / 7 : t; }));
      x = wk;
    }
    if (S.range && !spec.fixed && x.length) {
      const from = tsOf(dates[n - 1]) - (S.range - 1) * DAY, i = x.findIndex(d => tsOf(d) >= from);
      x = i < 0 ? [] : x.slice(i); ys = ys.map(y => i < 0 ? [] : y.slice(i));
    }
    return { x, ys };
  }

  function card(id) {
    const s = SPECS[id], el = document.createElement('article');
    el.className = 'card'; el.id = 'c-' + id;
    el.innerHTML = `<h3>${s.title}</h3><div class="unit"></div><div class="latest"></div><div class="plot" role="img" aria-label="${s.title}"></div>
      <div class="tools"><details><summary>Method</summary><p><b>Definition.</b> ${s.def}</p><p><b>Source.</b> ${s.src}.</p><p class="nt"></p></details><button class="csv" type="button">CSV</button></div>`;
    $('.csv', el).addEventListener('click', () => { const f = frame(s); download(id, ['date_utc', ...s.series.map(q => q.label)], f.x.map((d, i) => [d, ...f.ys.map(y => y[i])])); });
    charts.set(id, { spec: s, card: el, plot: $('.plot', el) });
    return el;
  }

  function draw(id) {
    const r = charts.get(id), s = r.spec, f = frame(s), u = unitOf(s), muted = css('--muted'), grid = css('--grid');
    if (r.u) { r.u.destroy(); r.u = null; }
    r.plot.innerHTML = '';
    $('.nt', r.card).innerHTML = '<b>Notes.</b> ' + s.notes();
    const weekly = S.grain === 'w' && !s.fixed;
    $('.unit', r.card).textContent = `${{ count: 'Count', avax: 'AVAX', usd: 'USD' }[u]} per ${weekly ? 'week' : 'day'}` + (s.endKey ? `, through ${D[s.file][s.endKey]}` : '') + (s.fixed ? ', last 30 days' : '');
    r.card.dataset.drawn = '1';
    if (!f.x.length) { r.plot.innerHTML = '<p class="note">No complete week in this range</p>'; $('.latest', r.card).textContent = ''; return; }
    const last = f.x.length - 1;
    const show = j => { $('.latest', r.card).innerHTML = s.series.map((q, i) => `<span><i style="background:${css(q.color)}"></i><b>${fmt(f.ys[i][j], u)}</b>${q.label}</span>`).join('') + `<span>${weekly ? 'week of ' : ''}${f.x[j]}</span>`; };
    show(last);
    const bars = uPlot.paths.bars({ size: [0.8, 24], radius: 0.15 });
    const span = tsOf(f.x[last]) - tsOf(f.x[0]);
    const xv = (_, v) => v.map(t => { const d = new Date(t * 1000); return d.toLocaleDateString('en', span > 200 * DAY ? { month: 'short', year: '2-digit', timeZone: 'UTC' } : { month: 'short', day: 'numeric', timeZone: 'UTC' }); });
    r.u = new uPlot({
      width: r.plot.clientWidth || 560, height: innerWidth < 560 ? 210 : 240, tzDate: t => uPlot.tzDate(new Date(t * 1000), 'Etc/UTC'),
      scales: { x: { time: true }, y: { range: (_, a, b) => [0, b > 0 ? b * 1.05 : 1] } },
      axes: [{ stroke: muted, grid: { show: false }, ticks: { stroke: grid }, size: 32, space: 64, values: xv }, { stroke: muted, grid: { stroke: grid, width: 1 }, ticks: { show: false }, size: 52, values: (_, v) => v.map(num) }],
      series: [{ label: 'Date (UTC)', value: (_, v) => v == null ? '' : (weekly ? 'Week of ' : '') + dOf(v) }, ...s.series.map(q => {
        const c = css(q.color);
        return { label: q.label, stroke: c, width: s.bars ? 0 : 2, fill: s.bars ? c : undefined, paths: s.bars ? bars : undefined, points: { show: false }, value: (_, v) => v == null ? '' : fmt(v, u) };
      })],
      cursor: { drag: { x: false, y: false }, points: { size: 8 } }, legend: { show: false },
      hooks: { setCursor: [c => show(c.cursor.idx == null ? last : c.cursor.idx)] },
    }, [f.x.map(tsOf), ...f.ys], r.plot);
    r.plot.setAttribute('aria-label', `${s.title}, ${f.x[0]} to ${f.x[last]}. Latest: ` + s.series.map((q, i) => `${q.label} ${fmt(f.ys[i][last], u)}`).join(', '));
  }

  // ---------------------------------------------------------------- safe drawing: one failing block never stops the rest
  function guard(id, fn) {
    try { fn(); } catch (e) {
      console.error('block ' + id + ':', e);
      const c = document.getElementById('c-' + id);
      if (c) { c.dataset.drawn = '0'; c.insertAdjacentHTML('beforeend', '<p class="err chart-error">This block could not be drawn. The others are not affected.</p>'); }
    }
  }
  const queue = [];
  let busy = false;
  function pump() {
    if (!queue.length) { busy = false; return; }
    busy = true;
    const id = queue.shift();
    guard(id, () => draw(id));
    setTimeout(pump, 0);
  }
  const enqueue = id => { if (!queue.includes(id)) queue.push(id); if (!busy) pump(); };
  const redraw = () => { for (const [id, r] of charts) if (r.seen) enqueue(id); };
  const io = 'IntersectionObserver' in window && !EAGER ? new IntersectionObserver(es => es.forEach(e => {
    if (!e.isIntersecting) return;
    io.unobserve(e.target); start(e.target.id.slice(2));
  }), { rootMargin: '300px 0px' }) : null;
  function start(id) { const r = charts.get(id); load(r.spec.file).then(() => { r.seen = true; enqueue(id); }).catch(e => guard(id, () => { throw e; })); }
  const jobs = {};
  const load = n => jobs[n] || (jobs[n] = fetch(`data/${n}.json`, { cache: 'no-cache' }).then(r => { if (!r.ok) throw new Error(n + '.json: HTTP ' + r.status); return r.json(); }).then(j => (D[n] = j)));

  function download(name, head, rows) {
    const q = v => { v = v == null ? '' : String(v); if (/^[=+@\t]|^-\D/.test(v)) v = "'" + v; return /[",\n]/.test(v) ? '"' + v.replace(/"/g, '""') + '"' : v; };
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([[head, ...rows].map(r => r.map(q).join(',')).join('\n')], { type: 'text/csv' }));
    a.download = `avalanche-l1s-${name}.csv`; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }

  // ---------------------------------------------------------------- tooltip for HTML and SVG marks
  const tip = $('#tip');
  document.addEventListener('pointermove', e => {
    const m = e.target.closest && e.target.closest('[data-tip]');
    if (!m) { tip.hidden = true; return; }
    const [h, ...rest] = m.dataset.tip.split('|');
    tip.innerHTML = `<b>${esc(h)}</b>${rest.map(esc).join('<br>')}`; tip.hidden = false;
    const w = tip.offsetWidth, x = Math.min(e.clientX + 14, innerWidth - w - 8);
    tip.style.left = Math.max(8, x) + 'px'; tip.style.top = (e.clientY + 18 + tip.offsetHeight > innerHeight ? e.clientY - tip.offsetHeight - 12 : e.clientY + 18) + 'px';
  });

  // ---------------------------------------------------------------- blocks
  const done = id => { document.getElementById('c-' + id).dataset.drawn = '1'; };

  function hero() {
    const s = D.summary, f = s.funnel, w = v => (v / f.l1s * 100).toFixed(3) + '%';
    $('#answer').innerHTML = `${int.format(f.l1s)} L1s launched. At least ${f.with_tx} processed a transaction in the last 30 days, and <b>at least ${f.with_users} had ${s.threshold} or more senders a day</b>.`;
    const gap = `<i class="hatch" style="width:${w(f.no_data)}" data-tip="No public data|${f.no_data} L1s with validators but no public source. They may be in use."></i>`;
    const steps = [[f.l1s, 'L1s launched (converted on the P-Chain)', `<i style="width:100%;background:var(--s9)"></i>`],
      [f.with_validators, 'With at least one active validator', `<i style="width:${w(f.with_validators)};background:var(--s9)"></i>`],
      [f.with_tx, 'With transactions, at least', `<i style="width:${w(f.with_tx)};background:var(--soft)"></i>${gap}`],
      [f.with_users, `With ${s.threshold}+ senders a day, at least`, `<i style="width:${w(f.with_users)};background:var(--s1)"></i>${f.unconfirmed ? `<i class="maybe" style="width:${w(f.unconfirmed)}" data-tip="Not confirmed|${f.unconfirmed} L1s"></i>` : ''}${gap}`]];
    $('#funnel').innerHTML = steps.map(([n, t, b]) => `<div class="step"><span class="n">${int.format(n)}</span><span class="t">${t}</span><div class="bar">${b}</div></div>`).join('');
    const z = f.sensitivity, mb = D.chains.rows.filter(r => !r.legacy && r.validators > 0 && kind(r) === 'maybe').map(r => esc(r.name));
    $('#funnel-note').innerHTML = `Striped: ${f.no_data} L1s with validators but no public data. ${f.confirmed_zero} L1s have a confirmed zero. ${mb.length ? `Outlined: ${mb.join(', ')} may reach ${s.threshold} senders, but not enough of their blocks have been read to confirm it. ` : ''}With a threshold of 50 senders the last step would be at least ${z['50']}, with 1,000 at least ${z['1000']}.`;
    const l1 = D.chains.rows.filter(r => !r.legacy && r.validators > 0), order = ['users', 'maybe', 'tx', 'zero', 'nodata'];
    l1.sort((a, b) => order.indexOf(kind(a)) - order.indexOf(kind(b)) || (b.tx30 || 0) - (a.tx30 || 0));
    const cells = l1.map(r => `<i class="${kind(r)}" data-tip="${esc(r.name)}|${r.state === 'nodata' ? 'No public data' : r.state === 'zero' ? 'Confirmed zero transactions' : `${num(r.tx30)} transactions, ${num(r.senders30)} senders a day`}"></i>`);
    const rest = f.l1s - l1.length;
    $('#field').innerHTML = cells.join('') + '<i data-tip="No active validator"></i>'.repeat(rest);
    $('#field').setAttribute('aria-label', `${f.l1s} L1s: ${f.with_users} with ${s.threshold} or more daily senders, ${f.unconfirmed} not confirmed, ${f.with_tx - f.with_users - f.unconfirmed} with fewer, ${f.confirmed_zero} confirmed zero, ${f.no_data} without public data, ${rest} without an active validator`);
    $('#field-key').innerHTML = [['users', `${s.threshold}+ senders a day`, f.with_users], ...(f.unconfirmed ? [['maybe', `May reach ${s.threshold}, not confirmed`, f.unconfirmed]] : []), ['tx', 'Fewer senders', f.with_tx - f.with_users - f.unconfirmed], ['zero', 'Confirmed zero', f.confirmed_zero], ['nodata', 'No public data', f.no_data], ['', 'No active validator', rest]].map(([c, t, n]) => `<span class="st ${c}">${t}: ${n}</span>`).join('');
    $('#findings').innerHTML = s.findings.map(t => `<li>${esc(t)}</li>`).join('');
    $('#through').textContent = s.end;
    done('funnel');
  }

  function kpis() {
    const s = D.summary, k = s.kpis, a = k.active, t = k.l1_tx, v = k.validators, f = k.fees;
    const diff = (now, was) => bad(was) || bad(now) ? NA : now === was ? 'no change' : `${now > was ? '+' : ''}${now - was}`;
    const out = s.coverage.senders_left_out.join(' and ');
    const two = (x, y) => `<span class="sub">30D ${chg(x)}, 7D ${chg(y)}</span>`;
    const hist = v.d30 != null ? `30D ${diff(v.value, v.value - v.d30)}, 7D ${diff(v.value, v.value - v.d7)}` : v.d7 != null ? `7D ${diff(v.value, v.value - v.d7)}, history since ${v.since}` : `Daily history starts ${v.since}`;
    $('#kpis').innerHTML = [
      [`L1s with ${s.threshold}+ senders a day`, a.value == null ? `${s.funnel.with_users}+` : a.value, `<span class="sub">30D ${diff(a.value, a.ago30)}, 7D ${diff(a.value, a.ago7)}</span>${a.value == null ? `<span class="sub">A minimum: ${s.funnel.unconfirmed ? `${s.funnel.unconfirmed} more not confirmed` : 'some days are not read'}</span>` : ''}`],
      ['L1 transactions, last 30 days', num(t.tx30), two(t.change30, t.change7) + `<span class="sub">C-Chain: ${num(k.c.tx30)}</span>`],
      ['Daily senders summed over L1s, not unique', num(k.senders.avg30), two(k.senders.change30, k.senders.change7) + `<span class="sub">C-Chain: ${num(k.c.senders30)}${out ? `. Without ${esc(out)}` : ''}</span>`],
      ['Active L1 validators', int.format(v.value), `<span class="sub">${hist}</span>`],
      ['L1 validator fees a day, at the current price', fmt(f.rate_day, 'avax'), `<span class="sub">About ${fmt(f.rate_day_usd, 'usd')}, ${f.share_pct.toFixed(1)}% of C-Chain burn</span><span class="sub">To ${f.l1_through}: ${two(f.l1_change30, f.l1_change7).replace(/<\/?span class="sub">|<\/span>$/g, '')}</span>`],
    ].map(([h, n, x]) => `<div class="kpi"><h2>${h}</h2><div class="v">${n}</div>${x}</div>`).join('');
  }

  // Leaderboard
  const T = { key: 'tx30', dir: -1, all: false };
  const COLS = [['name', 'Chain', 'l'], ['tx30', 'Transactions, 30D'], ['tx30_change', '30D change'], ['senders30', 'Daily senders'], ['tx_per_sender', 'Tx per sender'], ['validators', 'Validators'], ['category', 'Category', 'l'], ['state', 'State', 'l'], ['second_diff', 'Second source', 'l']];
  function boardRows() {
    const q = $('#q').value.trim().toLowerCase(), c = $('#cat').value, st = $('#state').value;
    const rs = D.chains.rows.filter(r => (!q || r.name.toLowerCase().includes(q)) && (!c || r.category === c) && (!st || r.state === st));
    const k = T.key, val = r => k === 'state' ? ['users', 'maybe', 'tx', 'zero', 'nodata'].indexOf(kind(r)) : r[k];
    return rs.sort((a, b) => { const x = val(a), y = val(b); if (x == null || y == null) return x == null && y == null ? a.name.localeCompare(b.name) : x == null ? 1 : -1; return (typeof x === 'string' ? x.localeCompare(y) : x - y) * T.dir || a.name.localeCompare(b.name); });
  }
  function board() {
    const rs = boardRows(), n = T.all ? rs.length : 15;
    $('#board').innerHTML = `<thead><tr>${COLS.map(([k, t, l]) => `<th scope="col" class="${l || ''}"${T.key === k ? ` aria-sort="${T.dir > 0 ? 'ascending' : 'descending'}"` : ''}><button type="button" data-k="${k}">${t}</button></th>`).join('')}</tr></thead><tbody>` +
      (rs.slice(0, n).map(r => `<tr><td>${esc(r.name)}${r.legacy ? '<small>Legacy subnet, not in L1 totals</small>' : ''}</td><td>${num(r.tx30)}</td><td>${chg(r.tx30_change)}</td><td>${partial(r)}${num(r.senders30)}</td><td>${num(r.tx_per_sender)}</td><td>${r.validators}</td><td class="l">${esc(r.category)}</td><td class="l"><span class="st ${kind(r)}">${label(r)}</span></td><td class="l">${r.state !== 'active' ? '' : r.second_source ? `<span title="${esc(r.second_source)} compared">${esc(r.second_source.split(',')[0])}, ${r.second_diff.toFixed(2)}%</span>` : 'Single source'}</td></tr>`).join('') || '<tr><td colspan="9">No chain matches these filters</td></tr>') + '</tbody>';
    const m = $('#more'); m.hidden = rs.length <= 15; m.textContent = T.all ? 'Show the first 15' : `Show all ${rs.length} chains`;
    done('board');
  }
  function boardInit() {
    const cats = [...new Set(D.chains.rows.map(r => r.category))].sort();
    $('#cat').innerHTML = '<option value="">All</option>' + cats.map(c => `<option>${esc(c)}</option>`).join('');
    ['q', 'cat', 'state'].forEach(i => $('#' + i).addEventListener('input', board));
    $('#board').addEventListener('click', e => { const b = e.target.closest('button[data-k]'); if (!b) return; const k = b.dataset.k; T.dir = T.key === k ? -T.dir : ['name', 'category', 'state', 'second_diff'].includes(k) ? 1 : -1; T.key = k; board(); $(`#board button[data-k="${k}"]`).focus(); });
    $('#more').addEventListener('click', () => { T.all = !T.all; board(); });
    $('[data-csv=board]').addEventListener('click', () => download('table', ['chain', 'chain_id', 'legacy_subnet', 'transactions_30d', 'change_30d_pct', 'avg_daily_senders', 'tx_per_sender', 'validators', 'category', 'state', 'second_source', 'difference_pct'], boardRows().map(r => [r.name, r.id, r.legacy, r.tx30, r.tx30_change, r.senders30, r.tx_per_sender, r.validators, r.category, label(r), r.second_source, r.second_diff])));
    board();
  }

  function conc() {
    const c = D.summary.concentration, out = D.summary.coverage.senders_left_out, pick = [];
    const l1 = D.chains.rows.filter(r => !r.legacy && r.tx30).map(r => out.includes(r.name) ? { ...r, senders30: null } : r);
    const by = k => [...l1].sort((a, b) => (b[k] || 0) - (a[k] || 0));
    [...by('tx30').slice(0, 5), ...by('senders30').slice(0, 5)].forEach(r => { if (!pick.includes(r.name) && pick.length < 8) pick.push(r.name); });
    const colour = n => `var(--s${pick.indexOf(n) + 1})`;
    const bar = (k, title, x, prev) => {
      const tot = l1.reduce((a, r) => a + (r[k] || 0), 0), top = by(k).slice(0, 5).filter(r => r[k] && pick.includes(r.name)), rest = tot - top.reduce((a, r) => a + r[k], 0);
      const seg = (n, v, bg) => `<i style="width:${v / tot * 100}%;background:${bg}" data-tip="${esc(n)}|${(v / tot * 100).toFixed(1)}%"></i>`;
      return `<div class="conc"><div class="row"><b>${title}</b><span>Top 1: ${num(x.top1)}%, top 3: ${num(x.top3)}%, top 5: ${num(x.top5)}%${prev ? `. 30 days earlier: ${num(prev.top1)}%, ${num(prev.top3)}%, ${num(prev.top5)}%` : ''}</span></div>
        <div class="bar">${top.map(r => seg(r.name, r[k], colour(r.name))).join('')}${rest > 0 ? seg('All other L1s', rest, 'var(--s9)') : ''}</div>
        <div class="key">${top.map(r => `<span><i style="background:${colour(r.name)}"></i>${esc(r.name)} ${(r[k] / tot * 100).toFixed(1)}%</span>`).join('')}<span><i style="background:var(--s9)"></i>Others ${(rest / tot * 100).toFixed(1)}%</span></div></div>`;
    };
    $('#conc').innerHTML = bar('tx30', 'Transactions', c.tx, c.tx_prev) + bar('senders30', `Daily senders, summed${out.length ? `, without ${esc(out.join(' and '))}` : ''}`, c.senders);
    done('conc');
  }

  function scatter() {
    const box = $('#scatter'), W = Math.max(320, box.clientWidth || 1000), small = W < 640, H = small ? 340 : 400, L = 52, R = 24, T0 = 16, B = 44;
    const pts = D.chains.rows.filter(r => r.senders30 > 0 && r.tx_per_sender > 0), lg = Math.log10;
    const ext = k => { const v = pts.map(r => lg(r[k])); return [Math.floor(Math.min(...v)), Math.ceil(Math.max(...v))]; };
    const [x0, x1] = ext('senders30'), [y0, y1] = ext('tx_per_sender');
    const X = v => L + (lg(v) - x0) / (x1 - x0) * (W - L - R), Y = v => H - B - (lg(v) - y0) / (y1 - y0) * (H - T0 - B);
    let g = '';
    for (let i = x0; i <= x1; i++) g += `<text x="${X(10 ** i)}" y="${H - B + 20}" text-anchor="middle">${num(10 ** i)}</text>`;
    for (let i = y0; i <= y1; i++) g += `<line x1="${L}" x2="${W - R}" y1="${Y(10 ** i)}" y2="${Y(10 ** i)}" stroke="var(--grid)"/><text x="${L - 8}" y="${Y(10 ** i) + 4}" text-anchor="end">${num(10 ** i)}</text>`;
    const t = D.summary.threshold;
    g += `<line x1="${X(t)}" x2="${X(t)}" y1="${T0}" y2="${H - B}" stroke="var(--muted)" stroke-dasharray="4 4"/><text x="${X(t) + 6}" y="${T0 + 8}">${t} senders</text>`;
    const placed = [], big = [...pts].sort((a, b) => b.tx30 - a.tx30);
    const hit = q => placed.some(p => q[0] < p[2] && q[2] > p[0] && q[1] < p[3] && q[3] > p[1]);
    pts.forEach(r => placed.push([X(r.senders30) - 5, Y(r.tx_per_sender) - 5, X(r.senders30) + 5, Y(r.tx_per_sender) + 5]));
    placed.push([X(t), T0 - 4, X(t) + 84, T0 + 12]);
    big.slice(0, small ? 7 : 16).forEach(r => {
      const x = X(r.senders30), y = Y(r.tx_per_sender), w = r.name.length * 6.8;
      const opt = [[x + 9, y + 4, 'start', [x + 7, y - 7, x + 9 + w, y + 8]], [x - 9, y + 4, 'end', [x - 9 - w, y - 7, x - 7, y + 8]], [x, y - 10, 'middle', [x - w / 2, y - 22, x + w / 2, y - 7]], [x, y + 19, 'middle', [x - w / 2, y + 7, x + w / 2, y + 22]]].find(o => o[3][0] > L && o[3][2] < W && o[3][1] > 0 && !hit(o[3]));
      if (opt) { placed.push(opt[3]); g += `<text class="lb" x="${opt[0]}" y="${opt[1]}" text-anchor="${opt[2]}">${esc(r.name)}</text>`; }
    });
    g += pts.map(r => `<circle class="dot" cx="${X(r.senders30)}" cy="${Y(r.tx_per_sender)}" r="5" fill="${r.legacy ? 'var(--s9)' : 'var(--s1)'}" stroke="var(--panel)" stroke-width="2"/><circle cx="${X(r.senders30)}" cy="${Y(r.tx_per_sender)}" r="12" fill="transparent" data-tip="${esc(r.name)}${r.legacy ? ' (legacy subnet)' : ''}|${num(r.senders30)} senders a day|${num(r.tx_per_sender)} transactions per sender|${num(r.tx30)} transactions in 30 days"/>`).join('');
    box.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Scatter of ${pts.length} chains by daily senders and transactions per sender">${g}<text x="${(L + W - R) / 2}" y="${H - 6}" text-anchor="middle">Average daily senders</text><text transform="translate(12 ${(H - B) / 2}) rotate(-90)" text-anchor="middle">Transactions per sender a day</text></svg>`;
    done('scatter');
  }

  function cohorts() {
    const c = D.validators.cohorts, n = c.months.length, box = $('#cohorts'), W = Math.max(320, box.clientWidth || 1000), H = W < 640 ? 240 : 300, L = 32, B = 28;
    const parts = [['tx', 'Active validators and transactions', 'var(--s1)'], ['zero', 'Active validators, confirmed zero', 'var(--s2)'], ['nodata', 'Active validators, no public data', 'url(#ht)'], ['none', 'No active validator', 'var(--dim)']];
    const mx = Math.ceil(Math.max(...c.converted) / 10) * 10, bw = (W - L) / n, Y = v => (H - B) * (1 - v / mx) + 8 * (v / mx);
    let g = '<defs><pattern id="ht" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="2" height="6" fill="var(--hatch)"/></pattern></defs>';
    for (let v = 0; v <= mx; v += 10) g += `<line x1="${L}" x2="${W}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--grid)"/><text x="${L - 8}" y="${Y(v) + 4}" text-anchor="end">${v}</text>`;
    const every = Math.ceil(56 / bw);
    c.months.forEach((m, i) => {
      let acc = 0; const x = L + i * bw + bw * 0.12, w = bw * 0.76;
      parts.forEach(([k, , f]) => { const v = c[k][i]; if (!v) return; const y1 = Y(acc), y2 = Y(acc + v); g += `<rect x="${x}" y="${y2 + 1}" width="${w}" height="${Math.max(1, y1 - y2 - 1)}" rx="2" fill="${f}"/>`; acc += v; });
      if (i % every === 0) g += `<text x="${x + w / 2}" y="${H - 6}" text-anchor="middle">${new Date(m + '-01T00:00:00Z').toLocaleDateString('en', { month: 'short', year: '2-digit', timeZone: 'UTC' })}</text>`;
      g += `<rect x="${L + i * bw}" y="0" width="${bw}" height="${H - B}" fill="transparent" data-tip="${m}: ${c.converted[i]} converted|With transactions: ${c.tx[i]}|Confirmed zero: ${c.zero[i]}|No public data: ${c.nodata[i]}|No active validator: ${c.none[i]}"/>`;
    });
    box.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="L1s by conversion month, table below">${g}</svg>`;
    const sum = k => c[k].reduce((a, v) => a + v, 0);
    $('#cohorts-key').innerHTML = parts.map(([k, t, f]) => `<span><i class="${k === 'nodata' ? 'hatch' : ''}" style="${k === 'nodata' ? '' : 'background:' + f}"></i>${t}: ${sum(k)}</span>`).join('');
    $('#cohorts-table').innerHTML = `<table><thead><tr><th scope="col">Month</th><th scope="col">Converted</th><th scope="col">With transactions</th><th scope="col">Confirmed zero</th><th scope="col">No public data</th><th scope="col">No active validator</th></tr></thead><tbody>${c.months.map((m, i) => `<tr><td>${m}</td>${['converted', 'tx', 'zero', 'nodata', 'none'].map(k => `<td>${c[k][i]}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
    done('cohorts');
  }

  let runAll = false;
  function runway() {
    const rs = D.chains.rows.filter(r => !r.legacy && r.validators > 0).sort((a, b) => a.runway_min - b.runway_min);
    const u30 = rs.filter(r => r.under30 > 0).length, day = v => bad(v) ? NA : v < 10 ? v.toFixed(1) : int.format(v);
    $('#runway-unit').textContent = `${u30} of ${rs.length} L1s have a validator with less than 30 days of balance. All L1 validators together hold ${int.format(D.validators.balance)} AVAX`;
    $('#runway').innerHTML = `<thead><tr><th scope="col">L1</th><th scope="col">Validators</th><th scope="col">Balance, AVAX</th><th scope="col">First, days</th><th scope="col">Median, days</th></tr></thead><tbody>${rs.slice(0, runAll ? rs.length : 9).map(r => `<tr><td>${esc(r.name)}</td><td>${r.validators}</td><td>${num(r.balance)}</td><td>${day(r.runway_min)}</td><td>${day(r.runway_median)}</td></tr>`).join('')}</tbody>`;
    $('#runway-more').textContent = runAll ? 'Show the 9 shortest' : `Show all ${rs.length} L1s`;
    done('runway');
  }

  function peers() {
    const p = D.icm.peers;
    $('#peers-unit').textContent = `Messages in ${D.icm.peer_days} days to ${D.summary.end}`;
    $('#peers').innerHTML = `<thead><tr><th scope="col">Chain</th><th scope="col">In</th><th scope="col">Out</th></tr></thead><tbody>${p.slice(0, 9).map(r => `<tr><td>${esc(r.name)}</td><td>${int.format(r.in)}</td><td>${int.format(r.out)}</td></tr>`).join('')}${p.length > 9 ? `<tr><td>${p.length - 9} others</td><td>${int.format(p.slice(9).reduce((a, r) => a + r.in, 0))}</td><td>${int.format(p.slice(9).reduce((a, r) => a + r.out, 0))}</td></tr>` : ''}</tbody>`;
    done('peers');
  }

  function minis() {
    const d = D.chains.daily, by = Object.fromEntries(D.chains.rows.map(r => [r.name, r]));
    const n = S.range ? Math.min(S.range, d.dates.length) : d.dates.length, dates = d.dates.slice(-n);
    $('#minis').innerHTML = D.chains.top.map((name, i) => {
      const r = by[name], y = col(d.tx, name).slice(-n), mx = Math.max(1, ...y.map(v => v || 0)), W = 200, H = 56;
      let p = '', pen = false;
      y.forEach((v, j) => { if (v == null) { pen = false; return; } p += `${pen ? 'L' : 'M'}${(n < 2 ? 0 : j / (n - 1) * W).toFixed(1)} ${(H - 2 - v / mx * (H - 6)).toFixed(1)}`; pen = true; });
      const first = y.findIndex(v => v != null), step = W / Math.min(n, 60), q = Math.max(1, Math.floor(n / 60));
      let hits = ''; for (let j = 0; j < n; j += q) hits += `<rect x="${j / n * W}" y="0" width="${step + 0.5}" height="${H}" fill="transparent" data-tip="${esc(name)}|${dates[j]}: ${y[j] == null ? 'not read' : int.format(y[j]) + ' transactions'}"/>`;
      return `<article class="card mini" id="c-mini${i}" data-drawn="1"><h3 title="${esc(name)}">${esc(name)}</h3><div class="v">${num(r.tx30)}</div><div class="unit">in 30 days, ${chg(r.tx30_change)}${first > 0 ? `<br>read from ${dates[first]}` : ''}</div><svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="${esc(name)}: daily transactions, peak ${int.format(mx)}"><path d="${p}" fill="none" stroke="var(--s1)" stroke-width="1.500" vector-effect="non-scaling-stroke" stroke-linejoin="round"/>${hits}</svg></article>`;
    }).join('');
  }

  function texts() {
    const s = D.summary, c = s.coverage, f = s.kpis.fees, g = [];
    $('#fees-lede').textContent = `L1 validators now burn about ${num(f.rate_day)} AVAX a day (${fmt(f.rate_day_usd, 'usd')}). The C-Chain burned ${num(f.c_day)} AVAX a day on average over the last 30 days${f.c_peak[0] > 5 * f.c_median ? `, lifted by ${num(f.c_peak[0])} AVAX on ${f.c_peak[1]} alone (median day: ${num(f.c_median)} AVAX)` : ''}. Since December 2024, L1 validator fees add up to ${int.format(f.l1_total)} AVAX, through ${f.l1_through}.`;
    g.push(`${s.funnel.no_data} L1s with active validators have no public RPC, explorer or index that could be read. Their activity is unknown.`);
    if (c.short_history.length) g.push(`${c.short_history.map(esc).join(' and ')}: older blocks were not read, so totals over all L1s start on ${c.l1_total_from}.`);
    if (c.single_source.length) g.push(`Single source, no second reading available: ${c.single_source.map(esc).join(', ')}.`);
    if (c.senders_left_out.length) { const r = D.chains.rows.find(x => x.name === c.senders_left_out[0]); g.push(`${esc(c.senders_left_out.join(' and '))}: no public source publishes its recent daily senders, so its blocks are being read day by day (${r ? r.senders_days : 0} of the last 30 so far). Its average uses the days read, and it is left out of the summed sender total.`); }
    const hub = D.chains.rows.filter(r => r.senders_from_hub).map(r => esc(r.name));
    if (hub.length) g.push(`Builder Hub is the source of senders for ${hub.join(', ')} and the C-Chain. Its count can be broader than transaction senders. For every other chain in the table, senders are counted from blocks.`);
    g.push(`Validator counts and balances per L1 have no public history. This site stores one snapshot a day since ${s.archive_from}.`);
    g.push('L1 validator fee history is one feed that runs about a month late. The current daily figure is validators times the P-Chain fee price.');
    $('#gaps').innerHTML = g.map(t => `<li>${t}</li>`).join('');
  }

  let allChecks = false;
  function checks() {
    const v = D.validation, order = { fail: 0, warn: 1, pass: 2 }, rs = [...v.checks].sort((a, b) => order[a.status] - order[b.status]);
    $('#checks-title').textContent = `Validation report: ${v.summary.pass} passed, ${v.summary.warn} notes, ${v.summary.fail} failed`;
    $('#checks').innerHTML = `<thead><tr><th scope="col">Result</th><th scope="col">Check</th><th scope="col">Difference</th><th scope="col">Limit</th></tr></thead><tbody>${rs.slice(0, allChecks ? rs.length : 12).map(c => { const d = c.max_diff_pct != null ? c.max_diff_pct : c.diff_pct; return `<tr><td><span class="st ${c.status}">${{ pass: 'Passed', warn: 'Note', fail: 'Failed' }[c.status]}</span></td><td>${esc(c.name)}</td><td>${d == null ? '' : d.toFixed(2) + '%'}</td><td>${c.tolerance_pct == null ? '' : c.tolerance_pct + '%'}</td></tr>`; }).join('')}</tbody>`;
    $('#checks-more').textContent = allChecks ? 'Show fewer' : `Show all ${rs.length} checks`;
    done('checks');
  }

  function health(h) {
    const el = $('#health'), box = $('#stale');
    if (!h) { el.textContent = 'Health unknown'; return; }
    const old = h.last_success ? (Date.now() - Date.parse(h.last_success)) / 36e5 : Infinity;
    const say = t => { box.hidden = false; box.textContent = t; };
    if (h.status !== 'ok') { el.className = 'pill bad'; el.textContent = 'Stale data'; say(`The last refresh did not pass its checks. This page shows the last good data, through ${h.data_through || 'an earlier day'} UTC.`); }
    else if (old > 50) { el.className = 'pill bad'; el.textContent = 'Stale data'; say(`No refresh since ${h.last_success.slice(0, 10)}. This page shows data through ${h.data_through} UTC.`); }
    else { el.className = 'pill ok'; el.textContent = `${h.passed} checks passed`; }
    const c = D.summary && D.summary.coverage;
    el.title = `Last update ${h.last_success || 'never'}. ${h.warnings} notes.` + (c ? ` Public data for ${c.public_l1s} of ${c.funded_l1s} L1s with validators.` : '');
  }

  // ---------------------------------------------------------------- controls
  const VALID = { range: [30, 90, 365, 0], grain: ['d', 'w'], cur: ['avax', 'usd'] };
  function seg(id, parse) {
    const g = $('#' + id), bs = [...g.querySelectorAll('button')];
    const sync = () => bs.forEach(b => { const on = parse(b.dataset.v) === S[id]; b.setAttribute('aria-checked', String(on)); b.tabIndex = on ? 0 : -1; });
    const set = b => { S[id] = parse(b.dataset.v); sync(); try { localStorage.setItem('l1-view', JSON.stringify(S)); } catch (e) { /* private mode */ } redraw(); if (id === 'range' && D.chains) guard('top10', minis); };
    g.addEventListener('click', e => { const b = e.target.closest('button'); if (b) set(b); });
    g.addEventListener('keydown', e => { const k = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key]; if (!k) return; e.preventDefault(); const b = bs[(bs.indexOf(document.activeElement) + k + bs.length) % bs.length]; b.focus(); set(b); });
    sync();
  }
  function theme() {
    const b = $('#theme'), cur = () => document.documentElement.dataset.theme || (matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark');
    const label = () => b.setAttribute('aria-label', cur() === 'dark' ? 'Switch to light theme' : 'Switch to dark theme');
    b.addEventListener('click', () => { const t = cur() === 'dark' ? 'light' : 'dark'; document.documentElement.dataset.theme = t; try { localStorage.setItem('theme', t); } catch (e) { /* ignore */ } label(); redraw(); });
    label();
  }

  function init() {
    try { const v = JSON.parse(localStorage.getItem('l1-view') || '{}'); for (const k in VALID) if (VALID[k].includes(v[k])) S[k] = v[k]; } catch (e) { /* ignore */ }
    for (const k in VALID) if (Q.has(k)) { const v = k === 'range' ? Number(Q.get(k)) : Q.get(k); if (VALID[k].includes(v)) S[k] = v; }
    seg('range', Number); seg('grain', String); seg('cur', String); theme();
    document.querySelectorAll('[data-charts]').forEach(g => g.dataset.charts.split(',').forEach(id => g.appendChild(card(id))));
    const main = Promise.all([load('summary'), load('chains')]);
    main.then(() => {
      [['funnel', hero], ['kpis', kpis], ['board', boardInit], ['conc', conc], ['scatter', scatter], ['runway', () => load('validators').then(() => guard('runway', runway))], ['top10', minis], ['texts', texts]].forEach(([i, f]) => guard(i, f));
      for (const [id, r] of charts) if (io) io.observe(r.card); else start(id);
      load('validators').then(() => guard('cohorts', cohorts));
      load('icm').then(() => guard('peers', peers));
      load('validation').then(() => guard('checks', checks));
    }).catch(e => { console.error(e); $('#answer').textContent = 'The data could not be loaded. Reload the page to try again.'; });
    main.catch(() => 0).then(() => fetch('data/health.json', { cache: 'no-cache' })).then(r => r.ok ? r.json() : null).then(health).catch(() => health(null));
    $('#runway-more').addEventListener('click', () => { runAll = !runAll; runway(); });
    $('#checks-more').addEventListener('click', () => { allChecks = !allChecks; checks(); });
    let rt, w0 = innerWidth;
    addEventListener('resize', () => { clearTimeout(rt); rt = setTimeout(() => { if (innerWidth === w0) return; w0 = innerWidth; redraw(); if (D.chains) guard('scatter', scatter); if (D.validators) guard('cohorts', cohorts); }, 150); });
    const links = [...document.querySelectorAll('.nav a')];
    if ('IntersectionObserver' in window) { const so = new IntersectionObserver(es => es.forEach(e => { if (e.isIntersecting) links.forEach(a => a.getAttribute('href') === '#' + e.target.id ? a.setAttribute('aria-current', 'true') : a.removeAttribute('aria-current')); }), { rootMargin: '-40% 0px -55% 0px' }); document.querySelectorAll('main section[id]').forEach(s => so.observe(s)); }
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
