"use strict";
// Shared by the chat UI and tests/test_citations.py (run under Node).

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// Turn [M:123], [B:6 s.12], [F:file.jpg] (also "(B:6 s.12)" and several
// comma-separated refs inside one bracket) into clickable chips
function linkCitations(markdown) {
  return markdown.replace(/\[([MBF]:[^\]\n]+?)\]|\(([MBF]:[^)\n]+?)\)/g, (whole, square, round) => {
    const inner = square || round;
    const parts = inner.split(/\s*[,;]\s*(?=[MBF]:)/);
    const chips = parts.map((p) => {
      let m;
      if ((m = p.match(/^M:\s*(\d+)$/))) return `<a class="cite" data-m="${m[1]}">💬 ${m[1]}</a>`;
      // page or page range: "B:86 s.2", "B:86 s.1–3" (the chip opens the first page)
      if ((m = p.match(/^B:\s*(\d+)(?:\s*s\.?\s*(\d+)(?:\s*[-–]\s*(\d+))?)?$/)))
        return `<a class="cite" data-b="${m[1]}" data-p="${m[2] || ""}">📄 B${m[1]}${m[2] ? " s." + m[2] + (m[3] ? "–" + m[3] : "") : ""}</a>`;
      if ((m = p.match(/^F:\s*(.+)$/))) {
        const name = m[1].trim();
        const icon = /\.(mp4|mov|mkv)$/i.test(name) ? "🎬" : /\.(opus|m4a|mp3|ogg|wav)$/i.test(name) ? "🎤" : "📷";
        return `<a class="cite" data-f="${escapeHtml(name)}">${icon} ${escapeHtml(name.replace(/^\d+-/, "").slice(0, 28))}</a>`;
      }
      return null;
    });
    return chips.every(Boolean) ? chips.join(" ") : whole;
  });
}

if (typeof module !== "undefined") module.exports = { linkCitations, escapeHtml };
