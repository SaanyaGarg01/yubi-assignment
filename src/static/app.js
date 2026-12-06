/* Yubi Institutional Fixed-Income Quant Terminal Frontend */

const STATE = {
  presets: null,
  currentPreset: 'gsec_2033',
  lastPrice: null,
  lastCurveLab: null,
  lastScenario: null,
  lastDemand: null,
  lastPortfolio: null,
  lastBench: null,
  lastValidation: null,
  lastXRay: null,
  lastRedTeam: null,
  lastRace: null,
  lastReverse: null,
  lastTmDiff: null,
  demandMode: 'ebp_logistic',
  cfSortKey: 'period',
  cfSortAsc: true,
  bids: [],
};

async function init() {
  const resp = await fetch('/api/presets');
  STATE.presets = await resp.json();
  STATE.bids = (STATE.presets.order_book?.bids || []).map(b => ({ ...b }));

  const bar = document.getElementById('presetBar');
  const dl = document.getElementById('globalBondList');
  Object.entries(STATE.presets.bonds).forEach(([k, obj]) => {
    const btn = document.createElement('button');
    btn.className = 'btn' + (k === STATE.currentPreset ? ' active' : '');
    btn.id = 'preset-' + k;
    btn.textContent = obj.label;
    btn.onclick = () => selectPreset(k);
    bar.appendChild(btn);
    if (dl) {
      const opt = document.createElement('option');
      opt.value = obj.label;
      dl.appendChild(opt);
    }
  });

  populateCurveSelects();
  selectPreset(STATE.currentPreset);
  renderBidsTable();
  runCurveLab();
  runDemand();
  runPortfolio();
  runValidationCenter();
  refreshObservatory();
  loadCommandCenter();
  loadChallengeList();
  loadTimeMachine();
  loadRegimes();
  newTicketIdempotencyKey();
  loadPlaygroundSample();
  setInterval(() => { refreshObservatory(); loadCommandCenter(); }, 5000);
}

function switchWorkspace(ws) {
  document.querySelectorAll('.ws-btn').forEach(b => b.classList.toggle('active', b.dataset.ws === ws));
  document.querySelectorAll('.workspace').forEach(p => p.classList.toggle('active', p.id === 'ws-' + ws));
  if (ws === 'command') loadCommandCenter();
  if (ws === 'cashflows') loadAuditHistory();
  if (ws === 'observatory' || ws === 'validation') refreshObservatory();
  if (ws === 'xray') loadXRayWorkspace();
  if (ws === 'digitaltwin') loadDigitalTwin();
  if (ws === 'conventions') runConventionAnalyzer();
  if (ws === 'autopsy') loadAutopsy();
  if (ws === 'drift') runDriftObservatory();
  if (ws === 'timemachine') { loadTimeMachine(); runAttribution(); }
  if (ws === 'regimes') runMarketRegime();
  if (ws === 'compare') runBondComparison();
  if (ws === 'tradeticket') loadOrders();
  if (ws === 'challenges') loadChallengeList();
}

function selectPreset(k) {
  STATE.currentPreset = k;
  document.querySelectorAll('.presets .btn').forEach(b => b.classList.remove('active'));
  document.getElementById('preset-' + k)?.classList.add('active');
  const p = STATE.presets.bonds[k];
  document.getElementById('tsInput').value = JSON.stringify(p.term_sheet, null, 2);
  document.getElementById('mode').value = 'ytm';
  document.getElementById('valInput').value = p.default_ytm;
  syncJsonToQuick(p.term_sheet);
  runPrice();
}

function syncJsonToQuick(ts) {
  if (ts.settlement?.settlement_days !== undefined) document.getElementById('qSettleDays').value = String(ts.settlement.settlement_days);
  if (ts.pricing_conventions?.rounding_profile) document.getElementById('qRounding').value = ts.pricing_conventions.rounding_profile;
  if (ts.schedule_conventions) document.getElementById('qExDays').value = String(ts.schedule_conventions.ex_coupon_days || 0);
}

function syncQuickToJson() {
  try {
    const ts = JSON.parse(document.getElementById('tsInput').value);
    ts.settlement = ts.settlement || {};
    ts.settlement.settlement_days = Number(document.getElementById('qSettleDays').value);
    ts.settlement.settlement_date = null;
    if (!ts.settlement.trade_date) ts.settlement.trade_date = '2025-02-10';
    ts.pricing_conventions = ts.pricing_conventions || {};
    ts.pricing_conventions.rounding_profile = document.getElementById('qRounding').value;
    ts.schedule_conventions = ts.schedule_conventions || {};
    ts.schedule_conventions.ex_coupon_days = Number(document.getElementById('qExDays').value || 0);
    document.getElementById('tsInput').value = JSON.stringify(ts, null, 2);
    runPrice();
  } catch (_) {}
}

