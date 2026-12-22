"""Сборка статического сайта документации из markdown-файлов.

Зачем нужен этот скрипт
-----------------------
GitHub Pages публикует статические файлы. Наши документы — это markdown
(``docs/*.md``, ``README.md``, ``AGENTS.md``). Скрипт превращает их в
мини-сайт: обёртывает каждый .md в HTML-страницу с оглавлением, тёмной
темой и навигацией, кладёт всё в ``_site/`` (артефакт для Pages).

Почему свой скрипт, а не mkdocs/sphinx?
- Ноль зависимостей: только stdlib (markdown не парсим глубоко —
  обёртка + базовая конвертация заголовков/ссылок).
- Документация проекта — это «образовательные заметки», а не API-референс;
  тяжёлый фреймворк здесь избыточен.
- Скрипт запускается в CI (``.github/workflows/docs.yml``) и локально.

Концепции, которые демонстрируются
-----------------------------------
- ``pathlib`` для работы с путями (кроссплатформенно).
- Простой regex-рендер markdown → HTML (заголовки, код, списки, ссылки).
  Полноценный markdown-парсер не нужен: наши файлы — связный текст с
  заголовками и кодом.
"""

from __future__ import annotations

import html
import re
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "_site"

# Страницы сайта: (source md, output html, title, section).
PAGES: list[tuple[Path, str, str, str]] = [
    (ROOT / "README.md", "index.html", "burr-chat — главная", "home"),
    (ROOT / "AGENTS.md", "agents.html", "AGENTS.md — руководство агента", "agents"),
    (ROOT / "docs" / "README.md", "docs/index.html", "Документация Burr — обзор", "docs"),
]

# Все файлы docs/*.md (кроме README — он уже в PAGES).
DOCS_FILES = sorted(
    (ROOT / "docs").glob("*.md"),
    key=lambda p: p.name,
)
for doc in DOCS_FILES:
    if doc.name == "README.md":
        continue
    PAGES.append(
        (doc, f"docs/{doc.stem}.html", doc.stem, "docs"),
    )

# CSS сайта (тёмная тема, как в burr-chat).
_CSS = """
:root {
  --bg: #0f1117; --bg-card: #161a23; --bg-code: #0d1017;
  --border: #2a3040; --text: #e6e9f0; --text-dim: #8b93a7;
  --accent: #4f8ef7; --radius: 10px;
}
* { box-sizing: border-box; }
body {
  margin: 0; background: var(--bg); color: var(--text);
  font-family: "Segoe UI", system-ui, sans-serif; font-size: 15px;
  line-height: 1.6;
}
.layout { display: flex; min-height: 100vh; }
nav.toc {
  width: 260px; min-width: 260px; background: var(--bg-card);
  border-right: 1px solid var(--border); padding: 16px;
  position: sticky; top: 0; height: 100vh; overflow-y: auto;
}
nav.toc .logo { font-weight: 700; font-size: 16px; margin-bottom: 12px; }
nav.toc .section { margin-bottom: 14px; }
nav.toc .section-title {
  font-size: 11px; text-transform: uppercase; color: var(--text-dim);
  letter-spacing: 0.5px; margin-bottom: 6px;
}
nav.toc a {
  display: block; color: var(--text); text-decoration: none;
  padding: 4px 8px; border-radius: 6px; font-size: 13px;
}
nav.toc a:hover { background: rgba(79, 142, 247, 0.12); color: var(--accent); }
nav.toc a.active { background: rgba(79, 142, 247, 0.18); color: var(--accent); font-weight: 600; }
main { flex: 1; padding: 32px 40px; max-width: 900px; }
h1 { font-size: 26px; margin-top: 0; }
h2 { font-size: 20px; margin-top: 28px; border-bottom: 1px solid var(--border);
    padding-bottom: 6px; }
h3 { font-size: 16px; margin-top: 20px; }
a { color: var(--accent); }
code {
  background: var(--bg-code); border-radius: 4px; padding: 1px 5px;
  font-family: Consolas, monospace; font-size: 13px;
}
pre {
  background: var(--bg-code); border: 1px solid var(--border);
  border-radius: 8px; padding: 12px 14px; overflow-x: auto;
}
pre code { background: none; padding: 0; }
blockquote {
  margin: 12px 0; padding-left: 12px; border-left: 3px solid var(--accent);
  color: var(--text-dim);
}
table { border-collapse: collapse; margin: 12px 0; }
th, td { border: 1px solid var(--border); padding: 6px 10px; text-align: left; }
th { background: var(--bg-card); }
ul, ol { padding-left: 22px; }
hr { border: none; border-top: 1px solid var(--border); margin: 24px 0; }
.footer { margin-top: 40px; color: var(--text-dim); font-size: 12px; }
@media (max-width: 800px) {
  .layout { flex-direction: column; }
  nav.toc { width: 100%; min-width: 0; height: auto; position: static; }
  main { padding: 20px; }
}
"""


