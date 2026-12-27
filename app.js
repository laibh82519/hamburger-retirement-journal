/* Static by design: published JSON + optional private browser additions. No analytics. */
import { TARGET, validateRows, mergeRows, parseJSON, parseCSV, formatHoldingDecimal, tradeMarketSummaries } from './data.mjs?v=joint-cycles-1';
import { getDailyNote } from './quotes.mjs';
(() => {
  'use strict';
  const STORAGE_KEY = 'slow-freedom.records.v1';
  // The screenshot gives months/days, but no as-of date: never tick this down by the clock.
  let ESTIMATE = null, liveData = null, activeTab = 'trades', activeMarket = 'TW';
  const FALLBACK = [{ day: 424, date: null, amount: 41434 }];
  const $ = (selector) => document.querySelector(selector);
  const money = (amount) => new Intl.NumberFormat('zh-TW', { maximumFractionDigits: 0 }).format(amount);
  const percentage = (amount) => (amount / TARGET * 100).toFixed(1);
  const escapeHTML = (value) => String(value).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  let published = [...FALLBACK], records = [...FALLBACK], range = 'all', pending = null;
  let canStore = true, sourceWarning = '';

  function renderSummary() {
    const latest = records.at(-1), pct = percentage(latest.amount);
    $('#hero-percent').innerHTML = `${pct}<small>%</small>`;
    $('.ring-fill').setAttribute('stroke-dasharray', `${Math.min(100, Math.max(0, latest.amount / TARGET * 100))} 100`);
    $('#hero-amount').textContent = `NT$ ${money(latest.amount)}`;
    $('#hero-day').textContent = money(latest.day);
    $('#hero-gap').textContent = latest.amount >= TARGET ? '已達成目標' : `${((TARGET - latest.amount) / TARGET * 100).toFixed(1)}%`;
    $('#chart-amount').textContent = `NT$ ${money(latest.amount)}`;
    $('#chart-percentage').textContent = `目標的 ${pct}%`;
    $('#record-count').textContent = `${records.length} 筆`;
    $('.milestone:last-child .small-label').textContent = records.some((row) => row.amount >= TARGET) ? '已抵達的里程碑' : '下一個里程碑';
    $('#milestone-day').textContent = `目前 · 第 ${money(latest.day)} 天`;
    $('#milestone-percent').textContent = `走到 ${pct}%`;
    $('#milestone-copy').textContent = `每月提領報酬 ${money(latest.amount)} 元。把這一步，真實地記下來。`;
    const estimateCurrent = ESTIMATE && latest.day === ESTIMATE.sourceDay;
    document.querySelectorAll('[data-countdown]').forEach((element) => {
      element.innerHTML = estimateCurrent ? `${ESTIMATE.months}<small>個月</small>${ESTIMATE.days}<small>天</small>` : '<span class="estimate-pending">待更新</span>';
    });
    document.querySelectorAll('[data-estimate-caption]').forEach((element) => {
      element.textContent = estimateCurrent ? `第 ${ESTIMATE.sourceDay} 天系統預估` : '等待最新系統估算';
    });
    renderChart(); renderTable();
  }

  const SVG_NS = 'http://www.w3.org/2000/svg';
  function svgElement(tag, attributes = {}, text) {
    const element = document.createElementNS(SVG_NS, tag);
    Object.entries(attributes).forEach(([key, value]) => element.setAttribute(key, value));
    if (text !== undefined) element.textContent = text;
    return element;
  }
  function renderChart() {
    const svg = $('#history-chart'), tooltip = $('#chart-tooltip');
    tooltip.hidden = true;
    const width = Math.max(260, $('#chart-area').clientWidth), height = width < 600 ? 250 : 310;
    svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
    svg.setAttribute('aria-label', `月初提領報酬走勢，共 ${records.length} 筆已確認紀錄。僅連接相鄰天數，缺漏不補值。可用 Tab 鍵查看已確認資料點，或展開下方數據表。`);
    svg.replaceChildren();
    const end = records.at(-1).day, start = range === 'all' ? 1 : Math.max(1, end - Number(range) + 1);
    const visible = records.filter((r) => r.day >= start);
    const min = Math.min(0, ...visible.map((r) => r.amount));
    const max = Math.max(TARGET * 1.22, ...visible.map((r) => r.amount * 1.18));
    const low = min < 0 ? min * 1.15 : 0;
    const left = width < 600 ? 42 : 58, right = width - (width < 600 ? 21 : 35), top = 28, bottom = height - 35;
    const x = (day) => left + (day - start) / Math.max(1, end - start) * (right - left);
    const y = (amount) => bottom - (amount - low) / (max - low) * (bottom - top);
    const line = (x1, y1, x2, y2, attrs = {}) => svg.append(svgElement('line', { x1, y1, x2, y2, ...attrs }));
    [0, TARGET / 2, TARGET].forEach((value) => {
      line(left, y(value), right, y(value), { stroke: value === TARGET ? '#acb58b' : '#eceee5', 'stroke-dasharray': value === TARGET ? '3 5' : '0' });
      svg.append(svgElement('text', { x: left - 9, y: y(value) + 3, fill: '#a0a594', 'font-size': 9, 'text-anchor': 'end' }, value === 0 ? '0' : `${value / 1000}k`));
    });
    if (low < 0) svg.append(svgElement('text', { x: left - 9, y: bottom + 3, fill: '#a0a594', 'font-size': 9, 'text-anchor': 'end' }, `${Math.round(low / 1000)}k`));
    svg.append(svgElement('text', { x: left, y: y(TARGET) - 10, fill: '#8b976f', 'font-size': 9 }, '100% 目標線'));
    const ticks = width < 600 ? 3 : 5;
    const tickDays = [...new Set(Array.from({ length: ticks }, (_, i) => Math.round(start + (end - start) * i / (ticks - 1))))];
    tickDays.forEach((day, i) => svg.append(svgElement('text', { x: x(day), y: height - 9, fill: '#a0a594', 'font-size': 9, 'text-anchor': i === 0 ? 'start' : i === tickDays.length - 1 ? 'end' : 'middle' }, `第 ${day} 天`)));
    
    // Historical outline reconstructed from the original screenshot.
    const historicalOutline = [
      [1, 0], [45, 500], [49, 1500], [85, 2100],
      [140, 3000], [175, 4000], [180, 6800],
      [187, 8500], [220, 9200], [227, 17000],
      [245, 17500], [250, 19000], [310, 20000],
      [312, 29000], [325, 30000], [330, 32500],
      [340, 33000], [345, 35000], [365, 37500],
      [380, 39000], [390, 41000], [410, 42500],
      [424, 41434]
    ];

    if (start < 424) {
      const outline = historicalOutline.filter(row => row[0] >= start);
const previous = historicalOutline.filter(row => row[0] < start).at(-1);
if (previous && outline.length && outline[0][0] > start) {
  const next = outline[0];
  const ratio = (start - previous[0]) / (next[0] - previous[0]);
  outline.unshift([start, previous[1] + ratio * (next[1] - previous[1])]);
}
      const defs = svgElement('defs');
      const gradient = svgElement('linearGradient', {
        id: 'history-gradient',
        x1: '0%', y1: '0%', x2: '0%', y2: '100%'
      });
      gradient.append(
        svgElement('stop', {
          offset: '0%', 'stop-color': '#7c8b64',
          'stop-opacity': '.28'
        }),
        svgElement('stop', {
          offset: '100%', 'stop-color': '#7c8b64',
          'stop-opacity': '.02'
        })
      );
      defs.append(gradient);
      svg.append(defs);

      const trace = outline.map((row, i) =>
        `${i ? 'L' : 'M'}${x(row[0])},${y(row[1])}`
      ).join(' ');

      svg.append(svgElement('path', {
        d: `${trace} L${x(424)},${y(0)} L${x(outline[0][0])},${y(0)} Z`,
        fill: 'url(#history-gradient)'
      }));

      svg.append(svgElement('path', {
        d: trace, fill: 'none', stroke: '#7c8b64',
        'stroke-width': 2.2, 'stroke-linejoin': 'round'
      }));

      svg.append(svgElement('text', {
        x: left + 8, y: top + 15,
        fill: '#8b976f', 'font-size': 10
      }, '歷史曲線依截圖重繪（非精確數據）'));
    }


    let path = '';
    visible.forEach((row, i) => { path += `${i && row.day === visible[i - 1].day + 1 ? 'L' : 'M'}${x(row.day)},${y(row.amount)} `; });
    svg.append(svgElement('path', { d: path, fill: 'none', stroke: '#7c8b64', 'stroke-width': 2.2, 'stroke-linejoin': 'round' }));
    if (visible.length === 1 && start >= 424) {
      const centerX = (left + right) / 2 - 5;
      svg.append(svgElement('text', { x: centerX, y: top + (bottom - top) * .76, fill: '#9ca58f', 'font-size': width < 600 ? 11 : 14, 'text-anchor': 'middle', 'font-family': 'serif' }, `此期間僅有第 ${visible[0].day} 天的紀錄`));
      svg.append(svgElement('text', { x: centerX, y: top + (bottom - top) * .76 + 22, fill: '#b2b8a7', 'font-size': width < 600 ? 8 : 10, 'text-anchor': 'middle' }, '從這筆真實紀錄開始，繼續累積歷程'));
    }
    visible.forEach((row, i) => {
      const last = i === visible.length - 1;
      const label = `第 ${row.day} 天，${row.date || '日期未提供'}，NT$ ${money(row.amount)}，達成率 ${percentage(row.amount)}%`;
      if (last) {
        line(x(row.day), y(row.amount), x(row.day), bottom, { stroke: '#d7deca', 'stroke-dasharray': '2 4' });
        svg.append(svgElement('circle', { cx: x(row.day), cy: y(row.amount), r: 9, fill: '#e9eedf' }));
        const labelY = y(row.amount) - 16;
        svg.append(svgElement('text', { x: x(row.day) - 12, y: labelY, 'text-anchor': 'end', fill: '#61764c', 'font-size': 11, 'font-weight': 500 }, `NT$ ${money(row.amount)}`));
      }
      const point = svgElement('circle', { cx: x(row.day), cy: y(row.amount), r: last ? 4.5 : 3.2, fill: '#7a8e61', stroke: '#fffefa', 'stroke-width': 1.5, class: 'chart-point', tabindex: 0, role: 'button', 'aria-label': label });
      point.append(svgElement('title', {}, label));
      const show = () => { tooltip.innerHTML = `<span>第 ${row.day} 天 · ${row.date || '日期未提供'}</span><strong>NT$ ${money(row.amount)} <span style="font-size:11px;font-weight:400">/ ${percentage(row.amount)}%</span></strong>`; tooltip.hidden = false; };
      point.addEventListener('mouseenter', show); point.addEventListener('focus', show); point.addEventListener('click', show);
      point.addEventListener('mouseleave', () => { tooltip.hidden = true; });
      point.addEventListener('blur', () => { tooltip.hidden = true; });
      point.addEventListener('keydown', (event) => {
        if (['ArrowLeft', 'ArrowRight'].includes(event.key)) { event.preventDefault(); const points = svg.querySelectorAll('.chart-point'); points[Math.max(0, Math.min(points.length - 1, i + (event.key === 'ArrowRight' ? 1 : -1)))].focus(); }
        if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); show(); }
        if (event.key === 'Escape') tooltip.hidden = true;
      });
      svg.append(point);
    });
  }

  function tableHTML(rows) {
    return `<table class="data-table"><thead><tr><th scope="col">投資天數</th><th scope="col">日期</th><th scope="col">提領報酬</th><th scope="col">達成率</th></tr></thead><tbody>${rows.map((row) => `<tr><td>第 ${row.day} 天</td><td>${escapeHTML(row.date || '未提供')}</td><td>NT$ ${money(row.amount)}</td><td>${percentage(row.amount)}%</td></tr>`).join('')}</tbody></table>`;
  }
  function renderTable() {
    $('#history-table').innerHTML = `<p class="table-caption">完整歷史 · ${records.length} 筆（不受圖表期間篩選影響）</p><div class="table-scroll">${tableHTML([...records].reverse())}</div>`;
  }
  const panels = {
    holdings: `<div class="empty-records"><h3>持股與配置，待真實紀錄補齊。</h3><p>這裡將以比例呈現台股、美股及現金配置，並註明資料日期。第一版尚未收到持股資料。</p><div class="empty-fields"><span>台股配置 —</span><span>美股配置 —</span><span>現金比例 —</span></div></div>`,
    trades: `<div class="empty-records"><h3>每一次買賣，都留下一個理由。</h3><p>交易紀錄尚未提供。未來將記錄日期、標的、買進或賣出、決策原因與已確認成果，保留完整歷史。</p><div class="empty-fields"><span>交易日期</span><span>投資標的</span><span>操作方向</span><span>決策筆記</span></div></div>`
  };
  function renderLivePanel(tab) {
    if (!liveData) return null;
    const marketName = (market) => market === 'TW' ? '台股' : '美股';
    if (tab === 'holdings') {
      const marketSwitch = '<div class="segmented holdings-market-switch" role="group" aria-label="持股市場">' + ['TW', 'US'].map(market => '<button type="button" data-market="' + market + '" aria-pressed="' + (market === activeMarket) + '" class="' + (market === activeMarket ? 'active' : '') + '">' + marketName(market) + '</button>').join('') + '</div>';
      return marketSwitch + liveData.holdings.filter(group => group.market === activeMarket).map(group => {
        const currency = group.market === 'TW' ? 'TWD' : 'USD';
        const metricClass = value => typeof value === 'string' && /[1-9]/.test(value) ? (value.startsWith('-') ? 'holding-loss' : 'holding-gain') : '';
        return '<article class="empty-records live-market"><div class="live-market-heading"><h3>' + marketName(group.market) + '持股</h3><span class="small-label">' + (liveData.trading ? '庫存週期 ' : '資料日期 ') + escapeHTML(group.asOf) + '</span></div>' +
          '<div class="table-scroll" tabindex="0" role="region" aria-label="' + marketName(group.market) + '持股明細，可左右滑動"><table class="data-table holdings-table"><thead><tr><th scope="col">投資標的</th><th scope="col">股數</th><th scope="col">未實現損益 <small>' + currency + '</small></th><th scope="col">報酬率</th></tr></thead><tbody>' +
         [...group.positions].sort((a, b) => String(a.symbol || 'ZZZZZZ').localeCompare(String(b.symbol || 'ZZZZZZ'), 'en', { numeric: false })).map(row=> '<tr><td>' + (row.symbol ? '<strong>' + escapeHTML(row.symbol) + '</strong><br>' : '') + escapeHTML(row.name) + '</td><td>' + formatHoldingDecimal(row.quantity) + '</td><td class="' + metricClass(row.unrealizedPnl) + '">' + formatHoldingDecimal(row.unrealizedPnl, true) + '</td><td class="' + metricClass(row.returnPct) + '">' + (row.returnPct == null ? '—' : formatHoldingDecimal(row.returnPct, true) + '%') + '</td></tr>').join('') +
          '</tbody></table></div><p class="holdings-scroll-hint">左右滑動，查看完整持股明細 ↔</p></article>';
      }).join('') + '<p class="live-context">損益依原始 CSV：台股為預估損益（TWD），美股為投資損益（USD）；報酬率直接引用原始欄位，不另行推算。</p>';
    }
    return '<div class="empty-records"><div class="changes-heading"><h3>最近一次持股變化</h3><span class="small-label">資料更新 ' + escapeHTML(liveData.updatedOn) + '</span></div><p>依兩次有效庫存列出每檔增減股數，僅保留最近一次紀錄。股數為持股淨變動，尚非逐筆成交明細。</p>' + tradeMarketSummaries(liveData).map(group => '<section class="change-market" aria-label="' + marketName(group.market) + '最近持股變化"><div class="live-market-heading"><strong>' + marketName(group.market) + '</strong></div>' + (group.asOf ? '<span class="small-label">' + (group.from ? '比對日期 ' + escapeHTML(group.from) + ' → ' : '資料日期 ') + escapeHTML(group.asOf) + '</span>' : '') + (group.events.length ? '<div class="table-scroll"><table class="data-table"><thead><tr><th scope="col">投資標的</th><th scope="col">變動判讀</th><th scope="col">持股變動（股）</th></tr></thead><tbody>' + group.events.map(row => '<tr><td>' + escapeHTML(row.name) + (row.symbol ? '<small class="holding-symbol">' + escapeHTML(row.symbol) + '</small>' : '') + '</td><td><span class="change-kind">' + escapeHTML(row.kind) + '</span></td><td class="change-quantity">' + (row.quantityChange == null ? '<span class="small-label">股數待補</span>' : formatHoldingDecimal(row.quantityChange, true)) + '</td></tr>').join('') + '</tbody></table></div>' : '<p>' + escapeHTML(group.summary) + '</p>') + '</section>').join('') + '<div class="changes-footer"><a class="investment-notes-link" href="https://laibh82519.github.io/hamburger-investment-notes/" target="_blank" rel="noopener noreferrer">查看投資思考 ↗</a></div></div>';
  }
  function selectTab(button) {
    document.querySelectorAll('[data-tab]').forEach((tab) => { tab.setAttribute('aria-selected', String(tab === button)); tab.tabIndex = tab === button ? 0 : -1; });
    activeTab = button.dataset.tab;
    $('#record-panel').innerHTML = renderLivePanel(activeTab) || panels[activeTab];
    $('#record-panel').setAttribute('aria-labelledby', button.id);
  }
  document.querySelectorAll('[data-tab]').forEach((button, index) => {
    button.addEventListener('click', () => selectTab(button));
    button.addEventListener('keydown', (event) => {
      if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) {
        event.preventDefault(); const tabs = [...document.querySelectorAll('[data-tab]')];
        const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : (index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
        selectTab(tabs[next]); tabs[next].focus();
      }
    });
  });
  $('#record-panel').addEventListener('click', event => {
    const button = event.target.closest('button[data-market]');
    if (!button || !['TW', 'US'].includes(button.dataset.market)) return;
    activeMarket = button.dataset.market;
    selectTab($('#tab-holdings'));
    $('#record-panel').querySelector('[data-market="' + activeMarket + '"]').focus({ preventScroll: true });
  });
  selectTab($('#tab-trades'));
  document.querySelectorAll('[data-range]').forEach((button) => button.addEventListener('click', () => {
    range = button.dataset.range;
    document.querySelectorAll('[data-range]').forEach((b) => { b.classList.toggle('active', b === button); b.setAttribute('aria-pressed', String(b === button)); });
    renderChart();
  }));
  $('#toggle-table').addEventListener('click', () => {
    const hidden = !$('#history-table').hidden;
    $('#history-table').hidden = hidden;
    $('#toggle-table').setAttribute('aria-expanded', String(!hidden));
    $('#toggle-table').textContent = hidden ? '查看數據 ↓' : '收起數據 ↑';
  });
  const dialog = $('#import-dialog');
  $('#open-import').addEventListener('click', () => dialog.showModal());
  $('#close-import').addEventListener('click', () => dialog.close());
  dialog.addEventListener('click', (event) => { if (event.target === dialog) { const box = dialog.getBoundingClientRect(); if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) dialog.close(); } });
  function status(message, error = false) { $('#import-status').textContent = message; $('#import-status').classList.toggle('error', error); }
  function clearPreview() { pending = null; $('#import-preview').hidden = true; $('#import-preview').replaceChildren(); }
  function preview(rows) {
    clearPreview(); const merged = mergeRows(records, rows);
    if (!merged.added && !merged.dated) { status('這些紀錄已存在，無需重複匯入。'); return; }
    pending = merged.records;
    $('#import-preview').innerHTML = `<strong>即將新增 ${merged.added} 筆紀錄${merged.dated ? `，補上 ${merged.dated} 筆日期` : ''}</strong><div class="preview-scroll">${tableHTML(rows)}</div><button class="primary-button" id="confirm-import">確認並儲存在此瀏覽器</button>`;
    $('#import-preview').hidden = false;
    status('請確認這些數字來自真實紀錄；尚未儲存。');
    $('#confirm-import').addEventListener('click', () => {
      if (!pending) return;
      try { localStorage.setItem(STORAGE_KEY, JSON.stringify(pending)); }
      catch { canStore = false; status('瀏覽器無法儲存，資料尚未套用。請允許本機儲存後重試。', true); return; }
      records = pending; clearPreview(); renderSummary(); $('#record-form').reset();
      status('已儲存在此瀏覽器。請匯出 JSON 備份；尚未更新公開資料檔。');
      toast('紀錄已更新 · 僅儲存在此瀏覽器');
    });
  }
  $('#record-form').addEventListener('input', clearPreview);
  $('#record-form').addEventListener('submit', (event) => {
    event.preventDefault(); clearPreview();
    const fields = new FormData(event.currentTarget);
    try { preview(validateRows([{ day: fields.get('day'), date: fields.get('date'), amount: fields.get('amount') }])); } catch (error) { status(error.message, true); }
  });
  $('#import-file').addEventListener('change', async (event) => {
    clearPreview(); const file = event.target.files[0]; if (!file) return;
    try {
      if (file.size > 2000000) throw new Error('檔案上限為 2 MB，請分批匯入。');
      if (!/\.(csv|json)$/i.test(file.name)) throw new Error('請選擇 .csv 或 .json 檔案。');
      const text = await file.text();
      preview(/\.json$/i.test(file.name) ? parseJSON(text) : parseCSV(text));
    } catch (error) { status(error instanceof SyntaxError ? 'JSON 格式不正確，請檢查括號與逗號。' : error.message, true); }
    event.target.value = '';
  });
  function download(name, content, type) {
    const url = URL.createObjectURL(new Blob([content], { type })), a = document.createElement('a');
    a.href = url; a.download = name; document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  $('#export-data').addEventListener('click', () => download('retirement-records.json', JSON.stringify({ version: 1, target: TARGET, records }, null, 2) + '\n', 'application/json'));
  $('#download-template').addEventListener('click', () => download('retirement-template.csv', '\uFEFFday,date,amount\r\n', 'text/csv;charset=utf-8'));
  $('#reset-data').addEventListener('click', () => {
    if (!confirm('清除這個瀏覽器匯入的紀錄，回到專案原始資料？建議先匯出備份。')) return;
    try { localStorage.removeItem(STORAGE_KEY); } catch { status('無法存取本機儲存，尚未清除。', true); return; }
    records = published.map((r) => ({ ...r })); clearPreview(); renderSummary(); status('已清除本機新增紀錄，回到專案原始資料。');
  });
  let toastTimer;
  function toast(message) { clearTimeout(toastTimer); $('#toast').textContent = message; $('#toast').hidden = false; toastTimer = setTimeout(() => { $('#toast').hidden = true; }, 4000); }
  new ResizeObserver(() => renderChart()).observe($('#chart-area'));
  async function init() {
    $('#open-import').disabled = true;
    try {
      const response = await fetch('./data/live.json', { cache: 'no-cache' });
      if (response.ok) {
        const data = await response.json();
        if (data.version !== 1 || data.target !== TARGET || !Array.isArray(data.holdings) || !Array.isArray(data.changes)) throw new Error('資料格式錯誤');
        published = mergeRows(FALLBACK, validateRows(data.records)).records;
        liveData = data;
        ESTIMATE = data.countdown;
        selectTab($('#tab-' + activeTab));
      } else if (response.status === 404) {
        const fallback = await fetch('./data/records.json', { cache: 'no-cache' });
        if (!fallback.ok) throw new Error('資料檔讀取失敗');
        published = mergeRows(FALLBACK, parseJSON(await fallback.text())).records;
      } else throw new Error('資料讀取失敗');
    } catch { sourceWarning = '最新資料暫時無法讀取，先顯示已確認紀錄。'; }
    records = published.map((r) => ({ ...r }));
    try {
      const stored = localStorage.getItem(STORAGE_KEY);
      if (stored) records = mergeRows(published, validateRows(JSON.parse(stored))).records;
    } catch { canStore = false; sourceWarning += ' 本機紀錄無法載入，請先匯出備份或檢查瀏覽器儲存設定。'; }
    renderSummary(); $('#open-import').disabled = false;
    if (sourceWarning) toast(sourceWarning);
    if (!canStore) status('本機儲存讀取異常，請確認瀏覽器設定；目前顯示專案資料。', true);
  }
  let currentNoteDate;
  function renderDailyNote() {
    const note = getDailyNote();
    if (note.date === currentNoteDate) return;
    currentNoteDate = note.date;
    $('#daily-note-date').dateTime = note.date;
    $('#daily-note-date').textContent = note.date.replaceAll('-', '.');
    $('#daily-note-title').textContent = note.title;
    $('#daily-note-body').textContent = note.body;
  }
  renderDailyNote();
  setInterval(renderDailyNote, 60000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) renderDailyNote(); });
  init();
})();