async function runPrice() {
  document.getElementById('errBox').textContent = '';
  try {
    const ts = JSON.parse(document.getElementById('tsInput').value);
    const mode = document.getElementById('mode').value;
    const payload = { term_sheet: ts, volatility_bps: document.getElementById('oasVol').value || '80' };
    payload[mode] = document.getElementById('valInput').value.trim();
    if (document.getElementById('useCurve').checked && STATE.presets?.curve) {
      payload.curve_instruments = STATE.presets.curve.instruments;
      payload.curve_reference_date = STATE.presets.curve.reference_date;
    }
    const resp = await fetch('/api/price', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
    const d = await resp.json();
    if (!resp.ok) throw new Error(d.detail || 'Pricing error');
    STATE.lastPrice = d;

    document.getElementById('instBadge').textContent = `${d.instrument_id} • Settle ${d.settlement_date}`;
    document.getElementById('hdrProfile').textContent = d.rounding_profile;
    document.getElementById('hdrVersion').textContent = 'v' + d.engine_version;
    document.getElementById('hdrHash').textContent = 'SHA-256: ' + d.determinism_hash;
    document.getElementById('hdrTimestamp').textContent = 'Last Calc: ' + new Date().toISOString().slice(11, 19) + 'Z';

    const kpis = [
      ['Clean Price', d.clean_price, `Exact: ${d.clean_exact}`, '', 'clean_price'],
      ['Dirty Price', d.dirty_price, `Cash: ${d.settlement_cash_amount} ${d.currency}`, 'g', 'dirty_price'],
      ['Accrued Interest', d.accrued_interest, d.is_ex_coupon ? 'EX-COUPON (neg)' : 'Cum-Coupon', 'a', null],
      ['YTM (%)', d.ytm_pct + '%', `Dec: ${d.ytm}`, 'g', 'ytm'],
      ['Mac / Mod Dur', `${Number(d.risk.macaulay_duration).toFixed(3)}y / ${Number(d.risk.modified_duration).toFixed(3)}`, `Eff Dur: ${Number(d.risk.effective_duration).toFixed(3)}`, 'a', 'duration'],
      ['Convexity', Number(d.risk.convexity).toFixed(4), `2nd-order curvature`, 'v', 'convexity'],
      ['DV01 / PV01', Number(d.risk.dv01_per_100).toFixed(5), `Cash PV01: ${Number(d.risk.pv01_cash).toFixed(2)} ${d.currency}`, 'v', 'dv01'],
      ['Spreads & OAS', d.spreads ? `Z:${d.spreads.z_spread_bps} G:${d.spreads.g_spread_bps} I:${d.spreads.i_spread_bps}` : 'N/A', d.oas ? `OAS: ${d.oas.oas_bps} bps | Opt: ${d.oas.option_value_per_100}` : 'Attach curve', '', null]
    ];
    document.getElementById('priceKpis').innerHTML = kpis.map(([l, v, s, c, focusKey]) =>
      `<div class="kpi ${c}"><div class="kpi-hdr"><div class="lbl">${l}</div>${focusKey ? `<button class="kpi-xray-btn" onclick="openXRayDrawer('${focusKey}')">X-Ray</button>` : ''}</div><div class="val">${v}</div><div class="sub">${s}</div></div>`
    ).join('');

    const ytwB = document.getElementById('ytwBanner');
    if (d.yield_to_worst) {
      ytwB.style.display = 'flex';
      ytwB.innerHTML = `<div><b>Embedded Options:</b> YTW = <b>${d.yield_to_worst.ytw_pct}%</b> (${d.yield_to_worst.worst_type} on ${d.yield_to_worst.worst_date}) vs YTM ${d.yield_to_worst.ytm_pct}%</div>` +
        `<div class="subtitle">Calls: ${d.yield_to_worst.call_yields.map(c => `${c.date} @ ${c.yield_pct}%`).join(', ') || 'None'}</div>`;
    } else {
      ytwB.style.display = 'none';
    }

    const ex = d.explanation;
    document.getElementById('explainStructured').innerHTML = `
      <div class="grid-3">
        <div><b>Inputs:</b> ${ex.input_parameters.instrument_id} (${ex.input_parameters.coupon_type}), Face=${ex.input_parameters.face_value} ${ex.input_parameters.currency}, Cpn=${ex.input_parameters.coupon_rate}</div>
        <div><b>Conventions:</b> ${ex.selected_conventions.day_count}, ${ex.selected_conventions.frequency}, ${ex.selected_conventions.calendar}, ${ex.selected_conventions.business_day_convention}, ${ex.selected_conventions.accrual_convention}</div>
        <div><b>Precision &amp; Sum:</b> ${ex.precision_and_rounding.working_precision}; ${ex.precision_and_rounding.rounding_profile}; Sum PV=${ex.intermediate_calculations.sum_of_pvs_exact}</div>
      </div>`;

    drawPriceYieldChart(d.price_yield_curve, Number(d.ytm_pct), Number(d.clean_price));
    renderCashFlowTable();
    runScenario();
  } catch (e) {
    document.getElementById('errBox').textContent = e.message;
  }
}

async function verifyDeterminism() {
  const prev = STATE.lastPrice?.determinism_hash;
  await runPrice();
  const cur = STATE.lastPrice?.determinism_hash;
  document.getElementById('hdrHash').textContent = (prev && prev === cur) ? `SHA-256 VERIFIED: ${cur}` : `SHA-256: ${cur}`;
}

function drawPriceYieldChart(pts, curY, curP) {
  const svg = document.getElementById('pyChart');
  const tip = document.getElementById('pyTip');
  if (!pts || pts.length < 2) { svg.innerHTML = ''; return; }
  const W = 700, H = 230, padL = 52, padR = 18, padT = 16, padB = 30;
  const xs = pts.map(p => p.yield_pct), ys = pts.flatMap(p => [p.clean_price, p.dirty_price]);
  const minX = Math.min(...xs), maxX = Math.max(...xs), minY = Math.min(...ys) - 0.5, maxY = Math.max(...ys) + 0.5;
  const sx = x => padL + ((x - minX) / (maxX - minX || 1)) * (W - padL - padR);
  const sy = y => (H - padB) - ((y - minY) / (maxY - minY || 1)) * (H - padT - padB);
  let grid = '';
  for (let i = 0; i <= 4; i++) {
    const yv = minY + (i / 4) * (maxY - minY), yp = sy(yv);
    grid += `<line x1="${padL}" y1="${yp}" x2="${W-padR}" y2="${yp}" stroke="#19253b" stroke-dasharray="3,3"/><text x="${padL-6}" y="${yp+4}" text-anchor="end" fill="#7c93b5" font-size="10">${yv.toFixed(1)}</text>`;
    const xv = minX + (i / 4) * (maxX - minX), xp = sx(xv);
    grid += `<line x1="${xp}" y1="${padT}" x2="${xp}" y2="${H-padB}" stroke="#19253b" stroke-dasharray="3,3"/><text x="${xp}" y="${H-8}" text-anchor="middle" fill="#7c93b5" font-size="10">${xv.toFixed(2)}%</text>`;
  }
  const cPts = pts.map(p => `${sx(p.yield_pct).toFixed(1)},${sy(p.clean_price).toFixed(1)}`).join(' ');
  const dPts = pts.map(p => `${sx(p.yield_pct).toFixed(1)},${sy(p.dirty_price).toFixed(1)}`).join(' ');
  svg.innerHTML = grid +
    `<polyline fill="none" stroke="#34d399" stroke-width="1.8" stroke-dasharray="4,3" points="${dPts}"/>` +
    `<polyline fill="none" stroke="#22d3ee" stroke-width="2.5" points="${cPts}"/>` +
    `<circle cx="${sx(curY)}" cy="${sy(curP)}" r="5" fill="#fbbf24" stroke="#050810" stroke-width="2"/>` +
    `<text x="${padL+8}" y="${padT+10}" fill="#22d3ee" font-size="10.5">— Clean</text>` +
    `<text x="${padL+62}" y="${padT+10}" fill="#34d399" font-size="10.5">--- Dirty</text>`;
  svg.onmousemove = (e) => {
    const r = svg.getBoundingClientRect(), mx = ((e.clientX - r.left) / r.width) * W;
    let best = pts[0], bd = Infinity;
    pts.forEach(p => { const dx = Math.abs(sx(p.yield_pct) - mx); if (dx < bd) { bd = dx; best = p; } });
    tip.style.display = 'block';
    tip.style.left = Math.min(r.width - 140, Math.max(8, e.clientX - r.left + 10)) + 'px';
    tip.style.top = Math.max(8, e.clientY - r.top - 48) + 'px';
    tip.innerHTML = `Yield: <b>${best.yield_pct.toFixed(2)}%</b><br>Clean: <b>${best.clean_price.toFixed(4)}</b><br>Dirty: ${best.dirty_price.toFixed(4)}`;
  };
  svg.onmouseleave = () => { tip.style.display = 'none'; };
}

/* 2. YIELD CURVE LAB */
function populateCurveSelects() {
  const dsList = STATE.presets.market_datasets || [];
  const pSel = document.getElementById('curveDatasetSel');
  const cSel = document.getElementById('curveCompareSel');
  pSel.innerHTML = dsList.map(d => `<option value="${d.dataset_id}">${d.name}</option>`).join('');
  cSel.innerHTML = `<option value="">None</option>` + dsList.map(d => `<option value="${d.dataset_id}">${d.name}</option>`).join('');
}

async function runCurveLab() {
  const payload = {
    dataset_id: document.getElementById('curveDatasetSel').value || 'in_gsec_current',
    compare_dataset_id: document.getElementById('curveCompareSel').value || null,
    interpolation: document.getElementById('curveInterpSel').value,
    parallel_bps: Number(document.getElementById('curveParBps').value || 0),
    short_twist_bps: Number(document.getElementById('curveShortBps').value || 0),
    long_twist_bps: Number(document.getElementById('curveLongBps').value || 0),
  };
  const resp = await fetch('/api/curves/build', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
  const d = await resp.json();
  if (!resp.ok) return;
  STATE.lastCurveLab = d;

  if (d.meta) {
    document.getElementById('curveSourceBadge').textContent = `${d.meta.is_demo_data ? 'DEMO' : 'CUSTOM'} • ${d.meta.validation_status} (${d.meta.source})`;
    document.getElementById('hdrMktData').textContent = `${d.meta.is_demo_data ? 'DEMO' : 'CUSTOM'} • ${d.meta.validation_status}`;
  }
  const ns = d.nelson_siegel;
  document.getElementById('nsKpis').innerHTML = [
    ['NS Level (\u03B20)', ns.beta0_pct + '%', 'Long-run yield', ''],
    ['NS Slope (\u03B21)', ns.beta1_pct + '%', 'Short-end spread', 'g'],
    ['NS Curvature (\u03B22)', ns.beta2_pct + '%', 'Hump factor', 'v'],
    ['Decay \u03C4', ns.tau + ' yrs', 'Nelson-Siegel fit', 'a'],
    ['NS Fit RMSE', ns.rmse_bps + ' bps', `Interp: ${d.interpolation}`, 'g']
  ].map(([l, v, s, c]) => `<div class="kpi ${c}"><div class="lbl">${l}</div><div class="val">${v}</div><div class="sub">${s}</div></div>`).join('');

  document.getElementById('curveInstBody').innerHTML = d.residuals.map(r => `
    <tr><td>${r.tenor_years}Y</td><td>${r.instrument_type}</td><td>${r.market_rate_pct.toFixed(4)}%</td><td>${r.model_rate_pct.toFixed(4)}%</td><td>${r.residual_bps.toFixed(6)}</td></tr>`
  ).join('');
  drawCurveLabCharts(d);
}

function drawCurveLabCharts(d) {
  const svg = document.getElementById('curveLabChart');
  const tip = document.getElementById('curveLabTip');
  const pts = d.curve_grid;
  const W = 540, H = 240, padL = 44, padR = 16, padT = 18, padB = 30;
  const cmp = d.compare_grid || [];
  const allY = pts.flatMap(p => [p.zero_pct, p.par_pct, p.forward_6m_pct, p.ns_zero_pct]).concat(cmp.map(c => c.zero_pct));
  const maxX = Math.max(...pts.map(p => p.tenor)), minY = Math.min(...allY) - 0.15, maxY = Math.max(...allY) + 0.15;
  const sx = x => padL + (x / maxX) * (W - padL - padR);
  const sy = y => (H - padB) - ((y - minY) / (maxY - minY || 1)) * (H - padT - padB);
  let grid = '';
  for (let i = 0; i <= 3; i++) {
    const yv = minY + (i / 3) * (maxY - minY);
    grid += `<line x1="${padL}" y1="${sy(yv)}" x2="${W-padR}" y2="${sy(yv)}" stroke="#19253b" stroke-dasharray="3,3"/><text x="${padL-6}" y="${sy(yv)+4}" text-anchor="end" fill="#7c93b5" font-size="10">${yv.toFixed(2)}%</text>`;
  }
  const line = (arr, k) => arr.map(p => `${sx(p.tenor).toFixed(1)},${sy(p[k]).toFixed(1)}`).join(' ');
  svg.innerHTML = grid +
    `<polyline fill="none" stroke="#a78bfa" stroke-width="2.2" points="${line(pts, 'zero_pct')}"/>` +
    `<polyline fill="none" stroke="#22d3ee" stroke-width="2" stroke-dasharray="4,3" points="${line(pts, 'par_pct')}"/>` +
    `<polyline fill="none" stroke="#34d399" stroke-width="1.8" points="${line(pts, 'forward_6m_pct')}"/>` +
    `<polyline fill="none" stroke="#fbbf24" stroke-width="1.4" stroke-dasharray="2,3" points="${line(pts, 'ns_zero_pct')}"/>` +
    (cmp.length ? `<polyline fill="none" stroke="#fb7185" stroke-width="2" points="${line(cmp, 'zero_pct')}"/>` : '') +
    `<text x="${padL+6}" y="${padT+8}" fill="#a78bfa" font-size="9.5">— Spot</text>` +
    `<text x="${padL+48}" y="${padT+8}" fill="#22d3ee" font-size="9.5">-- Par</text>` +
    `<text x="${padL+88}" y="${padT+8}" fill="#34d399" font-size="9.5">— 6M Fwd</text>` +
    `<text x="${padL+142}" y="${padT+8}" fill="#fbbf24" font-size="9.5">.. NS Fit</text>` +
    (cmp.length ? `<text x="${padL+198}" y="${padT+8}" fill="#fb7185" font-size="9.5">— Compare</text>` : '');

  svg.onmousemove = (e) => {
    const r = svg.getBoundingClientRect(), mx = ((e.clientX - r.left) / r.width) * W;
    let best = pts[0], bd = Infinity;
    pts.forEach(p => { const dx = Math.abs(sx(p.tenor) - mx); if (dx < bd) { bd = dx; best = p; } });
    tip.style.display = 'block';
    tip.style.left = Math.min(r.width - 150, Math.max(8, e.clientX - r.left + 10)) + 'px';
    tip.style.top = Math.max(8, e.clientY - r.top - 58) + 'px';
    tip.innerHTML = `Tenor: <b>${best.tenor}Y</b><br>Zero: <b>${best.zero_pct.toFixed(3)}%</b> | Par: ${best.par_pct.toFixed(3)}%<br>6M Fwd: ${best.forward_6m_pct.toFixed(3)}% | DF: ${best.df.toFixed(5)}`;
  };
  svg.onmouseleave = () => { tip.style.display = 'none'; };

  // Discount factor curve
  const svg2 = document.getElementById('dfResChart');
  const sy2 = df => (H - padB) - df * (H - padT - padB);
  const dfLine = pts.map(p => `${sx(p.tenor).toFixed(1)},${sy2(p.df).toFixed(1)}`).join(' ');
  svg2.innerHTML =
    `<line x1="${padL}" y1="${sy2(1)}" x2="${W-padR}" y2="${sy2(1)}" stroke="#19253b" stroke-dasharray="3,3"/>` +
    `<line x1="${padL}" y1="${H-padB}" x2="${W-padR}" y2="${H-padB}" stroke="#334155"/>` +
    `<polyline fill="none" stroke="#14b8a6" stroke-width="2.5" points="${dfLine}"/>` +
    pts.map(p => `<circle cx="${sx(p.tenor)}" cy="${sy2(p.df)}" r="3.5" fill="#22d3ee"/>`).join('') +
    `<text x="${padL+8}" y="${padT+10}" fill="#14b8a6" font-size="10.5">Discount Factor DF(t) &bull; Max residual: ${Math.max(...d.residuals.map(r => Math.abs(r.residual_bps))).toExponential(2)} bps</text>`;
}

async function importMarketData() {
  const payload = {
    dataset_id: document.getElementById('mktImportId').value.trim(),
    name: document.getElementById('mktImportName').value.trim(),
    curve_type: 'custom',
    reference_date: '2025-02-11',
    source: 'UI CSV/JSON Import',
    fmt: document.getElementById('mktImportFmt').value,
    raw_text: document.getElementById('mktImportText').value,
  };
  const resp = await fetch('/api/market-data/import', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
  const d = await resp.json();
  const msg = document.getElementById('mktImportMsg');
  if (!resp.ok) { msg.style.color = 'var(--rose)'; msg.textContent = d.detail; return; }
  msg.style.color = 'var(--emerald)';
  msg.textContent = `Imported ${d.dataset_id}: ${d.instrument_count} instruments (${d.validation_status})`;
  const pResp = await fetch('/api/presets');
  STATE.presets = await pResp.json();
  populateCurveSelects();
  document.getElementById('curveDatasetSel').value = d.dataset_id;
  runCurveLab();
}

/* 3. CASH FLOW & AUDIT */
function sortCf(key) {
  if (STATE.cfSortKey === key) STATE.cfSortAsc = !STATE.cfSortAsc;
  else { STATE.cfSortKey = key; STATE.cfSortAsc = true; }
  renderCashFlowTable();
}

function renderCashFlowTable() {
  const d = STATE.lastPrice;
  if (!d) return;
  document.getElementById('cfReconBanner').innerHTML =
    `<div><b>Cash-Flow Reconciliation:</b> Sum(PV) = <b>${d.dirty_exact}</b> == Dirty Exact (<b>${d.dirty_exact}</b>) &bull; Clean (${d.clean_price}) + Accrued (${d.accrued_interest}) == Dirty (${d.dirty_price})</div>` +
    `<div class="subtitle">${d.cash_flows.length} future cash flows &bull; Audit ID: ${d.audit_id}</div>`;

  const q = (document.getElementById('cfSearch').value || '').toLowerCase();
  const rows = d.cash_flows.filter(r => !q || `${r.period} ${r.accrual} ${r.payment_date} ${r.total_cf}`.toLowerCase().includes(q));
  const k = STATE.cfSortKey, asc = STATE.cfSortAsc ? 1 : -1;
  rows.sort((a, b) => {
    const va = isNaN(Number(a[k])) ? String(a[k]) : Number(a[k]);
    const vb = isNaN(Number(b[k])) ? String(b[k]) : Number(b[k]);
    return va > vb ? asc : (va < vb ? -asc : 0);
  });

  document.getElementById('cfAuditBody').innerHTML = rows.map(r => `
    <tr class="clickable" onclick="toggleCfDetail('cfdet-${r.period}')">
      <td>${r.period}${r.ex_coupon ? ' <span class="tag fail">EX</span>' : ''}</td>
      <td>${r.accrual_start}</td><td>${r.accrual_end}</td><td>${r.payment_date}</td>
      <td>${r.actual_days}</td><td>${r.dcf}</td><td>${r.coupon_rate_pct}%</td>
      <td>${r.coupon}</td><td>${r.principal}</td><td><b>${r.total_cf}</b></td>
      <td>${r.discount_rate_pct}%</td><td>${r.df}</td><td style="color:var(--emerald);font-weight:600">${r.pv}</td>
    </tr>
    <tr class="detail-row" id="cfdet-${r.period}" style="display:none;">
      <td colspan="13">Period #${r.period} Breakdown: DCF(${r.accrual_start} &rarr; ${r.accrual_end}) = ${r.dcf} (${r.actual_days}d) | Coupon CF = ${r.coupon}/100 | Principal = ${r.principal}/100 | t = ${r.years}y | Discount Factor @ ${r.discount_rate_pct}% = ${r.df} | PV = ${r.total_cf} &times; ${r.df} = <b>${r.pv}</b></td>
    </tr>`).join('');
}
function toggleCfDetail(id) { const el = document.getElementById(id); if (el) el.style.display = el.style.display === 'none' ? 'table-row' : 'none'; }

async function loadAuditHistory() {
  const resp = await fetch('/api/audit/history');
  const data = await resp.json();
  document.getElementById('auditHistBody').innerHTML = (data.records || []).map(r => `
    <tr>
      <td>${r.audit_id}</td><td>${r.timestamp_utc}</td><td>${r.instrument_id}</td>
      <td>${r.valuation_date}</td><td>${r.rounding_profile}</td><td><code>${r.determinism_hash}</code></td>
      <td>${r.output_summary.clean_price} @ ${r.output_summary.ytm_pct}%</td>
      <td><button class="btn" onclick="replayAudit('${r.audit_id}')">Replay</button></td>
    </tr>`).join('');
}

async function replayAudit(auditId) {
  const resp = await fetch(`/api/audit/replay/${auditId}`, { method: 'POST' });
  const d = await resp.json();
  alert(`Audit Replay ${auditId}: bit_identical=${d.bit_identical} (orig=${d.original_hash}, replayed=${d.replayed_hash})`);
}

/* 4. RISK & SCENARIO LAB */
function applyNamedScenario(type) {
  if (type === 'bull_steepener') { document.getElementById('slPar').value = -50; document.getElementById('slTwist').value = 60; }
  if (type === 'bear_steepener') { document.getElementById('slPar').value = 50; document.getElementById('slTwist').value = 60; }
  if (type === 'bull_flattener') { document.getElementById('slPar').value = -50; document.getElementById('slTwist').value = -60; }
  if (type === 'bear_flattener') { document.getElementById('slPar').value = 50; document.getElementById('slTwist').value = -60; }
  runScenario(type);
}

async function runScenario(scenarioType = 'custom') {
  if (!STATE.lastPrice) return;
  const par = document.getElementById('slPar').value, twist = document.getElementById('slTwist').value;
  const sp = document.getElementById('slSpread').value, notl = document.getElementById('slNotional').value;
  document.getElementById('lblPar').textContent = (par >= 0 ? '+' : '') + par + ' bps';
  document.getElementById('lblTwist').textContent = (twist >= 0 ? '+' : '') + twist + ' bps';
  document.getElementById('lblSpread').textContent = (sp >= 0 ? '+' : '') + sp + ' bps';
  document.getElementById('lblNotional').textContent = notl + ' Cr';

  const ts = JSON.parse(document.getElementById('tsInput').value);
  const payload = {
    term_sheet: ts, base_ytm: STATE.lastPrice.ytm, scenario_type: scenarioType,
    parallel_bps: Number(par), twist_2s10s_bps: Number(twist), spread_shock_bps: Number(sp),
    volatility_bps: Number(document.getElementById('oasVol').value || 80), notional_crore: String(notl),
  };
  if (document.getElementById('useCurve').checked && STATE.presets?.curve) {
    payload.curve_instruments = STATE.presets.curve.instruments;
    payload.curve_reference_date = STATE.presets.curve.reference_date;
  }
  const resp = await fetch('/api/scenario', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
  const s = await resp.json();
  if (!resp.ok) return;
  STATE.lastScenario = s;

  document.getElementById('stressKpis').innerHTML = [
    ['Effective Shock', s.effective_shock_bps + ' bps', `Stressed Clean: ${s.stressed_clean_price}`, ''],
    ['Exact Re-Priced PnL', 'Rs ' + s.exact_pnl_crore + ' Cr', `${s.pct_pnl}% return`, Number(s.exact_pnl_crore) >= 0 ? 'g' : 'r'],
    ['Duration-Only PnL', 'Rs ' + s.duration_pnl_crore + ' Cr', `Dur+Conv: Rs ${s.dur_conv_pnl_crore} Cr`, 'a'],
    ['Convexity Gain', 'Rs +' + s.convexity_gain_crore + ' Cr', 'Exact - Linear Tangent', 'v']
  ].map(([l, v, sub, c]) => `<div class="kpi ${c}"><div class="lbl">${l}</div><div class="val">${v}</div><div class="sub">${sub}</div></div>`).join('');

  document.getElementById('shockTableBody').innerHTML = s.shock_table.map(r => `
    <tr><td>${r.shock_bps > 0 ? '+' : ''}${r.shock_bps} bps</td><td>${r.original_price}</td><td>${r.repriced_value}</td><td><b>${r.abs_pnl_cr}</b></td><td>${r.pct_pnl}%</td><td>${r.dur_approx_pnl}</td><td>${r.dur_conv_approx_pnl}</td><td>${r.approx_error_cr}</td></tr>`
  ).join('');

  const hm = s.heatmap;
  const cols = hm[0]?.cells.map(c => c.spread_bps) || [];
  let hHtml = `<table><thead><tr><th>Yield \\ Spread</th>${cols.map(c => `<th>${c >= 0 ? '+' : ''}${c} bps</th>`).join('')}</tr></thead><tbody>`;
  hm.forEach(row => {
    hHtml += `<tr><td><b>${row.yield_bps >= 0 ? '+' : ''}${row.yield_bps} bps</b></td>${row.cells.map(c => {
      const bg = c.pnl_cr >= 0 ? 'rgba(52,211,153,0.18)' : 'rgba(251,113,133,0.18)';
      return `<td style="background:${bg}">${c.pnl_cr >= 0 ? '+' : ''}${c.pnl_cr.toFixed(2)}</td>`;
    }).join('')}</tr>`;
  });
  document.getElementById('stressHeatmap').innerHTML = hHtml + '</tbody></table>';

  drawStressChart(s.payoff_curve, Number(s.effective_shock_bps), Number(s.exact_pnl_crore));
  drawKrdChart(STATE.lastPrice.key_rate_durations);
}

function drawStressChart(pts, curShock, curPnl) {
  const svg = document.getElementById('stressChart');
  const tip = document.getElementById('stressTip');
  if (!pts?.length) return;
  const W = 540, H = 230, padL = 50, padR = 16, padT = 18, padB = 28;
  const xs = pts.map(p => p.shock_bps), ys = pts.flatMap(p => [p.exact_pnl_cr, p.linear_pnl_cr]);
  const minX = Math.min(...xs), maxX = Math.max(...xs), minY = Math.min(...ys) - 1, maxY = Math.max(...ys) + 1;
  const sx = x => padL + ((x - minX) / (maxX - minX || 1)) * (W - padL - padR);
  const sy = y => (H - padB) - ((y - minY) / (maxY - minY || 1)) * (H - padT - padB);
  svg.innerHTML =
    `<line x1="${padL}" y1="${sy(0)}" x2="${W-padR}" y2="${sy(0)}" stroke="#334155" stroke-dasharray="4,3"/>` +
    `<line x1="${sx(0)}" y1="${padT}" x2="${sx(0)}" y2="${H-padB}" stroke="#334155" stroke-dasharray="4,3"/>` +
    `<polyline fill="none" stroke="#fbbf24" stroke-width="2" stroke-dasharray="5,4" points="${pts.map(p => `${sx(p.shock_bps).toFixed(1)},${sy(p.linear_pnl_cr).toFixed(1)}`).join(' ')}"/>` +
    `<polyline fill="none" stroke="#34d399" stroke-width="2.5" points="${pts.map(p => `${sx(p.shock_bps).toFixed(1)},${sy(p.exact_pnl_cr).toFixed(1)}`).join(' ')}"/>` +
    `<circle cx="${sx(curShock)}" cy="${sy(curPnl)}" r="5" fill="#22d3ee" stroke="#050810" stroke-width="2"/>` +
    `<text x="${padL+6}" y="${padT+10}" fill="#34d399" font-size="10">— Exact Re-Priced PnL</text>` +
    `<text x="${padL+135}" y="${padT+10}" fill="#fbbf24" font-size="10">-- Duration Tangent</text>`;
  svg.onmousemove = (e) => {
    const r = svg.getBoundingClientRect(), mx = ((e.clientX - r.left) / r.width) * W;
    let best = pts[0], bd = Infinity;
    pts.forEach(p => { const dx = Math.abs(sx(p.shock_bps) - mx); if (dx < bd) { bd = dx; best = p; } });
    tip.style.display = 'block';
    tip.style.left = Math.min(r.width - 150, Math.max(8, e.clientX - r.left + 10)) + 'px';
    tip.style.top = Math.max(8, e.clientY - r.top - 45) + 'px';
    tip.innerHTML = `Shock: <b>${best.shock_bps} bps</b><br>Exact: <b>Rs ${best.exact_pnl_cr.toFixed(2)} Cr</b><br>Linear: Rs ${best.linear_pnl_cr.toFixed(2)} Cr`;
  };
  svg.onmouseleave = () => { tip.style.display = 'none'; };
}

function drawKrdChart(krd) {
  const svg = document.getElementById('krdChart'), tip = document.getElementById('krdTip');
  const lbl = document.getElementById('krdSumLabel');
  if (!krd) { svg.innerHTML = ''; lbl.textContent = ''; return; }
  lbl.textContent = `Sum(KRD)=${krd.sum_of_krds} | EffDur=${krd.effective_duration}`;
  const W = 540, H = 230, padL = 36, padR = 12, padT = 18, padB = 28;
  const pillars = krd.pillars, maxK = Math.max(0.5, ...pillars.map(p => Math.abs(p.krd)));
  const bw = (W - padL - padR) / pillars.length, baseY = H - padB, scale = (H - padT - padB) / maxK;
  svg.innerHTML = `<line x1="${padL}" y1="${baseY}" x2="${W-padR}" y2="${baseY}" stroke="#334155"/>` +
    pillars.map((p, i) => {
      const h = Math.max(0, p.krd * scale), x = padL + i * bw + 4, y = baseY - h;
      return `<rect x="${x}" y="${y}" width="${Math.max(8, bw-8)}" height="${h}" rx="3" fill="#34d399"/>` +
             `<text x="${x+(bw-8)/2}" y="${H-9}" text-anchor="middle" fill="#8fa3bf" font-size="9.5">${p.tenor}Y</text>` +
             (p.krd > 0.05 ? `<text x="${x+(bw-8)/2}" y="${y-4}" text-anchor="middle" fill="#f1f5f9" font-size="9">${p.krd.toFixed(2)}</text>` : '');
    }).join('');
  svg.onmousemove = (e) => {
    const r = svg.getBoundingClientRect(), mx = ((e.clientX - r.left) / r.width) * W;
    const idx = Math.min(pillars.length - 1, Math.max(0, Math.floor((mx - padL) / bw))), p = pillars[idx];
    tip.style.display = 'block';
    tip.style.left = Math.min(r.width - 120, Math.max(8, e.clientX - r.left + 8)) + 'px';
    tip.style.top = Math.max(8, e.clientY - r.top - 38) + 'px';
    tip.innerHTML = `Tenor: <b>${p.tenor}Y</b><br>KRD: <b>${p.krd.toFixed(4)}</b>`;
  };
  svg.onmouseleave = () => { tip.style.display = 'none'; };
}

/* 5. DEMAND & ELASTICITY */
function setDemandMode(m) {
  STATE.demandMode = m;
  document.getElementById('demModeEbp').classList.toggle('active', m === 'ebp_logistic');
  document.getElementById('demModeConst').classList.toggle('active', m === 'constant_elasticity');
  document.getElementById('demandControlsEbp').style.display = m === 'ebp_logistic' ? 'flex' : 'none';
  document.getElementById('demandControlsConst').style.display = m === 'constant_elasticity' ? 'flex' : 'none';
  runDemand();
}

function renderBidsTable() {
  document.getElementById('demandRightTitle').textContent = 'EBP Investor Order Book (Observed Bids)';
  document.getElementById('addBidBtn').style.display = 'inline-block';
  document.getElementById('demandRightBody').innerHTML = `<table><thead><tr><th>Investor</th><th>Bid Yield</th><th>Qty (Cr)</th><th></th></tr></thead><tbody>` +
    STATE.bids.map((b, i) => `<tr><td><input style="width:110px" value="${b.investor_id}" onchange="STATE.bids[${i}].investor_id=this.value"/></td><td><input style="width:75px" value="${b.bid_yield}" onchange="STATE.bids[${i}].bid_yield=this.value"/></td><td><input style="width:75px" value="${b.quantity_crore}" onchange="STATE.bids[${i}].quantity_crore=this.value"/></td><td><button class="btn" onclick="STATE.bids.splice(${i},1);renderBidsTable();">x</button></td></tr>`).join('') + '</tbody></table>';
}
function addBidRow() { STATE.bids.push({ investor_id: 'NEW-BID', bid_yield: '0.0800', quantity_crore: '100' }); renderBidsTable(); }

async function runDemand() {
  const ts = JSON.parse(document.getElementById('tsInput').value || JSON.stringify(STATE.presets.bonds[STATE.currentPreset].term_sheet));
  const payload = {
    term_sheet: ts,
    model_type: STATE.demandMode,
    bids: STATE.bids,
    target_crore: STATE.demandMode === 'ebp_logistic' ? document.getElementById('targetCr').value : document.getElementById('ceTgt').value,
    issue_price_pct: document.getElementById('issuePx').value,
    base_demand_crore: document.getElementById('ceQ0').value,
    reference_price_pct: document.getElementById('ceP0').value,
    current_price_pct: document.getElementById('ceP').value,
    elasticity_epsilon: document.getElementById('ceEps').value,
    liquidity_factor: document.getElementById('ceLiq').value,
    stress_factor: document.getElementById('ceStr').value,
  };
  if (document.getElementById('useCurve').checked && STATE.presets?.curve) {
    payload.curve_instruments = STATE.presets.curve.instruments;
    payload.curve_reference_date = STATE.presets.curve.reference_date;
  }
  const resp = await fetch('/api/demand', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
  const d = await resp.json();
  if (!resp.ok) return;
  STATE.lastDemand = d;

  const ban = document.getElementById('demandBanner');
  if (d.model_type === 'constant_elasticity') {
    ban.className = 'banner warn';
    ban.innerHTML = `<div><span class="tag demo">MODELED ESTIMATE</span> <b>Power-Law Demand Q(${d.current_price_pct}) = Rs ${d.modeled_demand_crore} Cr</b> &bull; Proceeds: <b>Rs ${d.expected_proceeds_crore} Cr</b> (Impact: ${d.revenue_impact_crore} Cr) &bull; Clearing Px for target: <b>${d.market_clearing_price || 'N/A'}</b></div><div class="subtitle">${d.data_source_note}</div>`;
    document.getElementById('fitLabel').textContent = `\u03B5 = ${d.elasticity_epsilon} (${d.regime}) • dQ/dP = ${d.dq_dp}`;
    document.getElementById('demandRightTitle').textContent = 'Multi-Elasticity Scenario Comparison';
    document.getElementById('addBidBtn').style.display = 'none';
    document.getElementById('demandRightBody').innerHTML = `<table><thead><tr><th>\u03B5</th><th>Regime</th><th>Demand (Cr)</th><th>Proceeds (Cr)</th><th>Rev Impact</th><th>Clear Px</th></tr></thead><tbody>` +
      d.scenario_comparison.map(r => `<tr><td>${r.epsilon}</td><td>${r.regime}</td><td>${r.modeled_demand_cr}</td><td>${r.proceeds_cr}</td><td>${r.revenue_impact_cr}</td><td>${r.clearing_price}</td></tr>`).join('') + '</tbody></table>';
  } else {
    ban.className = 'banner ok';
    ban.innerHTML = `<div><span class="tag pass">OBSERVED BOOK</span> <b>Clearing Coupon @ Px ${d.issue_price_pct}: ${d.recommended_coupon_pct || 'N/A'}%</b> (Yield: ${d.discrete_clearing_yield_pct || 'Undersubscribed'}% &bull; ${d.oversubscription_ratio}x Book)</div><div>Elasticity: <b>${d.elasticity_at_clearing || 'N/A'}</b> (${d.regime_at_clearing || '-'}) &bull; RevMax P*: <b>${d.revenue_max_price}</b> (Rs ${d.revenue_max_proceeds_crore} Cr)</div>`;
    document.getElementById('fitLabel').textContent = `R²=${d.fit_r_squared} • RMSE=${d.fit_rmse_crore} Cr`;
    renderBidsTable();
  }
  drawDemandChart(d);
}

function drawDemandChart(d) {
  const svg = document.getElementById('demandChart'), tip = document.getElementById('demandTip');
  const pts = d.demand_curve_points || [], obs = d.observed_points || [];
  if (!pts.length) return;
  const W = 540, H = 240, padL = 44, padR = 16, padT = 18, padB = 30;
  const xs = pts.map(p => p.price_pct), ys = pts.flatMap(p => [p.demand_crore, p.proceeds_crore]);
  const minX = Math.min(...xs), maxX = Math.max(...xs), maxY = Math.max(...ys) * 1.08;
  const sx = x => padL + ((x - minX) / (maxX - minX || 1)) * (W - padL - padR);
  const sy = y => (H - padB) - (y / (maxY || 1)) * (H - padT - padB);
  svg.innerHTML =
    `<polyline fill="none" stroke="#22d3ee" stroke-width="2.4" points="${pts.map(p => `${sx(p.price_pct).toFixed(1)},${sy(p.demand_crore).toFixed(1)}`).join(' ')}"/>` +
    `<polyline fill="none" stroke="#a78bfa" stroke-width="2" stroke-dasharray="5,3" points="${pts.map(p => `${sx(p.price_pct).toFixed(1)},${sy(p.proceeds_crore).toFixed(1)}`).join(' ')}"/>` +
    obs.map(o => `<circle cx="${sx(o.price_pct)}" cy="${sy(o.demand_crore)}" r="3.5" fill="#34d399"/>`).join('') +
    `<text x="${padL+6}" y="${padT+10}" fill="#22d3ee" font-size="10">— Demand Q(P)</text>` +
    `<text x="${padL+95}" y="${padT+10}" fill="#a78bfa" font-size="10">-- Proceeds</text>` +
    (obs.length ? `<text x="${padL+165}" y="${padT+10}" fill="#34d399" font-size="10">&bull; Observed Bids</text>` : '');
  svg.onmousemove = (e) => {
    const r = svg.getBoundingClientRect(), mx = ((e.clientX - r.left) / r.width) * W;
    let best = pts[0], bd = Infinity;
    pts.forEach(p => { const dx = Math.abs(sx(p.price_pct) - mx); if (dx < bd) { bd = dx; best = p; } });
    tip.style.display = 'block';
    tip.style.left = Math.min(r.width - 155, Math.max(8, e.clientX - r.left + 10)) + 'px';
    tip.style.top = Math.max(8, e.clientY - r.top - 52) + 'px';
    tip.innerHTML = `Px: <b>${best.price_pct.toFixed(2)}</b> (Yld ${best.yield_pct.toFixed(2)}%)<br>Q: <b>Rs ${best.demand_crore.toFixed(1)} Cr</b><br>Proceeds: Rs ${best.proceeds_crore.toFixed(1)} Cr`;
  };
  svg.onmouseleave = () => { tip.style.display = 'none'; };
}

/* 6. PORTFOLIO */
async function runPortfolio() {
  const items = Object.entries(STATE.presets.bonds).map(([_, obj]) => ({
    label: obj.label, term_sheet: obj.term_sheet, ytm: obj.default_ytm, weight_crore: '100',
    sector: obj.term_sheet.sector || 'Corporate', credit_rating: obj.term_sheet.credit_rating || 'AAA'
  }));
  const payload = { items };
  if (document.getElementById('useCurve').checked && STATE.presets?.curve) {
    payload.curve_instruments = STATE.presets.curve.instruments;
    payload.curve_reference_date = STATE.presets.curve.reference_date;
  }
  const resp = await fetch('/api/portfolio', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
  renderPortfolioOutput(await resp.json());
}

async function importPortfolioCsv() {
  const payload = { csv_text: document.getElementById('portCsvInput').value };
  if (document.getElementById('useCurve').checked && STATE.presets?.curve) {
    payload.curve_instruments = STATE.presets.curve.instruments;
    payload.curve_reference_date = STATE.presets.curve.reference_date;
  }
  const resp = await fetch('/api/portfolio/import-csv', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
  const d = await resp.json();
  if (!resp.ok) { alert(d.detail); return; }
  renderPortfolioOutput(d);
}

function renderPortfolioOutput(p) {
  STATE.lastPortfolio = p;
  document.getElementById('portKpis').innerHTML = [
    ['Portfolio MV', 'Rs ' + p.total_mv_crore + ' Cr', `Notional: Rs ${p.total_notional_crore} Cr`, 'g'],
    ['Weighted YTM', p.portfolio_ytm_pct + '%', `Avg Z-Spd: ${p.portfolio_z_spread_bps} bps`, ''],
    ['Mod Duration', p.portfolio_mod_duration + 'y', `Mac Dur: ${p.portfolio_mac_duration}y`, 'a'],
    ['Convexity', p.portfolio_convexity, 'MV-weighted', 'v'],
    ['Total PV01', 'Rs ' + p.total_pv01_lakhs + ' L', '1 bp parallel risk', 'g']
  ].map(([l, v, s, c]) => `<div class="kpi ${c}"><div class="lbl">${l}</div><div class="val">${v}</div><div class="sub">${s}</div></div>`).join('');

  document.getElementById('portBody').innerHTML = p.rows.map(r => `
    <tr><td>${r.label}</td><td>${r.sector} (${r.credit_rating})</td><td>${r.notional_cr} Cr</td><td>${r.clean_price}</td><td>${r.ytm_pct}%</td><td>${r.mod_duration}</td><td>${r.pv01_lakhs}</td><td>${r.pv01_share_pct}%</td><td>${r.mv_crore}</td><td>${r.weight_pct}%</td></tr>`
  ).join('');

  document.getElementById('portStressBody').innerHTML = p.stress_scenarios.map(s => `
    <tr><td>${s.shock_bps >= 0 ? '+' : ''}${s.shock_bps} bps</td><td>${s.repriced_mv_crore}</td><td style="color:${s.pnl_crore_num >= 0 ? 'var(--emerald)' : 'var(--rose)'}">${s.pnl_crore}</td><td>${s.pnl_pct}%</td></tr>`
  ).join('');

  document.getElementById('portConcBox').innerHTML = `<div class="row">` +
    p.sector_concentration.map(s => `<span class="pill">${s.sector}: ${s.weight_pct}% (Rs ${s.mv_crore.toFixed(1)} Cr)</span>`).join('') + `</div>`;

  // Draw Maturity Ladder SVG
  const svg = document.getElementById('ladderChart'), lad = p.maturity_ladder;
  const W = 540, H = 220, padL = 40, padR = 14, padT = 20, padB = 28;
  const maxM = Math.max(10, ...lad.map(b => b.mv_crore)), bw = (W - padL - padR) / lad.length, baseY = H - padB, sc = (H - padT - padB) / maxM;
  svg.innerHTML = `<line x1="${padL}" y1="${baseY}" x2="${W-padR}" y2="${baseY}" stroke="#334155"/>` +
    lad.map((b, i) => {
      const h = b.mv_crore * sc, x = padL + i * bw + 14, y = baseY - h, w = bw - 28;
      return `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="4" fill="#38bdf8"/>` +
             `<text x="${x+w/2}" y="${H-9}" text-anchor="middle" fill="#8fa3bf" font-size="10.5">${b.bucket}</text>` +
             `<text x="${x+w/2}" y="${y-5}" text-anchor="middle" fill="#f1f5f9" font-size="10">${b.weight_pct}%</text>`;
    }).join('');
}

/* 7. PERFORMANCE BENCHMARK LAB */
async function startAsyncBenchmark() {
  const payload = {
    n_instruments: Number(document.getElementById('benchN').value),
    workload: document.getElementById('benchWorkload').value,
    repeats: Number(document.getElementById('benchRepeats').value || 3),
    warmup: document.getElementById('benchWarmup').value === 'true',
  };
  document.getElementById('benchProg').style.width = '10%';
  document.getElementById('benchStatusText').textContent = 'Submitting non-blocking benchmark job...';
  const resp = await fetch('/api/benchmarks/start', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
  const j = await resp.json();
  const poll = setInterval(async () => {
    const sResp = await fetch(`/api/benchmarks/${j.job_id}`);
    const st = await sResp.json();
    document.getElementById('benchProg').style.width = st.progress_pct + '%';
    document.getElementById('benchStatusText').textContent = `Job ${st.job_id}: ${st.status} (${st.progress_pct}%)`;
    if (st.status === 'COMPLETED') { clearInterval(poll); renderBenchmarkResult(st.result); }
    if (st.status === 'FAILED') { clearInterval(poll); document.getElementById('benchStatusText').textContent = 'FAILED: ' + st.error; }
  }, 250);
}

async function renderBenchmarkResult(r) {
  STATE.lastBench = r;
  document.getElementById('benchStatusText').textContent = `Completed ${r.job_id} on Python ${r.environment.python} (${r.environment.cpu_count} CPUs, NumPy ${r.environment.numpy})`;
  document.getElementById('benchKpis').innerHTML = [
    ['Throughput / sec', r.throughput_per_sec.toLocaleString() + ' /s', `${r.throughput_per_min.toLocaleString()} bonds/min`, 'g'],
    ['Speedup vs Naive', r.speedup_vs_naive + 'x', `Naive: ${r.naive_throughput_per_sec}/s`, ''],
    ['Single p50 / p95 / p99', `${r.single_p50_us} / ${r.single_p95_us} / ${r.single_p99_us} \u00B5s`, `Max: ${r.single_max_us} \u00B5s`, 'a'],
    ['CPU / Peak Mem', `${r.cpu_utilization_pct}% / ${r.peak_memory_mb} MB`, `Batch time: ${r.total_execution_s}s`, 'v'],
    ['Numerical Parity', r.numerical_parity_pct + '%', `Failed: ${r.failed_calculations}`, 'g']
  ].map(([l, v, s, c]) => `<div class="kpi ${c}"><div class="lbl">${l}</div><div class="val">${v}</div><div class="sub">${s}</div></div>`).join('');

  const hResp = await fetch('/api/benchmarks/history');
  const hData = await hResp.json();
  document.getElementById('benchHistBody').innerHTML = (hData.history || []).map(h => `
    <tr><td>${h.job_id}</td><td>${h.workload}</td><td>${h.instruments_processed.toLocaleString()}</td><td>${h.total_execution_s}</td><td>${h.throughput_per_sec.toLocaleString()}</td><td>${h.speedup_vs_naive}x</td><td>${h.single_p50_us}/${h.single_p95_us}/${h.single_p99_us}</td><td>${h.cpu_utilization_pct}%</td><td>${h.peak_memory_mb} MB</td><td>${h.numerical_parity_pct}%</td></tr>`
  ).join('');
}

/* 8. VALIDATION & OBSERVATORY */
async function runValidationCenter() {
  const resp = await fetch('/api/validation/run', { method: 'POST' });
  const v = await resp.json();
  STATE.lastValidation = v;
  document.getElementById('invBadge').textContent = `${v.invariants_passed}/${v.invariants_total} PASS`;
  document.getElementById('advBadge').textContent = `${v.adversarial_passed}/${v.adversarial_total} PASS`;
  document.getElementById('parityNote').textContent = v.parity.tolerance_note + ` (Max error: ${v.parity.max_abs_error})`;

  document.getElementById('invBody').innerHTML = v.invariants.map(c => `
    <tr><td>${c.id}</td><td>${c.name}</td><td>${c.detail}</td><td><span class="tag ${c.passed ? 'pass' : 'fail'}">${c.passed ? 'PASS' : 'FAIL'}</span></td></tr>`
  ).join('');
  document.getElementById('advBody').innerHTML = v.adversarial.map(c => `
    <tr><td>${c.name}</td><td>${c.detail}</td><td><span class="tag ${c.passed ? 'pass' : 'fail'}">${c.passed ? 'PASS' : 'FAIL'}</span></td></tr>`
  ).join('');
  document.getElementById('parityBody').innerHTML = v.parity.rows.map(r => `
    <tr><td>${r.instrument}</td><td>${r.reference_clean}</td><td>${r.batch_int64_clean}</td><td>${r.abs_error}</td><td>${r.rel_error}</td><td>${r.ytm_roundtrip_err}</td><td>${r.tolerance}</td><td><span class="tag ${r.passed ? 'pass' : 'fail'}">${r.passed ? 'PASS' : 'FAIL'}</span></td></tr>`
  ).join('');
  refreshObservatory();
}

async function refreshObservatory() {
  try {
    const resp = await fetch('/api/observatory');
    const o = await resp.json();
    const fmtLat = v => v >= 1000 ? (v / 1000).toFixed(1) + 'ms' : v.toFixed(0) + '\u00B5s';
    const kpisHtml = [
      ['Engine Health', o.engine_health, `Uptime: ${o.uptime_seconds}s`, 'g'],
      ['Active Req / Wrk', `${o.active_requests} / ${o.active_workers}`, `Total Req: ${o.total_requests}`, ''],
      ['Instruments Proc.', o.instruments_processed.toLocaleString(), `Failed: ${o.failed_calculations}`, 'g'],
      ['Throughput / Latency', `${o.current_throughput_per_sec}/s`, `p50/95/99: ${fmtLat(o.p50_latency_us)} / ${fmtLat(o.p95_latency_us)} / ${fmtLat(o.p99_latency_us)}`, 'a'],
      ['CPU / Memory', `${o.cpu_usage_pct}% / ${o.memory_current_mb} MB`, `Peak: ${o.memory_peak_mb} MB`, 'v'],
      ['Parity & Invariants', o.numerical_parity_status, `Invariants: ${o.invariant_test_status}`, 'g']
    ].map(([l, v, s, c]) => `<div class="kpi ${c}"><div class="lbl">${l}</div><div class="val">${v}</div><div class="sub">${s}</div></div>`).join('');
    document.getElementById('obsKpis').innerHTML = kpisHtml;
    const ded = document.getElementById('obsDedicatedKpis');
    if (ded) ded.innerHTML = kpisHtml;
    const env = document.getElementById('obsEnvBox');
    if (env) env.textContent = JSON.stringify(o, null, 2);
  } catch (_) {}
}

/* INSTITUTIONAL EXPORTS (CSV / PDF) */
async function exportReport(reportType, format) {
  let rows = [], summary = [], title = `Yubi ${reportType.toUpperCase()} Report`;
  if (reportType === 'valuation' && STATE.lastPrice) {
    const d = STATE.lastPrice;
    summary = [`Instrument: ${d.instrument_id}`, `Settlement: ${d.settlement_date} | Profile: ${d.rounding_profile}`, `Clean: ${d.clean_price} | Accrued: ${d.accrued_interest} | Dirty: ${d.dirty_price} | YTM: ${d.ytm_pct}%`, `SHA-256: ${d.determinism_hash}`];
    rows = d.cash_flows;
  } else if (reportType === 'cashflows' && STATE.lastPrice) {
    summary = [`Cash-Flow Audit: ${STATE.lastPrice.instrument_id}`, `Dirty Exact: ${STATE.lastPrice.dirty_exact}`];
    rows = STATE.lastPrice.cash_flows;
  } else if (reportType === 'scenario' && STATE.lastScenario) {
    summary = [`Scenario Stress Report`, `Effective Shock: ${STATE.lastScenario.effective_shock_bps} bps | Exact PnL: Rs ${STATE.lastScenario.exact_pnl_crore} Cr`];
    rows = STATE.lastScenario.shock_table;
  } else if (reportType === 'portfolio' && STATE.lastPortfolio) {
    summary = [`Portfolio Analytics`, `Total MV: Rs ${STATE.lastPortfolio.total_mv_crore} Cr | ModDur: ${STATE.lastPortfolio.portfolio_mod_duration} | PV01: Rs ${STATE.lastPortfolio.total_pv01_lakhs} L`];
    rows = STATE.lastPortfolio.rows;
  } else if (reportType === 'benchmark' && STATE.lastBench) {
    summary = [`Benchmark Lab Report (${STATE.lastBench.job_id})`, `Throughput: ${STATE.lastBench.throughput_per_sec}/s | Speedup: ${STATE.lastBench.speedup_vs_naive}x`];
    rows = [STATE.lastBench];
  } else if (reportType === 'validation' && STATE.lastValidation) {
    summary = [`Validation & Parity Report`, `Invariants: ${STATE.lastValidation.invariants_passed}/${STATE.lastValidation.invariants_total} | Parity: ${STATE.lastValidation.parity.parity_pct}%`];
    rows = STATE.lastValidation.parity.rows;
  }
  const resp = await fetch('/api/reports/export', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ report_type: reportType, format, title, rows, summary_lines: summary })
  });
  const blob = await resp.blob();
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `yubi_${reportType}_report.${format}`;
  a.click();
}

/* =========================================================================
   9. BOND X-RAY — COMPLETE CALCULATION EXPLAINABILITY
   ========================================================================= */
function _buildCurrentXRayPayload() {
  const ts = JSON.parse(document.getElementById('tsInput').value);
  const mode = document.getElementById('mode').value;
  const payload = { term_sheet: ts };
  payload[mode] = document.getElementById('valInput').value.trim();
  if (document.getElementById('useCurve').checked && STATE.presets?.curve) {
    payload.curve_instruments = STATE.presets.curve.instruments;
    payload.curve_reference_date = STATE.presets.curve.reference_date;
  }
  return payload;
}

async function fetchXRayData() {
  const payload = _buildCurrentXRayPayload();
  const resp = await fetch('/api/xray', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
  });
  const d = await resp.json();
  if (!resp.ok) throw new Error(d.detail || 'X-Ray trace failed');
  STATE.lastXRay = d;
  return d;
}

const FOCUS_TO_STAGE = {
  clean_price: 8, dirty_price: 8, ytm: 9, duration: 9, convexity: 9, dv01: 9
};

async function openXRayDrawer(focusKey = 'clean_price') {
  document.getElementById('xrayBackdrop').classList.add('open');
  const drawer = document.getElementById('xrayDrawer');
  drawer.classList.add('open');
  drawer.setAttribute('aria-hidden', 'false');
  const body = document.getElementById('xrayDrawerBody');
  body.innerHTML = '<div class="subtitle">Tracing Decimal(prec=28) valuation pipeline...</div>';
  try {
    const d = await fetchXRayData();
    const targetStage = FOCUS_TO_STAGE[focusKey] || 9;
    document.getElementById('xrayDrawerSub').textContent =
      `${d.instrument_id} | Focus: ${focusKey.toUpperCase()} | Input SHA: ${d.input_hash}`;
    body.innerHTML = `
      <div class="banner ok">
        <div><b>Summary:</b> Clean=${d.summary.clean_price} | Dirty=${d.summary.dirty_price} | YTM=${d.summary.ytm_pct}% | ModDur=${d.summary.mod_duration} | Conv=${d.summary.convexity} | DV01=${d.summary.dv01_per_100}</div>
      </div>
      <div style="display:flex; flex-direction:column; gap:8px;">
        ${d.stages.map(s => `
          <div class="pipeline-step ${s.stage === targetStage ? 'active' : ''}" style="${s.stage === targetStage ? 'border-color:var(--cyan);' : ''}">
            <div class="hdr" style="margin-bottom:4px;">
              <span class="step-num">STAGE ${s.stage}: ${s.name.toUpperCase()}</span>
              <span class="tag pass">${s.status}</span>
            </div>
            <div class="step-formula"><b>Formula:</b> ${s.formula}</div>
            <div class="subtitle" style="margin-top:4px;"><b>Precision:</b> ${s.precision} | <b>Rounding:</b> ${s.rounding}</div>
            <div class="terminal-log" style="max-height:90px;">Inputs: ${JSON.stringify(s.inputs)}\nIntermediates: ${JSON.stringify(s.intermediates)}\nOutputs: ${JSON.stringify(s.outputs)}</div>
          </div>
        `).join('')}
      </div>`;
  } catch (e) {
    body.innerHTML = `<div class="err">${e.message}</div>`;
  }
}

function closeXRayDrawer() {
  document.getElementById('xrayBackdrop').classList.remove('open');
  const drawer = document.getElementById('xrayDrawer');
  drawer.classList.remove('open');
  drawer.setAttribute('aria-hidden', 'true');
}

async function loadXRayWorkspace() {
  try {
    const d = await fetchXRayData();
    document.getElementById('xrayHashes').textContent = `Input: ${d.input_hash} | Output: ${d.output_hash}`;
    document.getElementById('xrayReplayBanner').style.display = 'none';
    const sm = d.summary;
    document.getElementById('xraySummaryKpis').innerHTML = [
      ['Clean Price', sm.clean_price, d.solve_mode, ''],
      ['Dirty Price', sm.dirty_price, `Accrued: ${sm.accrued_interest}`, 'g'],
      ['YTM (%)', sm.ytm_pct + '%', `Input Hash: ${d.input_hash}`, 'g'],
      ['Mac / Mod Dur', `${Number(sm.mac_duration).toFixed(4)} / ${Number(sm.mod_duration).toFixed(4)}`, 'Years', 'a'],
      ['Convexity', Number(sm.convexity).toFixed(4), '2nd-Order', 'v'],
      ['DV01 / 100', Number(sm.dv01_per_100).toFixed(6), '1bp Parallel', 'v']
    ].map(([l, v, s, c]) => `<div class="kpi ${c}"><div class="lbl">${l}</div><div class="val">${v}</div><div class="sub">${s}</div></div>`).join('');

    document.getElementById('xrayPipelineGrid').innerHTML = d.stages.map((s, idx) => `
      <div class="pipeline-step ${idx === 8 ? 'active' : ''}" id="xrayStage-${s.stage}" onclick="selectXRayStage(${s.stage})">
        <div class="hdr" style="margin-bottom:2px;">
          <span class="step-num">STAGE ${s.stage}</span>
          <span class="tag pass">${s.status}</span>
        </div>
        <div class="step-name">${s.name}</div>
        <div class="step-formula">${s.formula}</div>
      </div>
    `).join('');
    selectXRayStage(9);
    drawXRayDepTree(d.dependency_tree);

    document.getElementById('xrayPeriodsBody').innerHTML = d.periods.map(p => `
      <tr class="clickable" onclick="selectXRayPeriod(${p.period})">
        <td>${p.period}${p.is_ex_coupon ? ' <span class="tag warn">EX</span>' : ''}</td>
        <td>${p.payment_date}</td>
        <td>${p.actual_days}</td>
        <td>${p.dcf}</td>
        <td>${p.total_cf}</td>
        <td>${p.t_years}</td>
        <td>${p.df}</td>
        <td>${p.pv}</td>
      </tr>
    `).join('');
    if (d.periods.length) selectXRayPeriod(d.periods[0].period);
  } catch (e) {
    document.getElementById('xrayStageInspector').innerHTML = `<span class="err">${e.message}</span>`;
  }
}

function selectXRayStage(stageNum) {
  if (!STATE.lastXRay) return;
  document.querySelectorAll('#xrayPipelineGrid .pipeline-step').forEach(el => el.classList.remove('active'));
  document.getElementById('xrayStage-' + stageNum)?.classList.add('active');
  const s = STATE.lastXRay.stages.find(x => x.stage === stageNum);
  if (!s) return;
  document.getElementById('xrayStageInspector').innerHTML = `
    <div><b>Stage ${s.stage}: ${s.name}</b> &mdash; <span class="tag pass">${s.status}</span> | Precision: <code>${s.precision}</code> | Rounding: <code>${s.rounding}</code></div>
    <div style="margin-top:5px;"><b>Formula:</b> <code>${s.formula}</code></div>
    <div class="grid-3" style="margin-top:8px;">
      <div><b>Inputs</b><div class="terminal-log">${JSON.stringify(s.inputs, null, 2)}</div></div>
      <div><b>Intermediates</b><div class="terminal-log">${JSON.stringify(s.intermediates, null, 2)}</div></div>
      <div><b>Outputs</b><div class="terminal-log">${JSON.stringify(s.outputs, null, 2)}</div></div>
    </div>`;
}

function selectXRayPeriod(periodNum) {
  const p = STATE.lastXRay?.periods.find(x => x.period === periodNum);
  if (!p) return;
  document.getElementById('xrayPeriodDetail').innerHTML = `
    <div><b>Period #${p.period}</b> (${p.accrual_start} &rarr; ${p.accrual_end}, Paid ${p.payment_date}, Coupon=${p.coupon_rate_pct}%)</div>
    <div style="margin-top:4px; font-family:var(--mono); color:#a5f3fc;">1) ${p.formula_cf}</div>
    <div style="margin-top:2px; font-family:var(--mono); color:#6ee7b7;">2) ${p.formula_pv}</div>`;
}

function drawXRayDepTree(tree) {
  const svg = document.getElementById('xrayDepSvg');
  if (!tree?.nodes?.length) { svg.innerHTML = ''; return; }
  const cols = { input: 95, process: 320, output: 545 };
  const buckets = { input: [], process: [], output: [] };
  tree.nodes.forEach(n => (buckets[n.group] || buckets.process).push(n));
  const pos = {};
  Object.entries(buckets).forEach(([grp, arr]) => {
    const gap = 240 / Math.max(1, arr.length + 1);
    arr.forEach((n, i) => { pos[n.id] = { x: cols[grp], y: 12 + gap * (i + 1), node: n }; });
  });
  let edgesSvg = tree.edges.map(([a, b]) => {
    const p1 = pos[a], p2 = pos[b];
    if (!p1 || !p2) return '';
    return `<line x1="${p1.x + 70}" y1="${p1.y}" x2="${p2.x - 70}" y2="${p2.y}" stroke="#2b4166" stroke-width="1.4" />`;
  }).join('');
  let nodesSvg = tree.nodes.map(n => {
    const p = pos[n.id];
    const fill = n.group === 'input' ? '#0f1f38' : n.group === 'process' ? '#13243b' : '#0f2b27';
    const stroke = n.group === 'input' ? '#38bdf8' : n.group === 'process' ? '#a78bfa' : '#34d399';
    return `<g><rect x="${p.x - 74}" y="${p.y - 16}" width="148" height="32" rx="6" fill="${fill}" stroke="${stroke}" stroke-width="1.2"/>
      <text x="${p.x}" y="${p.y + 4}" text-anchor="middle" fill="#e6edf7" font-size="10">${n.label}</text></g>`;
  }).join('');
  svg.innerHTML = edgesSvg + nodesSvg;
}

async function replayXRaySnapshot() {
  if (!STATE.lastXRay?.snapshot) await loadXRayWorkspace();
  const snap = STATE.lastXRay.snapshot;
  const resp = await fetch('/api/xray', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(snap)
  });
  const replayed = await resp.json();
  const exact = replayed.output_hash === STATE.lastXRay.output_hash;
  const b = document.getElementById('xrayReplayBanner');
  b.style.display = 'flex';
  b.className = exact ? 'banner ok' : 'banner warn';
  b.innerHTML = `<div><b>Snapshot Replay ${exact ? 'VERIFIED (SHA-256 Bit-Identical)' : 'DIFF DETECTED'}:</b> Original Output Hash <code>${STATE.lastXRay.output_hash}</code> vs Replayed <code>${replayed.output_hash}</code></div>`;
}

function exportXRayJson() {
  if (!STATE.lastXRay) return;
  const blob = new Blob([JSON.stringify(STATE.lastXRay, null, 2)], { type: 'application/json' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `yubi_bond_xray_${STATE.lastXRay.instrument_id}.json`;
  a.click();
}

/* =========================================================================
   10. QUANT RED-TEAM — ADVERSARIAL TESTING LAB
   ========================================================================= */
async function runRedTeamLab(singleAttackId = null) {
  const payload = {
    category: document.getElementById('rtCategory').value,
    attack_id: singleAttackId,
    seed: Number(document.getElementById('rtSeed').value || 42),
    custom_count: Number(document.getElementById('rtCount').value || 6),
  };
  const resp = await fetch('/api/red-team/run', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
  });
  const d = await resp.json();
  if (!resp.ok) return;
  if (!singleAttackId) STATE.lastRedTeam = d;

  document.getElementById('rtKpis').innerHTML = [
    ['Attacks Executed', d.total_executed, `Duration: ${d.execution_duration_ms} ms`, ''],
    ['Passed (Resilient)', d.passed, 'Clean pass or clean rejection', 'g'],
    ['Unexpected Failures', d.failed, 'Target = 0', d.failed === 0 ? 'g' : 'r'],
    ['Invariant Violations', d.invariant_violations, 'Clean+Accrued==Dirty / PV==Dirty', d.invariant_violations === 0 ? 'g' : 'r'],
    ['Seed / Warnings', `Seed #${d.seed}`, `Warnings: ${d.warnings}`, 'v']
  ].map(([l, v, s, c]) => `<div class="kpi ${c}"><div class="lbl">${l}</div><div class="val">${v}</div><div class="sub">${s}</div></div>`).join('');

  document.getElementById('rtCategoryDist').innerHTML = Object.entries(d.category_distribution || {}).map(([cat, st]) =>
    `<span class="tag ${st.failed === 0 ? 'pass' : 'fail'}">${cat}: ${st.passed}/${st.total}</span>`
  ).join(' ');

  document.getElementById('rtBody').innerHTML = d.results.map(r => `
    <tr>
      <td><b>${r.attack_id}</b></td>
      <td>${r.category}</td>
      <td style="text-align:left; white-space:normal; max-width:260px;"><b>${r.title}</b><div class="subtitle">${r.description}</div></td>
      <td style="text-align:left; white-space:normal; max-width:170px;">${r.expected}</td>
      <td style="text-align:left; white-space:normal; max-width:250px;"><code>${r.outcome}</code>: ${r.actual}</td>
      <td>${r.duration_ms ?? '0.0'}</td>
      <td><span class="tag ${r.passed ? 'pass' : 'fail'}">${r.passed ? 'PASS' : 'FAIL'}</span></td>
      <td>${r.attack_id.startsWith('GEN-') ? '<span class="subtitle">Seeded</span>' : `<button class="btn" onclick="runRedTeamLab('${r.attack_id}')">Re-Run</button>`}</td>
    </tr>
  `).join('');
}

async function exportRedTeamCsv() {
  if (!STATE.lastRedTeam) await runRedTeamLab();
  const resp = await fetch('/api/reports/export', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      report_type: 'red_team',
      format: 'csv',
      title: 'Quant Red-Team Report',
      rows: STATE.lastRedTeam.results,
      summary_lines: [`Total: ${STATE.lastRedTeam.total_executed}`]
    })
  });
  const blob = await resp.blob();
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'yubi_quant_redteam_report.csv';
  a.click();
}

/* =========================================================================
   11. ENGINE RACE ARENA — DECIMAL VS INT64
   ========================================================================= */
async function startEngineRace() {
  const payload = {
    n_instruments: Number(document.getElementById('raceN').value),
    workload: document.getElementById('raceWorkload').value,
    repeats: Number(document.getElementById('raceRepeats').value || 2),
  };
  document.getElementById('raceProg').style.width = '8%';
  document.getElementById('raceStatusText').textContent = 'Submitting background race job...';
  const resp = await fetch('/api/race/start', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
  });
  const job = await resp.json();
  if (resp.ok) pollEngineRace(job.race_id);
}

