"use strict";
// Admin monitoring page: overview charts, AI request traces, access log, system state.

const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const usd = (v) => v == null ? "–" : "$" + (v >= 1 ? v.toFixed(2) : v >= 0.01 ? v.toFixed(3) : v.toFixed(4));
const pct = (v) => v == null ? "–" : (v * 100).toFixed(v < 0.1 ? 1 : 0) + "%";
const sec = (ms) => ms == null ? "–" : (ms / 1000).toFixed(1) + " sn";
const num = (n) => (n ?? 0).toLocaleString("tr-TR");
const ts = (t) => t ? t.slice(0, 19).replace("T", " ") : "";
const bytes = (b) => b >= 1e9 ? (b / 1e9).toFixed(1) + " GB" : b >= 1e6 ? (b / 1e6).toFixed(1) + " MB" : (b / 1e3).toFixed(0) + " KB";

const MODEL_LABEL = { "gpt-6-luna": "Hızlı · GPT-6 Luna", "gpt-6.1-terra": "Dengeli · GPT-6.1 Terra", "gpt-6.1-sol": "Derin · GPT-6.1 Sol", "diğer": "Diğer / eski" };
const SERIES_VAR = ["var(--series-1)", "var(--series-2)", "var(--series-3)"];
const TIER_LABEL = { hizli: "Hızlı", dengeli: "Dengeli", derin: "Derin", onbellek: "Önbellek", analiz: "Analiz", "-": "–" };

async function get(path) {
  const r = await fetch(path);
  if (r.status === 401) location.href = "/giris";
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.status);
  return r.json();
}

// ------------------------------------------------------------ tabs

document.querySelectorAll(".tab").forEach((b) => b.onclick = () => showTab(b.dataset.tab));
function showTab(tab) {
  document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  document.querySelectorAll(".tab-body").forEach((s) => (s.hidden = s.id !== `tab-${tab}`));
  history.replaceState(null, "", `#${tab}`);
  ({ genel: loadOverview, istekler: loadTraces, erisim: loadAccess, sistem: loadSystem })[tab]();
}

// ------------------------------------------------------------ overview

let overview = null, period = "month";
document.querySelectorAll("#period button").forEach((b) => b.onclick = () => {
  period = b.dataset.p;
  document.querySelectorAll("#period button").forEach((x) => x.classList.toggle("on", x === b));
  renderTiles();
});

async function loadOverview() {
  overview = await get("/api/izleme/ozet?days=30");
  renderTiles();
  renderCostChart();
  renderHBars("#user-chart", overview.by_user.map((u) => ({ name: u.user, value: u.cost, label: `${usd(u.cost)} <small>· ${num(u.questions)} soru</small>` })));
  renderHBars("#tier-chart", overview.by_tier.map((t) => ({ name: TIER_LABEL[t.tier] || t.tier, value: t.n, label: `${num(t.n)} <small>· ${usd(t.cost)}</small>` })));
}

function renderTiles() {
  const p = overview[period];
  const s = overview.security_24h;
  const tile = (label, value, sub, alert = false) =>
    `<div class="tile${alert ? " alert" : ""}"><div class="label">${label}</div><div class="value">${value}</div><div class="sub">${sub}</div></div>`;
  $("#tiles").innerHTML =
    tile("Maliyet", usd(p.cost), p.analysis_cost ? `${usd(p.analysis_cost)} arka plan analizi dahil` : "sohbet + analiz") +
    tile("Soru", num(p.questions), `${num(p.cache_hits)} tanesi önbellekten`) +
    tile("Önbellek oranı", pct(p.cache_rate), "tekrar eden sorular ücretsiz") +
    tile("Hata oranı", pct(p.error_rate), `${num(p.errors)} hatalı istek`, p.errors > 0) +
    tile("Yanıt süresi", `${sec(p.p50_ms)}`, `ortanca · %95: ${sec(p.p95_ms)}`) +
    tile("Girişler (24 saat)", num(s.logins), s.failed ? `⚠ ${num(s.failed)} hatalı deneme · ${num(s.ips)} IP` : `hatalı deneme yok · ${num(s.ips)} IP`, s.failed > 0);
}