def md_to_html(text: str) -> str:
    """Конвертирует markdown в HTML (базовый рендер для наших документов).

    Поддерживает: заголовки #..######, **bold**, *em*, `code`, ``` блоки,
    списки - / 1., ссылки [t](u), таблицы |, blockquote >, hr ---.
    Этого достаточно для наших образовательных заметок; полный CommonMark
    здесь не нужен (осознанное упрощение — см. докстринг модуля).
    """
    lines = text.split("\n")
    out: list[str] = []
    in_code = False
    code_buf: list[str] = []
    in_list = False
    list_type = ""
    in_table = False
    table_buf: list[str] = []

    def flush_list() -> None:
        nonlocal in_list
        if in_list:
            out.append(f"</{list_type}>")
            in_list = False

    def flush_table() -> None:
        nonlocal in_table, table_buf
        if in_table and table_buf:
            rows = [r for r in table_buf if r.strip()]
            if len(rows) >= 2:
                header = [c.strip() for c in rows[0].strip("|").split("|")]
                out.append("<table><thead><tr>")
                for cell in header:
                    out.append(f"<th>{inline(cell)}</th>")
                out.append("</tr></thead><tbody>")
                for row in rows[2:]:  # rows[1] — разделитель |---|
                    cells = [c.strip() for c in row.strip("|").split("|")]
                    out.append("<tr>")
                    for cell in cells:
                        out.append(f"<td>{inline(cell)}</td>")
                    out.append("</tr>")
                out.append("</tbody></table>")
            table_buf = []
            in_table = False

    def inline(s: str) -> str:
        """Инлайн-разметка: bold, em, code, ссылки."""
        s = html.escape(s)
        s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"\*(.+?)\*", r"<em>\1</em>", s)
        s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
        s = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', s)
        return s

    for line in lines:
        # Блоки кода ```
        if line.strip().startswith("```"):
            if in_code:
                out.append("<pre><code>" + html.escape("\n".join(code_buf)) + "</code></pre>")
                code_buf = []
                in_code = False
            else:
                flush_list()
                flush_table()
                in_code = True
            continue
        if in_code:
            code_buf.append(line)
            continue

        stripped = line.strip()

        # Таблицы
        if "|" in stripped and stripped.startswith("|"):
            flush_list()
            if not in_table:
                in_table = True
            table_buf.append(stripped)
            continue
        elif in_table:
            flush_table()

        # Заголовки
        m = re.match(r"^(#{1,6})\s+(.*)", stripped)
        if m:
            flush_list()
            level = len(m.group(1))
            out.append(f"<h{level}>{inline(m.group(2))}</h{level}>")
            continue

        # HR
        if stripped in ("---", "***", "___"):
            flush_list()
            out.append("<hr>")
            continue

        # Blockquote
        if stripped.startswith(">"):
            flush_list()
            out.append(f"<blockquote>{inline(stripped[1:].strip())}</blockquote>")
            continue

        # Списки
        m_ul = re.match(r"^[-*]\s+(.*)", stripped)
        m_ol = re.match(r"^\d+\.\s+(.*)", stripped)
        if m_ul or m_ol:
            new_type = "ul" if m_ul else "ol"
            if not in_list or list_type != new_type:
                flush_list()
                in_list = True
                list_type = new_type
                out.append(f"<{list_type}>")
            content = m_ul.group(1) if m_ul else m_ol.group(1)
            out.append(f"<li>{inline(content)}</li>")
            continue
        else:
            flush_list()

        # Пустая строка — разделитель
        if not stripped:
            continue

        # Обычный абзац
        out.append(f"<p>{inline(stripped)}</p>")

    flush_list()
    flush_table()
    if in_code and code_buf:
        out.append("<pre><code>" + html.escape("\n".join(code_buf)) + "</code></pre>")

    return "\n".join(out)


def build_toc(active: str) -> str:
    """Навигация: секции Home / Agents / Docs со ссылками на страницы."""
    sections: dict[str, list[tuple[str, str]]] = {"home": [], "agents": [], "docs": []}
    for _, out_path, title, section in PAGES:
        sections.setdefault(section, []).append((out_path, title))

    parts: list[str] = ['<nav class="toc">', '<div class="logo">🐝 burr-chat docs</div>']
    section_titles = {"home": "Проект", "agents": "Агенты", "docs": "Документация Burr"}
    for section, title in section_titles.items():
        parts.append(f'<div class="section"><div class="section-title">{title}</div>')
        for out_path, page_title in sections.get(section, []):
            active_cls = ' class="active"' if out_path == active else ""
            # Ссылка относительная: от текущей страницы до цели.
            href = _relative_href(active, out_path)
            parts.append(f'<a href="{href}"{active_cls}>{html.escape(page_title)}</a>')
        parts.append("</div>")
    parts.append("</nav>")
    return "\n".join(parts)


def _relative_href(from_page: str, to_page: str) -> str:
    """Относительный href от from_page до to_page (ambboth в одной структуре)."""
    to_rel = Path(to_page)
    # Все страницы лежат в _site; считаем от корня сайта.
    return str(to_rel).replace("\\", "/")


def build_page(source: Path, out_path: str, title: str) -> None:
    """Собирает одну HTML-страницу: TOC + контент + footer."""
    content = source.read_text(encoding="utf-8")
    body = md_to_html(content)
    toc = build_toc(out_path)
    page = f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{html.escape(title)} — burr-chat</title>
<style>{_CSS}</style>
</head>
<body>
<div class="layout">
{toc}
<main>
{body}
<div class="footer">Сгенерировано из {html.escape(str(source.relative_to(ROOT)))} •
burr-chat docs</div>
</main>

</div>
</body>
</html>
"""
    target = SITE / out_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(page, encoding="utf-8")


def main() -> None:
    """Собирает весь сайт в _site/."""
    if SITE.exists():
        shutil.rmtree(SITE)
    SITE.mkdir(parents=True)
    for source, out_path, title, _section in PAGES:
        if not source.exists():
            print(f"SKIP (нет файла): {source}")
            continue
        build_page(source, out_path, title)
        print(f"OK: {out_path}")
    # Копия verify.py как есть (не рендерим — это скрипт).
    verify_src = ROOT / "docs" / "verify.py"
    if verify_src.exists():
        (SITE / "docs").mkdir(parents=True, exist_ok=True)
        shutil.copy(verify_src, SITE / "docs" / "verify.py")
        print("OK: docs/verify.py (copied)")
    print(f"\nSite built: {SITE} ({len(PAGES)} pages)")


if __name__ == "__main__":
    main()
