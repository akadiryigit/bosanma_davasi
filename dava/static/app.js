"use strict";

const $ = (sel) => document.querySelector(sel);
const state = { convId: null, files: [], busy: false, user: "", view: "sohbet" };

// ------------------------------------------------------------ helpers

async function api(path, options = {}) {
  const res = await fetch(path, options);
  if (res.status === 401) { location.href = "/giris"; throw new Error("auth"); }
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `Hata ${res.status}`);
  }
  return res.json();
}

function formatDate(ts) {
  const [d, t] = ts.replace(" ", "T").split("T");
  const [y, m, day] = d.split("-");
  return `${day}.${m}.${y}${t ? " " + t.slice(0, 5) : ""}`;
}

function renderMarkdown(text) {
  return DOMPurify.sanitize(marked.parse(linkCitations(text)));
}

// ------------------------------------------------------------ views

function showView(view) {
  state.view = view;
  document.querySelectorAll(".view").forEach((v) => (v.hidden = v.id !== `view-${view}`));
  document.querySelectorAll(".view-btn").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  $("#new-chat").hidden = $("#conversations").hidden = view !== "sohbet";
  if (location.hash !== `#${view}`) history.replaceState(null, "", view === "sohbet" ? location.pathname : `#${view}`);
  if (view === "belgeler") loadDocuments();
  if (view === "yazisma") loadLetters();
  if (view === "profil") loadProfile();
}

// ------------------------------------------------------------ conversations

async function loadConversations() {
  const list = await api("/api/sohbetler");
  const nav = $("#conversations");
  nav.innerHTML = "";
  for (const c of list) {
    const el = document.createElement("div");
    el.className = "conv" + (c.id === state.convId ? " active" : "");
    el.innerHTML = `<span title="${escapeHtml(c.title)}">${escapeHtml(c.title)}</span><small>${escapeHtml(c.user_display || c.user_name)}</small>
                    <button class="link del" title="Sil">🗑</button>`;
    el.onclick = () => openConversation(c.id);
    el.querySelector(".del").onclick = async (e) => {
      e.stopPropagation();
      if (!confirm(`"${c.title}" silinsin mi?`)) return;
      await api(`/api/sohbetler/${c.id}`, { method: "DELETE" });
      if (state.convId === c.id) newConversation();
      loadConversations();
    };
    nav.appendChild(el);
  }
}

function newConversation() {
  showView("sohbet");
  state.convId = null;
  $("#chat-title").textContent = "Yeni sohbet";
  $("#messages").innerHTML = "";
  $("#messages").appendChild(welcomeNode);
  loadConversations();
}

async function openConversation(id) {
  const conv = await api(`/api/sohbetler/${id}`);
  showView("sohbet");
  state.convId = id;
  $("#chat-title").textContent = conv.title;
  $("#messages").innerHTML = "";
  for (const m of conv.messages) {
    if (m.role === "user") addUserBubble(m.text, m.files, m.author);
    else {
      const b = addAssistantBubble();
      m.tools.forEach((t) => addStep(b, t, ""));
      b.body.innerHTML = renderMarkdown(m.text);
    }
  }
  loadConversations();
  scrollDown();
}

// ------------------------------------------------------------ chat bubbles

function scrollDown() { const m = $("#messages"); m.scrollTop = m.scrollHeight; }

function addUserBubble(text, files = [], author = "") {
  const el = document.createElement("div");
  el.className = "msg user";
  el.innerHTML = (author ? `<div class="author">${escapeHtml(author)}</div>` : "") +
    `<div>${escapeHtml(text).replace(/\n/g, "<br>")}</div>` +
    (files.length ? `<div class="files">📎 ${files.map(escapeHtml).join(", ")}</div>` : "");
  $("#messages").appendChild(el);
}

// Research steps are collapsed into one line; clicking it shows a numbered list
function addAssistantBubble() {
  const el = document.createElement("div");
  el.className = "msg assistant";
  el.innerHTML = `<details class="steps" hidden><summary><span class="steps-count"></span><span class="steps-last"></span></summary><ol></ol></details>
    <details class="thinking" hidden><summary>Düşünce özeti</summary><div></div></details><div class="body"></div>`;
  $("#messages").appendChild(el);
  return { el, steps: el.querySelector(".steps"), thinking: el.querySelector(".thinking"), body: el.querySelector(".body"), n: 0 };
}