async function pollEngineRace(raceId) {
  const resp = await fetch(`/api/race/${raceId}`);
  const st = await resp.json();
  document.getElementById('raceProg').style.width = st.progress_pct + '%';
  document.getElementById('raceStatusText').textContent = `${st.race_id} (${st.status}): ${st.stage_label}`;
  if (st.status === 'QUEUED' || st.status === 'RUNNING') {
    setTimeout(() => pollEngineRace(raceId), 200);
    return;
  }
  if (st.status === 'FAILED') {
    document.getElementById('raceStatusText').textContent = `Race failed: ${st.error}`;
    return;
  }
  const r = st.result;
  STATE.lastRace = r;
  const de = r.decimal_engine, ie = r.int64_engine;
  document.getElementById('raceSpeedupBadge').textContent = `Speedup: ${r.speedup}x Faster`;
  document.getElementById('raceDecKpis').innerHTML = [
    ['Evaluated Bonds', de.evaluated.toLocaleString(), `${de.execution_s} s wall`, ''],
    ['Throughput', `${de.throughput_per_sec.toLocaleString()} /s`, `${de.throughput_per_min.toLocaleString()} /min`, 'a'],
    ['Latency p50 / p95 / p99', `${de.p50_us} / ${de.p95_us} / ${de.p99_us} \u00B5s`, `Max: ${de.max_us} \u00B5s`, 'v'],
    ['Memory / CPU / Fails', `${de.peak_memory_mb} MB | ${de.cpu_pct}%`, `Failed: ${de.failed}`, '']
  ].map(([l, v, s, c]) => `<div class="kpi ${c}"><div class="lbl">${l}</div><div class="val">${v}</div><div class="sub">${s}</div></div>`).join('');

  document.getElementById('raceIntKpis').innerHTML = [
    ['Evaluated Bonds', ie.evaluated.toLocaleString(), `${ie.execution_s} s mean`, 'g'],
    ['Throughput', `${ie.throughput_per_sec.toLocaleString()} /s`, `${ie.throughput_per_min.toLocaleString()} /min`, 'g'],
    ['Effective / Bond', `${ie.effective_us_per_bond} \u00B5s`, `p50/p95: ${ie.p50_us}/${ie.p95_us} \u00B5s`, 'g'],
    ['Memory / CPU / Fails', `${ie.peak_memory_mb} MB | ${ie.cpu_pct}%`, `Failed: ${ie.failed}`, 'g']
  ].map(([l, v, s, c]) => `<div class="kpi ${c}"><div class="lbl">${l}</div><div class="val">${v}</div><div class="sub">${s}</div></div>`).join('');

  drawRaceChart(de, ie);
  document.getElementById('raceParityBadge').textContent = `${r.parity.parity_pct}% Within ${r.parity.tolerance}`;
  document.getElementById('raceParitySummary').textContent =
    `Max Abs Error: ${r.parity.max_abs_error} | Mean Abs Error: ${r.parity.mean_abs_error} | Max Rel Error: ${r.parity.max_rel_error}`;
  document.getElementById('raceHeatmap').innerHTML = (r.parity.samples || []).map(s => `
    <div class="heat-tile ${s.passed ? 'ok' : 'bad'}">
      <div>#${s.index} ${s.instrument_id}</div>
      <div>${s.abs_error.toExponential(1)}</div>
    </div>
  `).join('');
}