// Stacked columns: one per day, one segment per model family (fixed series order = fixed colour)
function renderCostChart() {
  const { daily, series } = overview;
  const box = $("#cost-chart");
  const colour = (s, i) => s === "diğer" ? "var(--series-other)" : SERIES_VAR[i] || "var(--series-other)";
  $("#cost-legend").innerHTML = series.map((s, i) => `<span><span class="key" style="background:${colour(s, i)}"></span>${esc(MODEL_LABEL[s] || s)}</span>`).join("");

  const W = Math.max(box.clientWidth, 480), H = 230, m = { t: 10, r: 8, b: 26, l: 52 };
  const totals = daily.map((d) => series.reduce((a, s) => a + d[s], 0));
  const max = niceMax(Math.max(...totals, 0.0001));
  const band = (W - m.l - m.r) / daily.length;
  const bw = Math.min(24, band * 0.62);
  const y = (v) => m.t + (H - m.t - m.b) * (1 - v / max);
  const ticks = [0, max / 4, max / 2, (3 * max) / 4, max];
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Günlük maliyet, son 30 gün">`;
  svg += `<g class="axis">` + ticks.map((t) => `<line class="gridline" x1="${m.l}" x2="${W - m.r}" y1="${y(t)}" y2="${y(t)}"/>
           <text x="${m.l - 8}" y="${y(t) + 4}" text-anchor="end">${usd(t)}</text>`).join("") + `</g>`;
  daily.forEach((d, i) => {
    const x = m.l + band * i + (band - bw) / 2;
    let base = y(0);
    const segs = series.map((s, si) => ({ s, v: d[s], c: colour(s, si) })).filter((x) => x.v > 0);
    let g = "";
    segs.forEach((seg, k) => {
      const h = Math.max((H - m.t - m.b) * (seg.v / max), 1);
      const top = base - h;
      const gap = k > 0 ? 2 : 0;  // 2px surface gap between stacked segments
      const isTop = k === segs.length - 1;
      g += isTop ? `<path d="${roundedTop(x, top, bw, h - gap, 4)}" fill="${seg.c}"/>`
                 : `<rect x="${x}" y="${top}" width="${bw}" height="${Math.max(h - gap, 0.5)}" fill="${seg.c}"/>`;
      base = top;
    });
    svg += `<g class="col" data-i="${i}">${g}<rect class="hit" x="${m.l + band * i}" y="${m.t}" width="${band}" height="${H - m.t - m.b}"/></g>`;
    if (i % 5 === 0 || i === daily.length - 1) {
      svg += `<text class="axis" x="${m.l + band * i + band / 2}" y="${H - 8}" text-anchor="middle" style="fill:var(--text-muted);font-size:11px">${d.day.slice(8, 10)}.${d.day.slice(5, 7)}</text>`;
    }
  });
  svg += `<line class="baseline" x1="${m.l}" x2="${W - m.r}" y1="${y(0)}" y2="${y(0)}"/></svg>`;
  box.innerHTML = svg;

  box.querySelectorAll(".col").forEach((g) => {
    const d = daily[g.dataset.i];
    g.addEventListener("mousemove", (e) => showTip(e, `<b>${d.day.slice(8, 10)}.${d.day.slice(5, 7)}.${d.day.slice(0, 4)}</b>` +
      series.map((s, i) => `<div class="row"><span><span class="key" style="display:inline-block;width:8px;height:8px;border-radius:2px;margin-right:5px;background:${colour(s, i)}"></span>${esc(MODEL_LABEL[s] || s)}</span><span>${usd(d[s])}</span></div>`).join("") +
      `<div class="row" style="border-top:1px solid var(--border);margin-top:4px;padding-top:4px"><span>Toplam</span><span>${usd(totals[g.dataset.i])}</span></div>`));
    g.addEventListener("mouseleave", hideTip);
  });

  $("#cost-table").innerHTML = `<table><tr><th>Gün</th>${series.map((s) => `<th>${esc(MODEL_LABEL[s] || s)}</th>`).join("")}<th>Toplam</th></tr>` +
    daily.filter((d, i) => totals[i] > 0).map((d) => `<tr><td>${d.day}</td>${series.map((s) => `<td>${usd(d[s])}</td>`).join("")}<td>${usd(series.reduce((a, s) => a + d[s], 0))}</td></tr>`).join("") +
    `</table>`;
}