function addStep(bubble, label, detail) {
  bubble.n += 1;
  const li = document.createElement("li");
  li.innerHTML = `<span class="icon">${stepIcon(label)}</span>${escapeHtml(label)}${detail ? ` <span class="detail">— ${escapeHtml(detail)}</span>` : ""}`;
  bubble.steps.querySelector("ol").appendChild(li);
  bubble.steps.hidden = false;
  bubble.steps.querySelector(".steps-count").textContent = `🔎 Araştırma: ${bubble.n} adım`;
  bubble.steps.querySelector(".steps-last").textContent = bubble.done ? "" : ` · ${label}${detail ? " — " + detail : ""}`;
}

function finishSteps(bubble) {
  bubble.done = true;
  bubble.steps.querySelector(".steps-last").textContent = bubble.n ? " · göster" : "";
}

// ------------------------------------------------------------ sending

const MODEL_NAMES = { "gpt-6-luna": "GPT-6 Luna", "gpt-6.1-terra": "GPT-6.1 Terra", "gpt-6.1-sol": "GPT-6.1 Sol" };

function addBadge(bubble, html) {
  const b = document.createElement("div");
  b.className = "badge";
  b.innerHTML = html;
  bubble.el.insertBefore(b, bubble.steps);
  return b;
}

async function send(text, { fresh = false } = {}) {
  if (state.busy || (!text.trim() && !state.files.length)) return;
  state.busy = true;
  $("#send").disabled = true;
  welcomeNode.remove();

  if (!state.convId) state.convId = (await api("/api/sohbetler", { method: "POST" })).id;
  addUserBubble(text, state.files.map((f) => f.name), state.display);
  const form = new FormData();
  form.append("text", text);
  form.append("mode", $("#mode").value);
  if (fresh) form.append("fresh", "true");
  state.files.forEach((f) => form.append("files", f));
  state.files = [];
  renderAttachments();
  $("#input").value = "";
  autosize();

  const bubble = addAssistantBubble();
  bubble.body.classList.add("typing");
  let answer = "", thinking = "", pending = false;
  const repaint = () => {
    if (pending) return;
    pending = true;
    requestAnimationFrame(() => { pending = false; bubble.body.innerHTML = renderMarkdown(answer); scrollDown(); });
  };
  scrollDown();

  try {
    const res = await fetch(`/api/sohbetler/${state.convId}/mesaj`, { method: "POST", body: form });
    if (res.status === 401) { location.href = "/giris"; return; }
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || `Hata ${res.status}`);
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let idx;
      while ((idx = buffer.indexOf("\n\n")) >= 0) {
        const line = buffer.slice(0, idx);
        buffer = buffer.slice(idx + 2);
        if (!line.startsWith("data: ")) continue;
        const ev = JSON.parse(line.slice(6));
        if (ev.t === "text") { answer += ev.v; repaint(); }
        else if (ev.t === "thinking") {
          thinking += ev.v;
          bubble.thinking.hidden = false;
          bubble.thinking.querySelector("div").textContent = thinking;
        }
        else if (ev.t === "tool") { addStep(bubble, ev.label, ev.detail); }
        else if (ev.t === "retry") {
          answer = answer.slice(0, answer.length - ev.drop);  // discard the interrupted attempt's text
          repaint();
          addStep(bubble, "Bağlantı sorunu, yeniden deneniyor", "");
        }
        else if (ev.t === "route") {
          addBadge(bubble, `<b>${escapeHtml(ev.tier)}</b> · ${escapeHtml(MODEL_NAMES[ev.model] || ev.model)} · ${escapeHtml(ev.reason)}`);
        }
        else if (ev.t === "cache") {
          const badge = addBadge(bubble, `♻️ <b>Önbellekten</b> · benzer soru: “${escapeHtml(ev.question)}” (${escapeHtml(ev.created_at)} UTC)
            <button type="button">Yeniden yanıtla</button>`);
          badge.querySelector("button").onclick = () => { newConversation(); send(text, { fresh: true }); };
        }
        else if (ev.t === "error") { bubble.el.insertAdjacentHTML("beforeend", `<div class="error-box">${escapeHtml(ev.v)}</div>`); }
      }
    }
  } catch (err) {
    bubble.el.insertAdjacentHTML("beforeend", `<div class="error-box">${escapeHtml(err.message)}</div>`);
  } finally {
    bubble.body.classList.remove("typing");
    bubble.body.innerHTML = renderMarkdown(answer);
    finishSteps(bubble);
    state.busy = false;
    $("#send").disabled = false;
    loadConversations();
    const conv = await api(`/api/sohbetler/${state.convId}`).catch(() => null);
    if (conv) $("#chat-title").textContent = conv.title;
  }
}