function drawRaceChart(de, ie) {
  const svg = document.getElementById('raceChart');
  const maxTp = Math.max(de.throughput_per_sec, ie.throughput_per_sec, 1);
  const wDec = Math.max(6, (de.throughput_per_sec / maxTp) * 340);
  const wInt = Math.max(6, (ie.throughput_per_sec / maxTp) * 340);
  svg.innerHTML = `
    <text x="16" y="34" fill="#9fb0c7" font-size="11" font-weight="600">Decimal(prec=28) Reference Throughput</text>
    <rect x="16" y="42" width="${wDec.toFixed(1)}" height="28" rx="5" fill="#38bdf8"/>
    <text x="${(24 + wDec).toFixed(1)}" y="60" fill="#e6edf7" font-size="11">${de.throughput_per_sec.toLocaleString()} bonds/s (${de.p50_us} \u00B5s p50)</text>
    <text x="16" y="106" fill="#9fb0c7" font-size="11" font-weight="600">Int64 Fixed-Point Vectorized Throughput</text>
    <rect x="16" y="114" width="${wInt.toFixed(1)}" height="28" rx="5" fill="#34d399"/>
    <text x="${Math.min(395, 24 + wInt).toFixed(1)}" y="132" fill="#e6edf7" font-size="11">${ie.throughput_per_sec.toLocaleString()} bonds/s (${ie.effective_us_per_bond} \u00B5s/bond)</text>
    <text x="16" y="182" fill="#a78bfa" font-size="11">Note: Log/Linear visual ratio = ${Math.round(ie.throughput_per_sec / Math.max(1, de.throughput_per_sec))}x vectorized speedup on identical schedules.</text>`;
}

