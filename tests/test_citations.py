"""The citation chips in the chat UI (dava/static/citations.js), run under Node."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS = Path(__file__).resolve().parent.parent / "dava" / "static" / "citations.js"


def link(text: str) -> str:
    script = f"const {{linkCitations}} = require({json.dumps(str(JS))}); process.stdout.write(linkCitations({json.dumps(text)}));"
    return subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout


pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def test_square_and_round_brackets_become_chips():
    out = link("Kira 1.470 € [B:86 s.2] ve dekont (B:46).")
    assert 'data-b="86" data-p="2"' in out and 'data-b="46" data-p=""' in out
    assert "[B:" not in out and "(B:" not in out


def test_page_ranges_become_chips():
    for ref in ["[B:86 s.1–3]", "[B:86 s.1-3]", "(B:86 s. 1 – 3)"]:
        out = link(f"Depozito 3.840 € {ref}")
        assert 'data-b="86" data-p="1"' in out and "s.1–3" in out, ref


def test_messages_media_and_lists():
    out = link("Bkz. [M:105054, M:105064] ve [F:00000380-PHOTO-2022-05-11-09-37-12.jpg] [F:IMG_2610.MOV]")
    assert out.count('class="cite" data-m=') == 2
    assert "📷" in out and "🎬" in out


def test_ordinary_brackets_and_markdown_links_untouched():
    for text in ["(bkz. TMK m.166)", "[link](https://x.y)", "[Not: B planı]", "(Boşanma: 2026)"]:
        assert link(text) == text


def test_file_names_are_escaped():
    out = link('[F:a"><img src=x onerror=alert(1)>.jpg]')
    assert "<img" not in out