function renderAttachments() {
  renderFileChips($("#attachments"), state.files);
}

function renderFileChips(box, files) {
  box.innerHTML = "";
  files.forEach((f, i) => {
    const chip = document.createElement("span");
    chip.className = "chip";
    chip.innerHTML = `📎 ${escapeHtml(f.name)} <button type="button" class="link">✕</button>`;
    chip.querySelector("button").onclick = () => { files.splice(i, 1); renderFileChips(box, files); };
    box.appendChild(chip);
  });
}

function autosize() { const t = $("#input"); t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight, 220) + "px"; }

// ------------------------------------------------------------ source panel (with history)

const panelHistory = [];

function openPanel(title, html, { replace = false } = {}) {
  const panel = $("#panel");
  // Remember what was open, so "← Geri" can return to it (e.g. back to the evidence guide)
  if (!panel.hidden && !replace) {
    panelHistory.push({ title: $("#panel-title").textContent, html: $("#panel-body").innerHTML, scroll: $("#panel-body").scrollTop });
  }
  $("#panel-title").textContent = title;
  $("#panel-body").innerHTML = html;
  $("#panel-body").scrollTop = 0;
  panel.hidden = false;
  $("#panel-back").hidden = panelHistory.length === 0;
}

function panelBack() {
  const prev = panelHistory.pop();
  if (!prev) return;
  $("#panel-title").textContent = prev.title;
  $("#panel-body").innerHTML = prev.html;
  $("#panel-body").scrollTop = prev.scroll;
  $("#panel-back").hidden = panelHistory.length === 0;
}

function closePanel() {
  panelHistory.length = 0;
  $("#panel").hidden = true;
  $("#panel-body").innerHTML = "";  // stops any playing video
}

async function showMessage(id, n = 12, { replace = false } = {}) {
  const data = await api(`/api/mesaj/${id}?n=${n}`);
  const rows = data.messages.map((m) => {
    const media = m.attachment ? mediaHtml(m.attachment, true) : "";
    return `<div class="wa-msg ${m.sender}${m.id === data.focus ? " focus" : ""}" id="wa-${m.id}">
      <div class="meta">${m.sender} · ${formatDate(m.ts)} · #${m.id}</div>${escapeHtml(m.text)}${media}</div>`;
  }).join("");
  openPanel(`WhatsApp — mesaj #${id}`,
    `<div class="wa"><button class="wa-more" data-more="${id}" data-n="${n + 25}">Daha fazla bağlam göster</button>${rows}</div>`, { replace });
  document.getElementById(`wa-${data.focus}`)?.scrollIntoView({ block: "center" });
}

function mediaHtml(name, small = false, url = `/dosya/medya/${encodeURIComponent(name)}`) {
  const style = small ? ' style="max-height:220px;display:block;margin-top:4px"' : "";
  if (/\.(jpe?g|png|webp)$/i.test(name)) return `<a href="${url}" target="_blank"><img src="${url}" loading="lazy"${style}></a>`;
  if (/\.(mp4|mov|mkv)$/i.test(name)) return `<video src="${url}" controls preload="metadata"${style}></video>`;
  if (/\.(opus|m4a|mp3|ogg|wav)$/i.test(name)) return `<audio src="${url}" controls preload="none"></audio>`;
  return `<a href="${url}" target="_blank">📎 ${escapeHtml(name)}</a>`;
}

async function showDocument(id, page) {
  const doc = await api(`/api/belgeler/${id}`);
  const url = `/dosya/belge/${id}`;
  let html;
  if (doc.kind === "pdf") html = `<iframe src="${url}${page ? "#page=" + page : ""}"></iframe>`;
  else if (doc.kind === "video") {
    html = `<video src="/dosya/oynat/${id}" controls preload="metadata" class="player"></video>
            <p class="muted">İlk açılışta video tarayıcıya uygun hâle getirilir; büyük dosyalarda birkaç saniye sürebilir.
            <a href="${url}" download>Orijinal dosyayı indir</a></p>`;
  }
  else if (["image", "audio"].includes(doc.kind)) html = mediaHtml(doc.path, false, url);
  else html = `<p><a href="${url}" target="_blank">Dosyayı aç / indir</a></p>`;
  if (doc.description) html += `<p class="desc"><b>Açıklama:</b> ${escapeHtml(doc.description)}</p>`;
  openPanel(`B${id} — ${doc.title}${page ? " (s." + page + ")" : ""}`, html);
}