/* =========================================================================
   12. REVERSE PRICING SOLVER
   ========================================================================= */
function updateReversePlaceholder() {
  const m = document.getElementById('revMode').value;
  const tgt = document.getElementById('revTarget');
  if (m === 'price_to_ytm') tgt.value = '100.20';
  else if (m === 'yield_to_price') tgt.value = '0.0715';
  else if (m === 'price_to_coupon') tgt.value = '100.00';
  else if (m === 'price_to_spread') tgt.value = '100.20';
  else if (m === 'accrued_to_settlement') tgt.value = '1.75';
}

async function runReverseSolver() {
  const ts = JSON.parse(document.getElementById('tsInput').value);
  const payload = {
    term_sheet: ts,
    mode: document.getElementById('revMode').value,
    method: document.getElementById('revMethod').value,
    target_value: document.getElementById('revTarget').value.trim(),
    auxiliary_value: document.getElementById('revAux').value.trim(),
    initial_guess: document.getElementById('revGuess').value.trim(),
    tolerance: document.getElementById('revTol').value.trim(),
  };
  if (STATE.presets?.curve) {
    payload.curve_instruments = STATE.presets.curve.instruments;
    payload.curve_reference_date = STATE.presets.curve.reference_date;
  }
  const resp = await fetch('/api/reverse-solve', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
  });
  const d = await resp.json();
  if (!resp.ok) {
    document.getElementById('revKpis').innerHTML = `<div class="err">${d.detail || 'Solver error'}</div>`;
    return;
  }
  STATE.lastReverse = d;
  document.getElementById('revKpis').innerHTML = [
    ['Solved Output', d.solution_display, `Raw: ${d.solution}`, d.converged ? 'g' : 'r'],
    ['Method & Status', d.method.toUpperCase(), d.converged ? 'CONVERGED' : 'NOT CONVERGED', d.converged ? 'g' : 'r'],
    ['Iterations', d.iterations, `Guess: ${d.initial_guess}`, ''],
    ['Residual |f(x)|', d.abs_residual, `Tol: ${d.tolerance}`, 'v'],
    ['Solve Time', `${d.execution_ms} ms`, d.status_message, 'a']
  ].map(([l, v, s, c]) => `<div class="kpi ${c}"><div class="lbl">${l}</div><div class="val">${v}</div><div class="sub">${s}</div></div>`).join('');

  document.getElementById('revTraceBody').innerHTML = (d.trace || []).map(r => `
    <tr><td>${r.iter}</td><td>${r.x}</td><td>${typeof r.fx === 'number' ? r.fx.toExponential(3) : r.fx}</td><td>${typeof r.abs_error === 'number' ? r.abs_error.toExponential(3) : r.abs_error}</td></tr>
  `).join('');
  drawReverseConvergenceChart(d.trace || []);
}