function roundedTop(x, y, w, h, r) {
  r = Math.min(r, w / 2, Math.max(h, 0));
  return `M${x},${y + h} V${y + r} Q${x},${y} ${x + r},${y} H${x + w - r} Q${x + w},${y} ${x + w},${y + r} V${y + h} Z`;
}

function niceMax(v) {
  const p = 10 ** Math.floor(Math.log10(v));
  return [1, 2, 2.5, 5, 10].map((k) => k * p).find((n) => n >= v);
}

// Horizontal bars, single series: value label at the bar end
function renderHBars(sel, rows) {
  const max = Math.max(...rows.map((r) => r.value), 0);
  $(sel).innerHTML = rows.length ? `<div class="hbar">` + rows.map((r) =>
    `<div class="name" title="${esc(r.name)}">${esc(r.name)}</div><div class="track"><div class="bar" style="width:${max ? Math.max((r.value / max) * 70, 0.5) : 0.5}%"></div><span class="val">${r.label}</span></div>`).join("") + `</div>`
    : `<p class="muted small">Bu dönemde veri yok.</p>`;
}

function showTip(e, html) {
  const t = $("#tooltip");
  t.innerHTML = html;
  t.hidden = false;
  const x = Math.min(e.clientX + 14, innerWidth - t.offsetWidth - 8);
  t.style.left = x + "px";
  t.style.top = Math.max(e.clientY - t.offsetHeight - 10, 8) + "px";
}
function hideTip() { $("#tooltip").hidden = true; }

let resizeTimer;
addEventListener("resize", () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(() => overview && !$("#tab-genel").hidden && renderCostChart(), 150); });

// ------------------------------------------------------------ AI requests

const tState = { offset: 0, limit: 50, total: 0 };
["#t-user", "#t-tier", "#t-status", "#t-days"].forEach((s) => $(s).addEventListener("input", () => { tState.offset = 0; loadTraces(); }));
let tTimer; $("#t-q").addEventListener("input", () => { clearTimeout(tTimer); tTimer = setTimeout(() => { tState.offset = 0; loadTraces(); }, 300); });
$("#t-prev").onclick = () => { tState.offset = Math.max(0, tState.offset - tState.limit); loadTraces(); };
$("#t-next").onclick = () => { if (tState.offset + tState.limit < tState.total) { tState.offset += tState.limit; loadTraces(); } };

async function loadTraces() {
  const q = new URLSearchParams({ limit: tState.limit, offset: tState.offset, user: $("#t-user").value, tier: $("#t-tier").value,
    status: $("#t-status").value, days: $("#t-days").value, q: $("#t-q").value });
  const data = await get(`/api/izleme/izler?${q}`);
  tState.total = data.total;
  fillSelect("#t-user", data.users, "Tüm kullanıcılar");
  $("#t-count").textContent = `${num(data.total)} kayıt · ${tState.offset + 1}–${Math.min(tState.offset + tState.limit, data.total)}`;
  $("#t-rows").innerHTML = data.items.map((t) => `
    <tr class="click" data-id="${t.id}">
      <td class="muted">${t.id}</td><td>${esc(ts(t.started_at))}</td><td>${esc(t.user_name)}</td>
      <td class="q" title="${esc(t.question)}">${esc(t.question)}</td>
      <td><span class="tag">${esc(t.cache_hit ? "Önbellek" : TIER_LABEL[t.tier] || t.tier || "–")}</span><br><small class="muted">${esc(t.model || "")}</small></td>
      <td class="num">${sec(t.duration_ms)}</td>
      <td class="num">${num(t.input_tokens)} / ${num(t.cache_read_tokens)} / ${num(t.output_tokens)}</td>
      <td class="num">${usd(t.cost_usd)}</td>
      <td class="${t.status === "error" ? "st-error" : "st-ok"}">${t.status === "error" ? "⚠ Hata" : t.status === "ok" ? "✓" : esc(t.status)}${t.error ? `<br><small>${esc(t.error)}</small>` : ""}</td>
    </tr>`).join("") || `<tr><td colspan="9" class="muted">Kayıt yok.</td></tr>`;
}