async function showGuide() {
  const guide = await api("/api/rehber");
  closePanel();
  openPanel("Delil rehberi", `<div class="guide">${renderMarkdown(guide.markdown)}</div>`);
}

document.addEventListener("click", (e) => {
  const cite = e.target.closest(".cite, .wa-more");
  if (!cite) return;
  e.preventDefault();
  if (cite.dataset.more) return showMessage(cite.dataset.more, Number(cite.dataset.n), { replace: true });
  if (cite.dataset.m) return showMessage(cite.dataset.m);
  if (cite.dataset.b) return showDocument(cite.dataset.b, cite.dataset.p);
  if (cite.dataset.f) return openPanel(cite.dataset.f, mediaHtml(cite.dataset.f));
});

// ------------------------------------------------------------ documents explorer

const docsState = { docs: [], folder: "drive", open: new Set(["drive", "drive/Deliller"]) };

async function loadDocuments() {
  docsState.docs = await api("/api/belgeler");
  const tree = buildTree(docsState.docs);
  $("#docs-count").textContent = `(${docsState.docs.length})`;
  $("#folder-options").innerHTML = [...new Set(docsState.docs.map((d) => d.category))]
    .filter((c) => /^(drive|yuklemeler)(\/|$)/.test(c)).sort().map((c) => `<option value="${escapeHtml(c)}">`).join("");
  renderTree(tree);
  renderDocs();
}

function renderTree(tree) {
  const nav = $("#folder-tree");
  const item = (node, depth) => {
    const hasKids = node.children.length > 0;
    const open = docsState.open.has(node.path) || depth === 0;
    const row = `<div class="tree-row${node.path === docsState.folder ? " active" : ""}" data-folder="${escapeHtml(node.path)}" style="padding-left:${depth * 14 + 6}px">
        <span class="twisty" data-toggle="${escapeHtml(node.path)}">${hasKids ? (open ? "▾" : "▸") : ""}</span>
        <span class="tree-name">${depth === 0 ? "🗂️" : "📁"} ${escapeHtml(node.name)}</span><span class="count">${node.count}</span></div>`;
    const kids = hasKids && open ? node.children.map((c) => item(c, depth + 1)).join("") : "";
    return row + kids;
  };
  nav.innerHTML = item(tree, 0);
}

function renderDocs() {
  const list = filterSort(docsState.docs, {
    folder: docsState.folder, sub: $("#doc-sub").checked, kind: $("#doc-kind").value,
    query: $("#doc-search").value, sort: $("#doc-sort").value,
  });
  $("#folder-path").textContent = docsState.folder ? docsState.folder.split("/").map((p, i) => i === 0 ? folderLabel(p) : p.replace(/_/g, " ")).join(" › ") : "Tümü";
  const rows = list.slice(0, 1500).map((d) => `
    <tr data-doc="${d.id}">
      <td class="ico">${KIND_ICONS[d.kind] || "📎"}</td>
      <td><div class="doc-name">${escapeHtml(d.title)}</div>
          ${d.description ? `<div class="doc-desc">${escapeHtml(d.description)}</div>` : ""}
          ${d.category !== docsState.folder ? `<div class="doc-cat">${escapeHtml(d.category)}</div>` : ""}</td>
      <td>${KIND_LABELS[d.kind] || d.kind}${d.pages > 1 ? `<br><small>${d.pages} sayfa</small>` : ""}</td>
      <td>${formatEpoch(d.mtime)}</td>
      <td>${formatSize(d.size)}</td>
      <td class="muted">B${d.id}</td>
    </tr>`).join("");
  $("#doc-rows").innerHTML = rows;
  $("#doc-empty").hidden = list.length > 0;
}