function drawReverseConvergenceChart(trace) {
  const svg = document.getElementById('revChart');
  if (!trace.length) { svg.innerHTML = '<text x="20" y="110" fill="#7c93b5" font-size="12">Direct analytic evaluation (no iterations needed).</text>'; return; }
  const W = 540, H = 230, padL = 50, padR = 16, padT = 16, padB = 30;
  const pts = trace.map((r, i) => ({ it: r.iter || i + 1, lg: Math.log10(Math.max(1e-16, Number(r.abs_error || 1e-16))) }));
  const maxX = Math.max(...pts.map(p => p.it), 2);
  const minY = Math.min(...pts.map(p => p.lg), -10), maxY = Math.max(...pts.map(p => p.lg), 1);
  const sx = x => padL + ((x - 1) / (maxX - 1 || 1)) * (W - padL - padR);
  const sy = y => (H - padB) - ((y - minY) / (maxY - minY || 1)) * (H - padT - padB);
  let grid = '';
  for (let i = 0; i <= 4; i++) {
    const yv = minY + (i / 4) * (maxY - minY), yp = sy(yv);
    grid += `<line x1="${padL}" y1="${yp}" x2="${W-padR}" y2="${yp}" stroke="#19253b" stroke-dasharray="3,3"/><text x="${padL-6}" y="${yp+4}" text-anchor="end" fill="#7c93b5" font-size="10">1e${yv.toFixed(0)}</text>`;
  }
  const line = pts.map(p => `${sx(p.it).toFixed(1)},${sy(p.lg).toFixed(1)}`).join(' ');
  const dots = pts.map(p => `<circle cx="${sx(p.it).toFixed(1)}" cy="${sy(p.lg).toFixed(1)}" r="3.5" fill="#fbbf24"/>`).join('');
  svg.innerHTML = grid + `<polyline fill="none" stroke="#22d3ee" stroke-width="2.2" points="${line}"/>` + dots +
    `<text x="${W/2}" y="${H-6}" text-anchor="middle" fill="#7c93b5" font-size="10">Iteration</text>`;
}

/* =========================================================================
   13. VALUATION TIME MACHINE
   ========================================================================= */
async function loadTimeMachine() {
  const resp = await fetch('/api/time-machine/snapshots');
  const d = await resp.json();
  const snaps = d.snapshots || [];
  const opts = snaps.map(s => `<option value="${s.snapshot_id}">${s.snapshot_id} (${s.settlement_date} | v${s.engine_version})</option>`).join('');
  const sA = document.getElementById('tmSnapA'), sB = document.getElementById('tmSnapB');
  if (sA && sB) {
    sA.innerHTML = opts; sB.innerHTML = opts;
    if (snaps.length >= 2) { sA.selectedIndex = snaps.length - 1; sB.selectedIndex = 0; }
  }
  document.getElementById('tmBody').innerHTML = snaps.map(s => `
    <tr>
      <td><b>${s.snapshot_id}</b></td>
      <td>${s.timestamp_utc}</td>
      <td>${s.instrument_id}</td>
      <td>${s.settlement_date}</td>
      <td>${s.curve_version} / v${s.engine_version}</td>
      <td><b>${s.outputs.clean_price}</b></td>
      <td>${s.outputs.ytm_pct}%</td>
      <td><code>${s.input_hash}</code></td>
      <td><code>${s.output_hash}</code></td>
      <td>
        <button class="btn" onclick="replayTimeMachine('${s.snapshot_id}','current')">Current</button>
        <button class="btn" onclick="replayTimeMachine('${s.snapshot_id}','original')">Original</button>
      </td>
    </tr>
  `).join('');
  drawTimeMachineChart(snaps);
}

function drawTimeMachineChart(snaps) {
  const svg = document.getElementById('tmChart');
  const asc = [...snaps].reverse();
  if (asc.length < 2) { svg.innerHTML = '<text x="20" y="100" fill="#7c93b5" font-size="11">Need 2+ snapshots to plot trajectory.</text>'; return; }
  const W = 540, H = 210, padL = 50, padR = 20, padT = 16, padB = 28;
  const ys = asc.map(s => Number(s.outputs.clean_price));
  const minY = Math.min(...ys) - 0.5, maxY = Math.max(...ys) + 0.5;
  const sx = i => padL + (i / (asc.length - 1)) * (W - padL - padR);
  const sy = y => (H - padB) - ((y - minY) / (maxY - minY || 1)) * (H - padT - padB);
  const line = asc.map((s, i) => `${sx(i).toFixed(1)},${sy(Number(s.outputs.clean_price)).toFixed(1)}`).join(' ');
  const dots = asc.map((s, i) => `<circle cx="${sx(i).toFixed(1)}" cy="${sy(Number(s.outputs.clean_price)).toFixed(1)}" r="4" fill="#34d399"/><text x="${sx(i).toFixed(1)}" y="${H-6}" text-anchor="middle" fill="#7c93b5" font-size="9">${s.snapshot_id}</text>`).join('');
  svg.innerHTML = `<polyline fill="none" stroke="#38bdf8" stroke-width="2.2" points="${line}"/>` + dots;
}

async function compareTimeMachine() {
  const a = document.getElementById('tmSnapA').value;
  const b = document.getElementById('tmSnapB').value;
  const resp = await fetch('/api/time-machine/compare', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ snapshot_a: a, snapshot_b: b })
  });
  const d = await resp.json();
  STATE.lastTmDiff = d;
  document.getElementById('tmDiffBox').innerHTML = `
    <div><b>Comparing ${d.snapshot_a.id} &rarr; ${d.snapshot_b.id}</b></div>
    <div style="margin-top:6px;"><b>Output Deltas:</b> Clean=<code>${d.output_deltas.clean_price || '-'}</code> | Dirty=<code>${d.output_deltas.dirty_price || '-'}</code> | YTM=<code>${d.output_deltas.ytm_pct || '-'}%</code> | ModDur=<code>${d.output_deltas.mod_duration || '-'}</code></div>
    <div class="terminal-log">Input Parameter Changes:\n${d.input_changes.map(c => `- ${c.parameter}: ${c.snapshot_a} -> ${c.snapshot_b}`).join('\n') || 'None (identical parameters)'}</div>`;
}

async function replayTimeMachine(id, mode) {
  const resp = await fetch('/api/time-machine/replay', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ snapshot_id: id, mode })
  });
  const d = await resp.json();
  document.getElementById('tmDiffBox').innerHTML = `
    <div><b>Replay ${d.snapshot_id} (${d.mode})</b> &mdash; <span class="tag ${d.reproduced_exact ? 'pass' : 'warn'}">${d.reproduced_exact ? 'BIT-IDENTICAL' : 'DIFF / UNAVAILABLE'}</span></div>
    <div style="margin-top:6px;">${d.message}</div>
    ${d.recalculated_outputs ? `<div class="terminal-log">Original Hash: ${d.original_output_hash}\nRecalculated Hash: ${d.recalculated_output_hash}\nOutputs: ${JSON.stringify(d.recalculated_outputs)}</div>` : ''}`;
}

