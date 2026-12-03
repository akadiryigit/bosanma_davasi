"use strict";
// Pure helpers for the documents explorer and research steps.
// Shared by the UI and tests/test_docs_js.py (run under Node).

const ROOT_LABELS = {
  rehber: "Delil rehberi",
  drive: "Google Drive delilleri",
  yazisma: "Avukat yazışması",
  yuklemeler: "Yüklemeler",
  calisma_yedegi: "Çalışma yedeği (claude.ai)",
  analizler: "Yapay zekâ analizleri",
};
const ROOT_ORDER = ["rehber", "drive", "yazisma", "yuklemeler", "analizler", "calisma_yedegi"];

const KIND_LABELS = { pdf: "PDF", image: "Fotoğraf", video: "Video", audio: "Ses", sheet: "Tablo", docx: "Word", text: "Metin" };
const KIND_ICONS = { pdf: "📄", image: "🖼️", video: "🎬", audio: "🎤", sheet: "📊", docx: "📝", text: "📃" };

function folderLabel(path) {
  const parts = path.split("/");
  const last = parts[parts.length - 1];
  return parts.length === 1 ? (ROOT_LABELS[last] || last) : last.replace(/_/g, " ");
}

// Folder tree from document categories: {path, name, count (incl. subfolders), children[]}
function buildTree(docs) {
  const root = { path: "", name: "Tümü", count: 0, children: [] };
  const nodes = { "": root };
  for (const d of docs) {
    const parts = d.category.split("/");
    let path = "";
    root.count++;
    for (const part of parts) {
      const parent = nodes[path];
      path = path ? `${path}/${part}` : part;
      if (!nodes[path]) {
        nodes[path] = { path, name: folderLabel(path), count: 0, children: [] };
        parent.children.push(nodes[path]);
      }
      nodes[path].count++;
    }
  }
  const rank = (p) => { const i = ROOT_ORDER.indexOf(p); return i < 0 ? 99 : i; };
  (function sortChildren(node, depth) {
    node.children.sort((a, b) => depth === 0 ? rank(a.path) - rank(b.path) : a.name.localeCompare(b.name, "tr"));
    node.children.forEach((c) => sortChildren(c, depth + 1));
  })(root, 0);
  return root;
}

function normalizeTr(s) {
  return (s || "").toLocaleLowerCase("tr").normalize("NFD").replace(/[̀-ͯ]/g, "").replace(/ı/g, "i");
}

// Filter by folder (optionally including subfolders), kind and search text; then sort.
function filterSort(docs, { folder = "", sub = true, kind = "", query = "", sort = "name" } = {}) {
  const q = normalizeTr(query.trim());
  let out = docs.filter((d) => {
    if (folder && !(d.category === folder || (sub && d.category.startsWith(folder + "/")))) return false;
    if (kind && d.kind !== kind) return false;
    if (q && !normalizeTr(`${d.title} ${d.name || ""} ${d.description || ""} ${d.note || ""}`).includes(q)) return false;
    return true;
  });
  const byName = (a, b) => a.title.localeCompare(b.title, "tr", { numeric: true });
  const cmp = {
    "name": byName,
    "date-desc": (a, b) => (b.mtime || 0) - (a.mtime || 0) || byName(a, b),
    "date-asc": (a, b) => (a.mtime || 0) - (b.mtime || 0) || byName(a, b),
    "added-desc": (a, b) => (b.added_at || "").localeCompare(a.added_at || "") || byName(a, b),
    "kind": (a, b) => (KIND_LABELS[a.kind] || a.kind).localeCompare(KIND_LABELS[b.kind] || b.kind, "tr") || byName(a, b),
    "size-desc": (a, b) => (b.size || 0) - (a.size || 0) || byName(a, b),
  }[sort] || byName;
  return out.slice().sort(cmp);
}

function formatSize(bytes) {
  if (bytes == null) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(0)} KB`;
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  return `${(bytes / 1024 ** 3).toFixed(2)} GB`;
}

function formatEpoch(seconds) {
  if (!seconds) return "";
  const d = new Date(seconds * 1000);
  const pad = (n) => String(n).padStart(2, "0");
  return `${pad(d.getDate())}.${pad(d.getMonth() + 1)}.${d.getFullYear()}`;
}

// Icon for a research step, from its Turkish label
function stepIcon(label) {
  if (/WhatsApp|Mesajlar/.test(label)) return "💬";
  if (/İletişim istatistik/.test(label)) return "📊";
  if (/Mevzuat|içtihat/.test(label)) return "⚖️";
  if (/Medya/.test(label)) return "🖼️";
  if (/yazışma/.test(label)) return "✉️";
  if (/Bağlantı/.test(label)) return "⟳";
  return "📄";
}

if (typeof module !== "undefined") {
  module.exports = { buildTree, filterSort, folderLabel, formatSize, formatEpoch, stepIcon, normalizeTr };
}