$("#folder-tree").addEventListener("click", (e) => {
  const toggle = e.target.closest("[data-toggle]");
  const row = e.target.closest("[data-folder]");
  if (!row) return;
  const path = row.dataset.folder;
  if (toggle && toggle.textContent.trim()) {
    docsState.open.has(path) ? docsState.open.delete(path) : docsState.open.add(path);
  } else {
    selectFolder(path);
  }
  renderTree(buildTree(docsState.docs));
  renderDocs();
});

// Select a folder and open all its parents, so it is visible in the tree
function selectFolder(path) {
  docsState.folder = path;
  const parts = path.split("/");
  parts.forEach((_, i) => docsState.open.add(parts.slice(0, i + 1).join("/")));
}
$("#doc-rows").addEventListener("click", (e) => {
  const row = e.target.closest("tr[data-doc]");
  if (row) { closePanel(); showDocument(row.dataset.doc); }
});
["#doc-search", "#doc-kind", "#doc-sort", "#doc-sub"].forEach((sel) => $(sel).addEventListener("input", renderDocs));

$("#upload-open").onclick = () => {
  const folder = /^(drive|yuklemeler)(\/|$)/.test(docsState.folder) ? docsState.folder : "yuklemeler";
  $("#upload-folder").value = folder;
  $("#upload-status").textContent = "";
  $("#upload-box").hidden = false;
};
$("#upload-cancel").onclick = () => ($("#upload-box").hidden = true);
$("#upload-box").onsubmit = async (e) => {
  e.preventDefault();
  const files = [...$("#upload-files").files];
  if (!files.length) return;
  const form = new FormData();
  files.forEach((f) => form.append("files", f));
  form.append("folder", $("#upload-folder").value.trim());
  form.append("note", $("#upload-note").value.trim());
  $("#upload-status").textContent = `${files.length} dosya yükleniyor…`;
  try {
    const res = await api("/api/delil", { method: "POST", body: form });
    $("#upload-files").value = "";
    selectFolder($("#upload-folder").value.trim().replace(/\/+$/, "") || "yuklemeler");
    await loadDocuments();  // show the target folder first, then confirm
    $("#upload-status").textContent = `✓ ${res.ids.length} dosya eklendi (${res.ids.map((i) => "B" + i).join(", ")})`;
  } catch (err) { $("#upload-status").textContent = "Hata: " + err.message; }
};

// ------------------------------------------------------------ correspondence with the lawyer

const mailState = { letters: [], files: [], replyTo: null, contacts: [] };

async function loadLetters() {
  const data = await api("/api/yazisma");
  mailState.letters = data.letters;
  mailState.contacts = data.whatsapp_contacts;
  $("#wa-buttons").innerHTML = data.whatsapp_contacts.map((c) =>
    `<button type="button" class="wa-btn" data-wa="${escapeHtml(c.name)}">📲 ${escapeHtml(c.display)} — WhatsApp ile haber ver</button>`).join("");
  renderLetters();
  const last = data.letters.length ? data.letters[data.letters.length - 1].id : 0;
  if (last) await api("/api/yazisma/okundu", { method: "POST", body: new URLSearchParams({ last_id: last }) });
  refreshMailBadge();
}