$("#t-rows").addEventListener("click", (e) => { const r = e.target.closest("tr[data-id]"); if (r) showTrace(r.dataset.id); });

async function showTrace(id) {
  const { trace, spans } = await get(`/api/izleme/izler/${id}`);
  const longest = Math.max(1, ...spans.map((s) => s.duration_ms));
  const pretty = (v) => { try { return JSON.stringify(JSON.parse(v), null, 2); } catch { return v ?? ""; } };
  $("#t-detail").innerHTML = `
    <div class="card"><h2>İz #${trace.id} — ${esc(trace.question)}</h2>
    <p class="small"><b>Kullanıcı:</b> ${esc(trace.user_name)} · <b>Seviye:</b> ${esc(trace.cache_hit ? "önbellek" : trace.tier)} · <b>Model:</b> ${esc(trace.model)} ·
       <b>Gerekçe:</b> ${esc(trace.route_reason)} · <b>Süre:</b> ${sec(trace.duration_ms)} · <b>Maliyet:</b> ${usd(trace.cost_usd)}</p>
    ${spans.map((s) => `
      <details class="span"><summary>
        <span class="tag kind-${s.kind}">${s.kind}</span><b>${esc(s.name)}</b>
        <span style="flex:1"><div class="durbar" style="width:${(s.duration_ms / longest) * 100}%"></div></span>
        ${sec(s.duration_ms)} ${s.model ? `· ${num(s.input_tokens)}/${num(s.cache_read_tokens)}/${num(s.output_tokens)} tok · ${usd(s.cost_usd)}` : ""}
        ${s.error ? `<span class="st-error">⚠ ${esc(s.error)}</span>` : ""}</summary>
        ${s.meta ? `<pre>meta: ${esc(pretty(s.meta))}</pre>` : ""}
        <pre>girdi: ${esc(pretty(s.input))}</pre><pre>çıktı: ${esc(pretty(s.output))}</pre>
      </details>`).join("")}</div>`;
  $("#t-detail").scrollIntoView({ behavior: "smooth" });
}

// ------------------------------------------------------------ access log

const aState = { offset: 0, limit: 100, total: 0 };
["#a-user", "#a-event", "#a-days"].forEach((s) => $(s).addEventListener("input", () => { aState.offset = 0; loadAccess(); }));
let aTimer; $("#a-q").addEventListener("input", () => { clearTimeout(aTimer); aTimer = setTimeout(() => { aState.offset = 0; loadAccess(); }, 300); });
$("#a-prev").onclick = () => { aState.offset = Math.max(0, aState.offset - aState.limit); loadAccess(); };
$("#a-next").onclick = () => { if (aState.offset + aState.limit < aState.total) { aState.offset += aState.limit; loadAccess(); } };

async function loadAccess() {
  const q = new URLSearchParams({ limit: aState.limit, offset: aState.offset, user: $("#a-user").value, event: $("#a-event").value,
    days: $("#a-days").value, q: $("#a-q").value });
  const data = await get(`/api/izleme/denetim?${q}`);
  aState.total = data.total;
  fillSelect("#a-user", data.users, "Tüm kullanıcılar");
  if ($("#a-event").options.length <= 1) {
    $("#a-event").insertAdjacentHTML("beforeend", Object.entries(data.events).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join(""));
  }
  $("#a-count").textContent = `${num(data.total)} kayıt`;
  $("#a-rows").innerHTML = data.items.map((a) => `
    <tr><td>${esc(ts(a.ts))}</td><td>${esc(a.user_name)}</td><td class="ev-${a.event}">${a.event === "giris_hatali" ? "⚠ " : ""}${esc(a.event_label)}</td>
      <td>${esc(a.detail)}</td><td>${esc(a.ip || "")}</td><td class="small muted">${esc(device(a.user_agent))}</td></tr>`).join("")
    || `<tr><td colspan="6" class="muted">Kayıt yok.</td></tr>`;
}