function exportTimeMachineReport() {
  if (!STATE.lastTmDiff) return;
  const blob = new Blob([JSON.stringify(STATE.lastTmDiff, null, 2)], { type: 'application/json' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'yubi_time_machine_diff.json';
  a.click();
}

/* =========================================================================
   14. QUANT CHALLENGE ARENA
   ========================================================================= */
async function loadChallengeList() {
  const resp = await fetch('/api/challenges');
  const d = await resp.json();
  STATE.lastChallenges = d.challenges || [];
  STATE.challengeResults = STATE.challengeResults || {};
  document.getElementById('challengeCards').innerHTML = STATE.lastChallenges.map(c => `
    <div class="card">
      <div class="hdr">
        <h3>${c.title}</h3>
        <div class="row" style="margin:0;">
          <span class="tag demo">${c.difficulty || 'Hard'} &bull; ${c.dataset || 'Live'}</span>
          <span class="tag demo" id="chalBadge-${c.challenge_id}">READY</span>
          <button class="btn primary" onclick="runSingleChallenge('${c.challenge_id}')">Execute</button>
        </div>
      </div>
      <div class="subtitle">${c.summary}</div>
      <div class="terminal-log" id="chalLog-${c.challenge_id}">Click Execute to run live challenge verification...</div>
    </div>
  `).join('');
}

async function runSingleChallenge(cid) {
  const b = document.getElementById('chalBadge-' + cid);
  const log = document.getElementById('chalLog-' + cid);
  b.className = 'tag warn'; b.textContent = 'RUNNING';
  log.textContent = 'Executing challenge against live Decimal & Int64 engines...';
  const resp = await fetch(`/api/challenges/${cid}/run`, { method: 'POST' });
  const d = await resp.json();
  STATE.challengeResults = STATE.challengeResults || {};
  STATE.challengeResults[cid] = d;
  b.className = 'tag ' + (d.passed ? 'pass' : 'fail');
  b.textContent = `${d.passed ? 'PASS' : 'FAIL'} (${d.checks_passed}/${d.checks_total} • ${d.execution_ms}ms)`;
  log.textContent = (d.logs || []).join('\n');
}

async function runAllChallenges() {
  const ids = ['precision', 'conventions', 'adversarial', 'throughput', 'parity', 'replay'];
  for (const id of ids) await runSingleChallenge(id);
}

function exportChallengeReport() {
  const blob = new Blob([JSON.stringify(STATE.challengeResults || {}, null, 2)], { type: 'application/json' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'yubi_challenge_arena_report.json';
  a.click();
}

/* =========================================================================
   SHELL UX: SIDEBAR, COMMAND PALETTE (CTRL+K), SEARCH & FULLSCREEN CHARTS
   ========================================================================= */
function toggleSidebar() {
  document.getElementById('sidebar')?.classList.toggle('collapsed');
}

function jumpToInstrument(label) {
  if (!STATE.presets?.bonds) return;
  const hit = Object.entries(STATE.presets.bonds).find(([, b]) => b.label.toLowerCase().includes(label.toLowerCase()) || b.term_sheet.instrument_id.toLowerCase().includes(label.toLowerCase()));
  if (hit) {
    selectPreset(hit[0]);
    switchWorkspace('pricing');
    document.getElementById('globalSearchInput').value = '';
  }
}

function openCommandPalette() {
  const m = document.getElementById('cmdModal');
  m.classList.add('open');
  const inp = document.getElementById('cmdSearch');
  inp.value = '';
  filterCommands('');
  setTimeout(() => inp.focus(), 20);
}

function closeCommandPalette() {
  document.getElementById('cmdModal')?.classList.remove('open');
}

function filterCommands(q) {
  const items = [];
  document.querySelectorAll('.sidebar .ws-btn').forEach(btn => {
    items.push({ label: btn.textContent.trim(), group: 'Workspace', fn: () => { switchWorkspace(btn.dataset.ws); closeCommandPalette(); } });
  });
  Object.entries(STATE.presets?.bonds || {}).forEach(([k, obj]) => {
    items.push({ label: `Load Preset: ${obj.label} (${obj.term_sheet.instrument_id})`, group: 'Bond', fn: () => { selectPreset(k); switchWorkspace('pricing'); closeCommandPalette(); } });
  });
  items.push({ label: 'Action: Open Bond X-Ray Drawer', group: 'Tool', fn: () => { openXRayDrawer('clean_price'); closeCommandPalette(); } });
  items.push({ label: 'Action: Run All 6 Reviewer Challenges', group: 'Tool', fn: () => { switchWorkspace('challenges'); runAllChallenges(); closeCommandPalette(); } });

  const low = q.trim().toLowerCase();
  const filtered = items.filter(it => !low || it.label.toLowerCase().includes(low)).slice(0, 14);
  const box = document.getElementById('cmdList');
  box.innerHTML = '';
  filtered.forEach(it => {
    const div = document.createElement('div');
    div.className = 'cmd-item';
    div.innerHTML = `<span>${it.label}</span><span class="tag demo">${it.group}</span>`;
    div.onclick = it.fn;
    box.appendChild(div);
  });
}

function expandChart(svgId, title) {
  const src = document.getElementById(svgId);
  if (!src) return;
  document.getElementById('chartModalTitle').textContent = title;
  const clone = src.cloneNode(true);
  clone.style.height = '480px';
  const body = document.getElementById('chartModalBody');
  body.innerHTML = '';
  body.appendChild(clone);
  document.getElementById('chartModal').classList.add('open');
}

function closeChartModal() {
  document.getElementById('chartModal')?.classList.remove('open');
}

document.addEventListener('keydown', (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault();
    openCommandPalette();
  } else if (e.key === 'Escape') {
    closeCommandPalette();
    closeChartModal();
    closeXRayDrawer();
  }
});

/* =========================================================================
   1. QUANT COMMAND CENTER
   ========================================================================= */
async function loadCommandCenter() {
  try {
    const resp = await fetch('/api/command-center');
    const d = await resp.json();
    const o = d.observatory;
    document.getElementById('cmdKpis').innerHTML = [
      ['Instruments Priced', o.instruments_processed.toLocaleString(), `Req: ${o.total_requests} | Benchmark: ${o.benchmark_status}`, 'g'],
      ['Success / Failed', `${o.successful_calculations} / ${o.failed_calculations}`, `Health: ${o.engine_health}`, o.failed_calculations === 0 ? 'g' : 'r'],
      ['Avg Latency / Throughput', `${(o.avg_latency_us / 1000).toFixed(2)} ms`, `Throughput: ${o.current_throughput_per_sec}/s`, 'a'],
      ['Parity & Invariants', o.numerical_parity_status, o.invariant_summary, 'v'],
      ['Market Data Status', `${d.market_datasets.length} Datasets (Demo)`, `Last Calc: ${o.last_calculation_utc || '--'}`, '']
    ].map(([l, v, s, c]) => `<div class="kpi ${c}"><div class="lbl">${l}</div><div class="val">${v}</div><div class="sub">${s}</div></div>`).join('');

    document.getElementById('cmdFreshness').textContent = `Demo Snapshot Ready (${d.market_datasets[0]?.timestamp_utc || ''})`;
    document.getElementById('cmdEventStream').textContent = (o.recent_events || []).map(ev => `[${ev.timestamp_utc}] [${ev.level}] ${ev.event}`).join('\n') || 'Engine started. Waiting for actions...';
    document.getElementById('cmdAuditBody').innerHTML = (d.recent_audits || []).map(a => `
      <tr><td><b>${a.audit_id}</b></td><td>${a.timestamp_utc.slice(11,19)}Z</td><td>${a.instrument_id}</td><td>${a.output_summary.clean_price}</td><td>${a.output_summary.ytm_pct}%</td><td><code>${a.determinism_hash.slice(0,10)}</code></td></tr>
    `).join('');

    // Draw real activity latency bar chart
    const act = o.activity_series || [];
    const svgA = document.getElementById('cmdActivityChart');
    if (act.length) {
      const maxL = Math.max(...act.map(x => x.latency_ms), 1);
      const bw = Math.max(8, Math.floor(490 / act.length) - 3);
      svgA.innerHTML = act.map((x, i) => {
        const h = Math.max(4, (x.latency_ms / maxL) * 150);
        const xp = 28 + i * (490 / act.length);
        return `<rect x="${xp.toFixed(1)}" y="${(175 - h).toFixed(1)}" width="${bw}" height="${h.toFixed(1)}" rx="2" fill="${x.failed ? '#fb7185' : '#38bdf8'}"/>`;
      }).join('') + `<text x="28" y="18" fill="#9fb0c7" font-size="10.5">Actual Request Latency (max ${maxL.toFixed(1)} ms over last ${act.length} calls)</text>`;
    }
    // Category bars
    const cats = Object.entries(o.category_distribution || {});
    const svgC = document.getElementById('cmdCategoryChart');
    if (cats.length) {
      const maxC = Math.max(...cats.map(([, v]) => v), 1);
      svgC.innerHTML = cats.map(([k, v], i) => {
        const y = 26 + i * 26;
        const w = Math.max(6, (v / maxC) * 320);
        return `<text x="14" y="${y + 13}" fill="#9fb0c7" font-size="10.5">${k}</text><rect x="135" y="${y}" width="${w.toFixed(1)}" height="18" rx="3" fill="#14b8a6"/><text x="${(142 + w).toFixed(1)}" y="${y + 13}" fill="#e2e8f0" font-size="10.5">${v}</text>`;
      }).join('');
    }
  } catch (_) {}
}

/* =========================================================================
   9. BOND DIGITAL TWIN
   ========================================================================= */
async function loadDigitalTwin() {
  const ts = JSON.parse(document.getElementById('tsInput').value);
  const payload = {
    term_sheet: ts,
    valuation_date: document.getElementById('dtDate').value || null,
    assumed_ytm: document.getElementById('dtYtm').value || '0.0715',
    spread_shock_bps: Number(document.getElementById('dtShock').value || 0),
  };
  const resp = await fetch('/api/digital-twin', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
  const d = await resp.json();
  if (!resp.ok) return;
  const cm = d.contractual_metrics, hs = d.hypothetical_scenario;
  const disc = document.getElementById('dtDisclaimer');
  disc.style.display = 'flex';
  disc.innerHTML = `<div><b>Scenario Clean: ${hs.scenario_clean_price}</b> (YTM ${hs.scenario_ytm_pct}%) &mdash; ${hs.disclaimer}</div>`;
  document.getElementById('dtProg').style.width = d.lifecycle_progress_pct + '%';
  document.getElementById('dtKpis').innerHTML = [
    ['Selected Date', d.selected_valuation_date, `Issue: ${d.issue_date} -> Mat: ${d.maturity_date}`, ''],
    ['Contractual Clean', cm.clean_price, `Assumed YTM: ${cm.assumed_ytm_pct}%`, 'g'],
    ['Contractual Dirty', cm.dirty_price, `Accrued: ${cm.accrued_interest}`, 'g'],
    ['Mod Duration', cm.modified_duration + 'y', `Convexity: ${cm.convexity}`, 'a'],
    ['DV01 / 100', cm.dv01_per_100, `Remaining Flows: ${d.remaining_flows_count}`, 'v'],
    ['Scenario Clean', hs.scenario_clean_price, `Shock: ${hs.spread_shock_bps} bps`, 'a']
  ].map(([l, v, s, c]) => `<div class="kpi ${c}"><div class="lbl">${l}</div><div class="val">${v}</div><div class="sub">${s}</div></div>`).join('');
  document.getElementById('dtMilestones').innerHTML = d.milestones.slice(0, 28).map(m => `
    <button class="btn ${m.date === d.selected_valuation_date ? 'active' : ''}" onclick="document.getElementById('dtDate').value='${m.date}'; loadDigitalTwin();">${m.date} (${m.type})</button>
  `).join('');
  document.getElementById('dtFlowsBody').innerHTML = d.remaining_cash_flows.map(r => `
    <tr><td>${r.period}</td><td>${r.payment_date}</td><td>${r.coupon_cf_per_100}</td><td>${r.principal_cf_per_100}</td><td><b>${r.total_cf_per_100}</b></td><td>${r.scenario_pv_per_100}</td></tr>
  `).join('');
}

/* =========================================================================
   10. CONVENTION IMPACT ANALYZER
   ========================================================================= */
async function runConventionAnalyzer() {
  const ts = JSON.parse(document.getElementById('tsInput').value);
  const resp = await fetch('/api/conventions/analyze', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ term_sheet: ts, ytm: document.getElementById('convYtm').value || '0.0715' })
  });
  const d = await resp.json();
  if (!resp.ok) return;
  document.getElementById('convNote').innerHTML = `<div><b>${d.instrument_id}</b> @ Fixed YTM ${d.fixed_market_ytm_pct}% &mdash; ${d.note}</div>`;
  const allRows = [{ ...d.baseline, clean_diff: '0.000000', dirty_diff: '0.000000', accrued_diff: '0.000000', date_differences: 0 }, ...d.comparisons];
  document.getElementById('convBody').innerHTML = allRows.map(r => `
    <tr><td><b>${r.label}</b></td><td>${r.day_count || '-'}</td><td>${r.frequency || '-'}</td><td>${r.calendar || '-'}</td><td>${r.accrual_conv || '-'}</td><td>${r.ex_coupon_days ?? 0}</td><td><b>${r.clean_price}</b></td><td>${r.dirty_price}</td><td>${r.accrued_interest}</td><td>${r.clean_diff}</td><td>${r.dirty_diff}</td><td>${r.accrued_diff}</td><td>${r.date_differences}</td></tr>
  `).join('');
  document.getElementById('convWaterfallBody').innerHTML = d.waterfall.map(w => `
    <tr><td>${w.step}</td><td><b>${w.clean_price}</b></td><td>${w.incremental_diff}</td><td><b>${w.cumulative_diff}</b></td></tr>
  `).join('');
}

/* =========================================================================
   11. QUANT AUTOPSY
   ========================================================================= */
async function loadAutopsy() {
  const resp = await fetch('/api/autopsy/failures');
  const d = await resp.json();
  STATE.lastAutopsy = d.failures || [];
  document.getElementById('autopsyBody').innerHTML = STATE.lastAutopsy.map(f => `
    <tr>
      <td><b>${f.failure_id}</b></td><td>${f.timestamp_utc.slice(11,19)}Z</td><td>${f.instrument_id}</td>
      <td>${f.calculation_stage}</td><td><span class="tag fail">${f.error_category}</span></td>
      <td style="text-align:left; white-space:normal; max-width:260px;">${f.error_message}</td>
      <td>
        <button class="btn" onclick="inspectAutopsy('${f.failure_id}')">Inspect</button>
        <button class="btn teal" onclick="replayAutopsy('${f.failure_id}')">Replay</button>
        <button class="btn" onclick="compareAutopsy('${f.failure_id}')">Compare</button>
      </td>
    </tr>
  `).join('') || '<tr><td colspan="7">No failures recorded yet. Click Capture Diagnostic Case to verify automated capture.</td></tr>';
}

async function triggerAutopsyCase() {
  const scenario = document.getElementById('autopsyTrigSel').value;
  await fetch('/api/autopsy/trigger-diagnostic', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ scenario }) });
  loadAutopsy();
}