function renderLetters() {
  const filter = $("#mail-filter").value;
  const list = mailState.letters.filter((l) =>
    !filter || (filter === "talep" && l.kind === "talep") || (filter === "acik" && l.kind === "talep" && l.status === "acik"));
  const byId = Object.fromEntries(mailState.letters.map((l) => [l.id, l]));
  $("#letters").innerHTML = list.length ? list.map((l) => {
    const mine = l.author === state.user;
    const req = l.kind === "talep";
    const status = req ? `<span class="pill ${l.status === "acik" ? "open" : "done"}">${l.status === "acik" ? "Açık talep" : "Tamamlandı"}</span>` : "";
    const reply = l.reply_to && byId[l.reply_to] ? `<div class="quote">↩ #${l.reply_to} ${escapeHtml(byId[l.reply_to].body.slice(0, 90))}</div>` : "";
    const files = l.docs.map((d) => `<a class="cite" data-b="${d.id}">${KIND_ICONS[d.kind] || "📎"} ${escapeHtml(d.name.replace(/^\d{8}-\d{6}_/, ""))}</a>`).join(" ");
    const actions = `<button type="button" class="link" data-reply="${l.id}">↩ Cevapla</button>` +
      (req ? (l.status === "acik"
        ? ` <button type="button" class="link" data-fulfil="${l.id}">📎 Dosya yükle ve tamamla</button> <button type="button" class="link" data-status="${l.id}" data-to="tamam">✓ Tamamlandı</button>`
        : ` <button type="button" class="link" data-status="${l.id}" data-to="acik">Yeniden aç</button>`) : "");
    return `<div class="letter ${mine ? "mine" : ""} ${req ? "request" : ""}" id="letter-${l.id}">
      <div class="meta"><b>${escapeHtml(l.author_display || l.author)}</b> · ${formatDate(l.created_at)} UTC · #${l.id} ${status}</div>
      ${reply}<div class="text">${escapeHtml(l.body).replace(/\n/g, "<br>")}</div>
      ${files ? `<div class="files">${files}</div>` : ""}
      ${req && l.status === "tamam" && l.closed_by ? `<div class="muted small">✓ ${escapeHtml(l.closed_by_display || l.closed_by)} · ${formatDate(l.closed_at)}</div>` : ""}
      <div class="actions">${actions}</div></div>`;
  }).join("") : `<div class="muted empty">Henüz yazışma yok. Avukatınıza mesaj veya belge talebi gönderebilirsiniz.</div>`;
  const box = $("#letters");
  box.scrollTop = box.scrollHeight;
}

function setReply(id, { fulfil = false } = {}) {
  const l = mailState.letters.find((x) => x.id === id);
  mailState.replyTo = id;
  mailState.fulfil = fulfil;
  $("#reply-info").hidden = false;
  $("#reply-info").innerHTML = `↩ #${id} cevaplanıyor: “${escapeHtml(l.body.slice(0, 80))}”${fulfil ? " — gönderince talep tamamlandı olarak işaretlenir" : ""}
    <button type="button" class="link" id="reply-cancel">✕</button>`;
  $("#reply-cancel").onclick = clearReply;
  if (fulfil) $("#mail-files").click();
  $("#mail-input").focus();
}

function clearReply() {
  mailState.replyTo = null;
  mailState.fulfil = false;
  $("#reply-info").hidden = true;
}

$("#letters").addEventListener("click", async (e) => {
  const t = e.target.closest("button");
  if (!t) return;
  if (t.dataset.reply) setReply(Number(t.dataset.reply));
  if (t.dataset.fulfil) setReply(Number(t.dataset.fulfil), { fulfil: true });
  if (t.dataset.status) {
    await api(`/api/yazisma/${t.dataset.status}/durum`, { method: "POST", body: new URLSearchParams({ status: t.dataset.to }) });
    loadLetters();
  }
});
$("#mail-filter").addEventListener("input", renderLetters);
$("#mail-files").onchange = (e) => { mailState.files.push(...e.target.files); e.target.value = ""; renderFileChips($("#mail-attachments"), mailState.files); };
$("#mail-composer").onsubmit = async (e) => {
  e.preventDefault();
  const body = $("#mail-input").value.trim();
  if (!body && !mailState.files.length) return;
  const form = new FormData();
  form.append("body", body);
  form.append("kind", $("#mail-kind").value);
  if (mailState.replyTo) form.append("reply_to", mailState.replyTo);
  if (mailState.fulfil) form.append("close_request", "true");
  mailState.files.forEach((f) => form.append("files", f));
  const btn = e.submitter;
  btn.disabled = true;
  try {
    await api("/api/yazisma", { method: "POST", body: form });
    $("#mail-input").value = "";
    $("#mail-kind").value = "mesaj";
    mailState.files = [];
    renderFileChips($("#mail-attachments"), mailState.files);
    clearReply();
    await loadLetters();
    if (mailState.contacts.length) $("#wa-buttons").classList.add("pulse");  // nudge: notify via WhatsApp
  } catch (err) { alert(err.message); } finally { btn.disabled = false; }
};
$("#wa-buttons").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-wa]");
  if (!b) return;
  const { url } = await api(`/api/yazisma/whatsapp?to=${encodeURIComponent(b.dataset.wa)}`);
  $("#wa-buttons").classList.remove("pulse");
  window.open(url, "_blank", "noopener");
});