function device(ua) {
  if (!ua) return "";
  const os = /iPhone|iPad/.test(ua) ? "iOS" : /Android/.test(ua) ? "Android" : /Windows/.test(ua) ? "Windows" : /Mac OS X/.test(ua) ? "macOS" : /Linux/.test(ua) ? "Linux" : "";
  const br = /Edg\//.test(ua) ? "Edge" : /OPR\//.test(ua) ? "Opera" : /Chrome\//.test(ua) ? "Chrome" : /Firefox\//.test(ua) ? "Firefox" : /Safari\//.test(ua) ? "Safari" : /curl/.test(ua) ? "curl" : ua.slice(0, 30);
  return [br, os].filter(Boolean).join(" · ");
}

function fillSelect(sel, values, allLabel) {
  const el = $(sel), current = el.value;
  el.innerHTML = `<option value="">${allLabel}</option>` + values.map((v) => `<option${v === current ? " selected" : ""}>${esc(v)}</option>`).join("");
}

// ------------------------------------------------------------ system

async function loadSystem() {
  const s = await get("/api/izleme/sistem");
  const usedPct = s.disk.used / s.disk.total;
  $("#system").innerHTML = `<div class="sys-grid">
    <div class="card"><h2>Disk</h2><div class="meter" role="meter" aria-valuenow="${Math.round(usedPct * 100)}"><div style="width:${usedPct * 100}%"></div></div>
      <div class="small">${bytes(s.disk.used)} kullanılıyor · ${bytes(s.disk.free)} boş · toplam ${bytes(s.disk.total)}</div>
      <dl class="kv" style="margin-top:10px"><dt>Veritabanı</dt><dd>${bytes(s.db_bytes)}</dd></dl></div>
    <div class="card"><h2>İçerik</h2><dl class="kv">
      <dt>Belge ve delil</dt><dd>${num(s.counts.documents)}</dd><dt>WhatsApp mesajı</dt><dd>${num(s.counts.messages)}</dd>
      <dt>Sohbet</dt><dd>${num(s.counts.conversations)}</dd><dt>Yazışma mesajı</dt><dd>${num(s.counts.letters)}</dd>
      <dt>Önbellekteki cevap</dt><dd>${num(s.counts.cache_entries)}</dd><dt>AI izi</dt><dd>${num(s.counts.traces)}</dd></dl></div>
    <div class="card"><h2>Ayarlar</h2><dl class="kv">
      <dt>Adres</dt><dd>${esc(s.domain || "–")}</dd>
      <dt>Hızlı</dt><dd>${esc(s.models.hizli)}</dd><dt>Dengeli</dt><dd>${esc(s.models.dengeli)}</dd><dt>Derin</dt><dd>${esc(s.models.derin)}</dd>
      <dt>WhatsApp kişileri</dt><dd>${esc(s.whatsapp_contacts.join(", ") || "–")}</dd></dl></div>
  </div>
  <div class="card flush"><table class="grid"><thead><tr><th>Kullanıcı</th><th>Rol</th><th>Oluşturuldu</th><th>Son giriş</th><th class="num">AI soruları</th></tr></thead><tbody>
    ${s.users.map((u) => `<tr><td><b>${esc(u.display_name || u.name)}</b>${u.display_name ? ` <span class="muted">${esc(u.name)}</span>` : ""}${u.title ? `<br><span class="muted">${esc(u.title)}</span>` : ""}</td><td>${u.admin ? "Yönetici" : "Kullanıcı"}</td><td>${esc(ts(u.created_at))}</td>
      <td>${esc(ts(u.last_login)) || '<span class="muted">henüz yok</span>'}</td><td class="num">${num(u.questions)}</td></tr>`).join("")}
  </tbody></table></div>`;
}

// ------------------------------------------------------------ start

showTab(["genel", "istekler", "erisim", "sistem"].includes(location.hash.slice(1)) ? location.hash.slice(1) : "genel");