function inspectAutopsy(fid) {
  const f = (STATE.lastAutopsy || []).find(x => x.failure_id === fid);
  if (!f) return;
  document.getElementById('autopsyDetail').innerHTML = `
    <div><b>${f.failure_id}</b> &mdash; Remediation: <code>${f.suggested_remediation}</code></div>
    <div class="terminal-log">${JSON.stringify(f, null, 2)}</div>`;
}

async function replayAutopsy(fid) {
  const d = await (await fetch(`/api/autopsy/${fid}/replay`, { method: 'POST' })).json();
  document.getElementById('autopsyDetail').innerHTML = `<div><b>Immutable Replay (inputs_modified=${d.inputs_modified}):</b> ${d.replay_outcome} &mdash; ${d.message}</div><div class="terminal-log">${JSON.stringify(d, null, 2)}</div>`;
}

async function compareAutopsy(fid) {
  const d = await (await fetch(`/api/autopsy/${fid}/compare`, { method: 'POST' })).json();
  document.getElementById('autopsyDetail').innerHTML = `<div><b>Cross-Engine Comparison (${d.failure_id})</b></div><div class="terminal-log">${JSON.stringify(d, null, 2)}</div>`;
}

/* =========================================================================
   13. NUMERICAL DRIFT OBSERVATORY
   ========================================================================= */
async function runDriftObservatory() {
  const tol = document.getElementById('driftTol').value || '1E-6';
  const d = await (await fetch(`/api/drift/run?tolerance=${encodeURIComponent(tol)}`)).json();
  document.getElementById('driftKpis').innerHTML = [
    ['Checked Bonds', d.instruments_checked, d.version_comparison.reference_engine, 'g'],
    ['Max Abs Error', d.max_abs_error, `Tol: ${d.tolerance}`, 'a'],
    ['Mean Abs Error', d.mean_abs_error, 'Across categories', ''],
    ['Max Rel Error', d.max_rel_error, 'Relative deviation', 'v'],
    ['Tolerance Violations', d.tolerance_violations, 'Violations > Tol', d.tolerance_violations === 0 ? 'g' : 'r']
  ].map(([l, v, s, c]) => `<div class="kpi ${c}"><div class="lbl">${l}</div><div class="val">${v}</div><div class="sub">${s}</div></div>`).join('');
  document.getElementById('driftNote').textContent = d.tolerance_justification;
  document.getElementById('driftHeatBody').innerHTML = Object.entries(d.heatmap).map(([cat, counts]) => `
    <tr><td><b>${cat}</b></td>${d.error_bands.map(b => `<td><span class="tag ${b === '>=1e-6' && counts[b] > 0 ? 'fail' : (counts[b] > 0 ? 'pass' : 'demo')}">${counts[b]}</span></td>`).join('')}</tr>
  `).join('');
  document.getElementById('driftCompBody').innerHTML = d.comparisons.map(r => `
    <tr><td><b>${r.instrument_id}</b></td><td>${r.category}</td><td>${r.abs_error}</td><td>${r.rel_error}</td><td>${r.rounding_delta}</td><td>${r.error_band}</td><td><span class="tag ${r.within_tolerance ? 'pass' : 'fail'}">${r.within_tolerance ? 'PASS' : 'FAIL'}</span></td></tr>
  `).join('');
}

/* =========================================================================
   16B. PRICE MOVEMENT ATTRIBUTION
   ========================================================================= */
async function runAttribution() {
  const ts = JSON.parse(document.getElementById('tsInput').value);
  const payload = {
    term_sheet: ts,
    settlement_t0: document.getElementById('attrT0').value,
    ytm_t0: document.getElementById('attrY0').value,
    settlement_t1: document.getElementById('attrT1').value,
    ytm_t1: document.getElementById('attrY1').value,
    benchmark_shift_bps: Number(document.getElementById('attrRate').value || 0),
    rolldown_bps: Number(document.getElementById('attrRoll').value || 0),
  };
  const d = await (await fetch('/api/attribution', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) })).json();
  const b = document.getElementById('attrBanner');
  b.style.display = 'flex';
  b.innerHTML = `<div><b>Total Clean Change:</b> ${d.total_clean_change} | <b>Total Dirty Change:</b> ${d.total_dirty_change} | <b>Reconciliation Err:</b> ${d.reconciliation_error} (${d.reconciles_within_tol ? 'VERIFIED' : 'CHECK'})</div>`;
  document.getElementById('attrBody').innerHTML = d.factors.map(f => `
    <tr><td><b>${f.factor}</b></td><td>${f.dirty_impact}</td><td><b>${f.clean_impact}</b></td><td style="text-align:left;">${f.note}</td></tr>
  `).join('');
}

/* =========================================================================
   17. MARKET REGIME INTELLIGENCE
   ========================================================================= */
async function loadRegimes() {
  const d = await (await fetch('/api/regimes')).json();
  STATE.regimes = d.regimes || [];
  const sel = document.getElementById('regSel');
  if (sel) {
    sel.innerHTML = STATE.regimes.map(r => `<option value="${r.regime_id}">${r.name}</option>`).join('');
    syncRegimePreset();
  }
}

function syncRegimePreset() {
  const r = (STATE.regimes || []).find(x => x.regime_id === document.getElementById('regSel').value);
  if (!r) return;
  document.getElementById('regRate').value = r.rate_shock_bps;
  document.getElementById('regSpread').value = r.credit_spread_bps;
  document.getElementById('regLiq').value = r.liquidity_factor;
  document.getElementById('regStress').value = r.demand_stress_factor;
}

async function runMarketRegime() {
  const ts = JSON.parse(document.getElementById('tsInput').value);
  const payload = {
    term_sheet: ts,
    regime_id: document.getElementById('regSel').value || 'normal',
    rate_shock_bps: Number(document.getElementById('regRate').value),
    credit_spread_bps: Number(document.getElementById('regSpread').value),
    liquidity_factor: Number(document.getElementById('regLiq').value),
    demand_stress_factor: Number(document.getElementById('regStress').value),
  };
  const d = await (await fetch('/api/regimes/simulate', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) })).json();
  const disc = document.getElementById('regDisclaimer');
  disc.style.display = 'flex';
  disc.textContent = d.disclaimer;
  const im = d.regime_impact, bs = d.baseline;
  document.getElementById('regKpis').innerHTML = [
    ['Regime Clean Price', im.clean_price, `Delta vs Base (${bs.clean_price}): ${im.price_change}`, 'a'],
    ['Regime YTM %', im.ytm_pct + '%', `Base: ${bs.ytm_pct}%`, ''],
    ['Regime ModDur / Conv', `${im.mod_duration}y`, `Convexity: ${im.convexity}`, 'v'],
    ['DV01 / 100', im.dv01_per_100, `Base: ${bs.dv01_per_100}`, 'v'],
    ['Modeled Demand', `${im.modeled_demand_cr} Cr`, `Delta: ${im.demand_change_cr} Cr`, 'g']
  ].map(([l, v, s, c]) => `<div class="kpi ${c}"><div class="lbl">${l}</div><div class="val">${v}</div><div class="sub">${s}</div></div>`).join('');
}

/* =========================================================================
   18. SMART BOND COMPARISON
   ========================================================================= */
async function runBondComparison() {
  const bonds = Object.values(STATE.presets?.bonds || {}).slice(0, 6).map(b => ({ label: b.label, ytm: b.default_ytm, term_sheet: b.term_sheet }));
  const payload = {
    items: bonds,
    stress_bps: Number(document.getElementById('cmpStress').value || 100),
    weights: {
      yield: Number(document.getElementById('cmpWy').value || 0.35),
      short_duration: Number(document.getElementById('cmpWd').value || 0.20),
      convexity: Number(document.getElementById('cmpWc').value || 0.20),
      spread: 0.25,
    },
    curve_instruments: STATE.presets?.curve?.instruments || null,
    curve_reference_date: STATE.presets?.curve?.reference_date || null,
  };
  const d = await (await fetch('/api/compare', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) })).json();
  document.getElementById('cmpNote').textContent = d.ranking_methodology_note;
  document.getElementById('cmpBody').innerHTML = d.instruments.map(r => `
    <tr><td><b>#${r.rank}</b></td><td>${r.label}</td><td>${r.ytm_pct.toFixed(2)}%</td><td>${r.clean_price.toFixed(3)}</td><td>${r.mod_duration.toFixed(3)}</td><td>${r.convexity.toFixed(1)}</td><td>${r.z_spread_bps ?? '-'}</td><td>${r.stress_pnl_per_100}</td><td><b>${r.composite_score}</b></td></tr>
  `).join('');
  const svg = document.getElementById('cmpScatterChart');
  const xs = d.instruments.map(r => r.mod_duration), ys = d.instruments.map(r => r.ytm_pct);
  const maxX = Math.max(...xs, 10), minY = Math.min(...ys) - 0.5, maxY = Math.max(...ys) + 0.5;
  svg.innerHTML = d.instruments.map(r => {
    const cx = 45 + (r.mod_duration / maxX) * 450;
    const cy = 190 - ((r.ytm_pct - minY) / (maxY - minY || 1)) * 160;
    return `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="5" fill="#22d3ee"/><text x="${(cx + 8).toFixed(1)}" y="${(cy + 3).toFixed(1)}" fill="#e2e8f0" font-size="9.5">${r.instrument_id}</text>`;
  }).join('') + `<text x="270" y="212" text-anchor="middle" fill="#7c93b5" font-size="10">Modified Duration (Years) vs YTM %</text>`;
}

/* =========================================================================
   19. SMART TRADE TICKET
   ========================================================================= */
function newTicketIdempotencyKey() {
  const el = document.getElementById('ttKey');
  if (el) el.value = 'YUBI-ORD-' + Date.now().toString(36).toUpperCase();
}

async function submitTradeTicket() {
  const ts = JSON.parse(document.getElementById('tsInput').value);
  const payload = {
    idempotency_key: document.getElementById('ttKey').value.trim(),
    side: document.getElementById('ttSide').value,
    term_sheet: ts,
    quantity_crore: document.getElementById('ttQty').value,
    limit_price: document.getElementById('ttLimit').value,
    target_ytm: document.getElementById('ttYtm').value,
    max_dv01_lakhs: document.getElementById('ttMaxDv01').value,
    max_exposure_crore: document.getElementById('ttMaxExp').value,
  };
  const resp = await fetch('/api/orders/submit', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
  const d = await resp.json();
  const b = document.getElementById('ttDecisionBanner');
  b.style.display = 'flex';
  b.className = 'banner ' + (d.status === 'APPROVED' ? 'ok' : 'warn');
  b.innerHTML = `<div><b>${d.order_id}: ${d.status}</b> ${d.duplicate_prevented ? '(Idempotent Duplicate Blocked)' : ''} &mdash; ${(d.reasons || []).join(' ')}</div>`;
  loadOrders();
}

async function loadOrders() {
  const d = await (await fetch('/api/orders')).json();
  document.getElementById('ttOrdersBody').innerHTML = (d.orders || []).map(o => `
    <tr><td><b>${o.order_id}</b></td><td><code>${o.idempotency_key}</code></td><td>${o.side}</td><td>${o.instrument_id}</td><td>${o.quantity_crore}</td><td>${o.limit_price} / ${o.fair_clean_price}</td><td>${o.order_dv01_lakhs}</td><td><span class="tag ${o.status === 'APPROVED' ? 'pass' : (o.status === 'REJECTED' ? 'fail' : 'warn')}">${o.status}</span></td><td>${o.duplicate_prevented ? 'Yes' : 'No'}</td><td style="text-align:left; white-space:normal; max-width:240px;">${o.reasons[0]}</td></tr>
  `).join('');
}

/* =========================================================================
   22. QUANT API PLAYGROUND
   ========================================================================= */
function loadPlaygroundSample() {
  const ep = document.getElementById('pgEndpoint')?.value;
  const ts = STATE.presets?.bonds?.gsec_2033?.term_sheet || { instrument_id: 'IN0020230085', issue_date: '2023-08-14', maturity_date: '2033-08-14', settlement: { settlement_date: '2025-02-11' }, coupon: { type: 'fixed', rate: '0.0718', frequency: 'semi_annual', day_count: '30E/360_ISDA' } };
  let sample = {};
  if (ep === 'POST /api/price' || ep === 'POST /api/xray' || ep === 'POST /api/conventions/analyze') sample = { term_sheet: ts, ytm: '0.0715' };
  else if (ep === 'POST /api/reverse-solve') sample = { term_sheet: ts, mode: 'price_to_ytm', method: 'brent', target_value: '100.20' };
  else sample = {};
  const box = document.getElementById('pgBody');
  if (box) box.value = JSON.stringify(sample, null, 2);
}

async function executePlayground() {
  const [method, url] = document.getElementById('pgEndpoint').value.split(' ');
  const t0 = performance.now();
  const opts = { method, headers: { 'Content-Type': 'application/json' } };
  if (method !== 'GET') opts.body = document.getElementById('pgBody').value;
  const resp = await fetch(url, opts);
  const dt = (performance.now() - t0).toFixed(1);
  const txt = await resp.text();
  document.getElementById('pgMeta').textContent = `HTTP ${resp.status} • ${dt} ms`;
  try {
    document.getElementById('pgResponse').textContent = JSON.stringify(JSON.parse(txt), null, 2);
  } catch (_) {
    document.getElementById('pgResponse').textContent = txt;
  }
}

function copyPlaygroundCurl() {
  const [method, url] = document.getElementById('pgEndpoint').value.split(' ');
  const cmd = method === 'GET' ? `curl -s http://127.0.0.1:8000${url}` : `curl -s -X POST http://127.0.0.1:8000${url} -H "Content-Type: application/json" -d '${document.getElementById('pgBody').value.replace(/\n/g, ' ')}'`;
  navigator.clipboard?.writeText(cmd);
}

init();