async function refreshMailBadge() {
  const s = await api("/api/yazisma/ozet").catch(() => null);
  if (!s) return;
  const badge = $("#mail-badge");
  const parts = [];
  if (s.unread) parts.push(`${s.unread} yeni`);
  if (s.open_requests) parts.push(`${s.open_requests} talep`);
  badge.textContent = parts.join(" · ");
  badge.hidden = parts.length === 0;
  badge.classList.toggle("alert", s.unread > 0);
}

// ------------------------------------------------------------ own profile

function showMe(me) {
  state.display = me.display;
  $("#user-name").textContent = `👤 ${me.display}${me.title ? " · " + me.title : ""}`;
}

async function loadProfile() {
  const [p, data] = await Promise.all([api("/api/profil"), api("/api/profil/verilerim")]);
  const form = $("#profile-form");
  for (const k of ["display_name", "title", "phone", "email"]) form.elements[k].value = p[k] || "";
  form.querySelectorAll(".err").forEach((e) => (e.textContent = ""));
  $("#profile-login").textContent = `Giriş adı: ${p.name}${p.admin ? " · yönetici" : ""}`;
  const c = data.counts;
  $("#my-counts").innerHTML = [["Sohbet", c.conversations], ["Asistana soru", c.questions], ["Yazışma mesajı", c.letters]]
    .map(([label, n]) => `<div><b>${n}</b><span>${label}</span></div>`).join("");
  $("#my-activity tbody").innerHTML = data.activity.length ? data.activity.map((a) =>
    `<tr><td>${formatDate(a.ts)}</td><td>${escapeHtml(a.event_label)}</td><td>${escapeHtml(a.detail)}</td><td>${escapeHtml(a.ip || "")}</td></tr>`).join("")
    : `<tr><td colspan="4" class="muted">Kayıt yok.</td></tr>`;
}

$("#profile-form").onsubmit = async (e) => {
  e.preventDefault();
  const form = e.target;
  form.querySelectorAll(".err").forEach((x) => (x.textContent = ""));
  const res = await fetch("/api/profil", { method: "POST", body: new FormData(form) });
  const body = await res.json().catch(() => ({}));
  if (res.status === 422 && body.detail?.errors) {
    for (const [k, msg] of Object.entries(body.detail.errors)) form.querySelector(`[data-err="${k}"]`).textContent = msg;
    $("#profile-status").textContent = "Kaydedilmedi, işaretli alanları düzeltin.";
    return;
  }
  if (!res.ok) { $("#profile-status").textContent = "Hata: " + (body.detail || res.status); return; }
  form.elements.phone.value = body.phone;  // normalised, e.g. +905321234567
  showMe(body);
  $("#profile-status").textContent = "✓ Kaydedildi";
  loadConversations();
  loadProfile();
};

$("#password-form").onsubmit = async (e) => {
  e.preventDefault();
  const form = e.target;
  const status = $("#password-status");
  status.textContent = "…";
  try {
    await api("/api/profil/sifre", { method: "POST", body: new FormData(form) });
    form.reset();
    status.textContent = "✓ Şifre değiştirildi";
    loadProfile();
  } catch (err) { status.textContent = err.message; }
};

// ------------------------------------------------------------ wiring

const welcomeNode = $("#welcome");
welcomeNode.querySelectorAll(".suggestions button").forEach((b) => (b.onclick = () => send(b.textContent)));

$("#composer").onsubmit = (e) => { e.preventDefault(); send($("#input").value); };
$("#input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send($("#input").value); }
});
$("#input").addEventListener("input", autosize);
$("#file-input").onchange = (e) => { state.files.push(...e.target.files); e.target.value = ""; renderAttachments(); };
$("#new-chat").onclick = newConversation;
$("#panel-close").onclick = closePanel;
$("#panel-back").onclick = panelBack;
$("#show-guide").onclick = showGuide;
document.querySelectorAll(".view-btn, #user-name").forEach((b) => (b.onclick = () => showView(b.dataset.view)));
window.addEventListener("hashchange", () => showView(location.hash.slice(1) || "sohbet"));

(async function init() {
  const me = await api("/api/ben");
  state.user = me.user;  // needed before rendering letters ("mine" vs. the other side)
  showMe(me);
  $("#monitoring-link").hidden = !me.admin;
  loadConversations();
  showView(["belgeler", "yazisma", "profil"].includes(location.hash.slice(1)) ? location.hash.slice(1) : "sohbet");
  refreshMailBadge();
})();
setInterval(refreshMailBadge, 60000);
