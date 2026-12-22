/* ============================================================
   Мини-рендерер Markdown (встроенный, без CDN — работает офлайн).
   Поддерживает подмножество, достаточное для LLM-ответов:
   заголовки, жирный/курсив, код (inline + блоки), списки,
   цитаты, ссылки, таблицы, горизонтальные линии.

   Почему свой, а не marked.js?
   - Офлайн-надёжность: сервер в локальной сети может не иметь
     интернета, CDN не загрузится.
   - Безопасность: весь вывод экранируется ДО вставки в DOM,
     поэтому XSS через ответ модели невозможен.
   ============================================================ */

(function (global) {
  "use strict";

  // Экранирование HTML-спецсимволов: ПЕРВЫЙ шаг, до всякой разметки.
  function escapeHtml(text) {
    return text
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // Инлайн-разметка: код, жирный, курсив, ссылки.
  // Работает на уже экранированном тексте.
  function inline(text) {
    return text
      // Код: `code` — до других правил, чтобы `**жирный**` внутри кода
      // не интерпретировался.
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      // Жирный: **текст** или __текст__
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/__([^_]+)__/g, "<strong>$1</strong>")
      // Курсив: *текст* или _текст_ (не внутри слов, чтобы
      // snake_case не ломался)
      .replace(/(^|\W)\*([^*\n]+)\*(?=\W|$)/g, "$1<em>$2</em>")
      .replace(/(^|\W)_([^_\n]+)_(?=\W|$)/g, "$1<em>$2</em>")
      // Ссылки: [текст](url) — только http/https, чтобы
      // javascript:-ссылки не попадали в DOM.
      .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g,
        '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  }

  // Разбивает строку таблицы на ячейки: "| a | b |" -> ["a", "b"].
  // Крайние пустые ячейки (от ведущих/хвостовых |) отбрасываются.
  function splitRow(row) {
    return row
      .split("|")
      .map((cell) => cell.trim())
      .filter((cell, idx, arr) => !(idx === 0 && cell === "") && !(idx === arr.length - 1 && cell === ""));
  }

  // Строка-разделитель таблицы: только -, :, | и пробелы, минимум один -.
  function isTableSeparator(line) {
    return line !== undefined && /^[\s|:-]*-[\s|:-]*$/.test(line) && line.includes("-");
  }

  // Собирает <table> из ячеек заголовка и строк данных.
  function renderTable(headerCells, rows) {
    const head = headerCells.map((c) => "<th>" + inline(c) + "</th>").join("");
    const body = rows
      .map((cells) => "<tr>" + cells.map((c) => "<td>" + inline(c) + "</td>").join("") + "</tr>")
      .join("");
    return (
      '<table><thead><tr>' + head + "</tr></thead><tbody>" + body + "</tbody></table>"
    );
  }

  // Разбивает исходный текст на строки и раскладывает по блокам.
  function render(markdown) {
    const lines = escapeHtml(markdown).split("\n");
    const html = [];
    let listType = null;   // "ul" | "ol" | null
    let inCode = false;
    let codeBuffer = [];
    let paragraph = [];

    function flushParagraph() {
      if (paragraph.length) {
        html.push("<p>" + inline(paragraph.join(" ")) + "</p>");
        paragraph = [];
      }
    }
    function closeList() {
      if (listType) {
        html.push("</" + listType + ">");
        listType = null;
      }
    }

    for (let i = 0; i < lines.length; i += 1) {
      const line = lines[i];

      // --- Блок кода ``` ---
      if (/^```/.test(line.trim())) {
        if (inCode) {
          html.push("<pre><code>" + codeBuffer.join("\n") + "</code></pre>");
          codeBuffer = [];
          inCode = false;
        } else {
          flushParagraph();
          closeList();
          inCode = true;
        }
        continue;
      }
      if (inCode) {
        codeBuffer.push(line);
        continue;
      }

      const trimmed = line.trim();

      // --- Пустая строка: конец абзаца/списка ---
      if (!trimmed) {
        flushParagraph();
        closeList();
        continue;
      }

      // --- Заголовки # .. ###### ---
      const heading = trimmed.match(/^(#{1,6})\s+(.*)$/);
      if (heading) {
        flushParagraph();
        closeList();
        const level = heading[1].length;
        html.push(`<h${level}>` + inline(heading[2]) + `</h${level}>`);
        continue;
      }

      // --- Горизонтальная линия ---
      if (/^(-{3,}|\*{3,})$/.test(trimmed)) {
        flushParagraph();
        closeList();
        html.push("<hr>");
        continue;
      }

      // --- Цитата ---
      const quote = trimmed.match(/^&gt;\s?(.*)$/);
      if (quote) {
        flushParagraph();
        closeList();
        html.push("<blockquote>" + inline(quote[1]) + "</blockquote>");
        continue;
      }

      // --- Список ---
      const ul = trimmed.match(/^[-*+]\s+(.*)$/);
      const ol = trimmed.match(/^\d+\.\s+(.*)$/);
      if (ul || ol) {
        flushParagraph();
        const want = ul ? "ul" : "ol";
        if (listType !== want) {
          closeList();
          html.push(`<${want}>`);
          listType = want;
        }
        html.push("<li>" + inline((ul || ol)[1]) + "</li>");
        continue;
      }

      // --- Таблица: строка с | + строка-разделитель (|---|---|) ---
      // Markdown-таблица состоит из: заголовочной строки, строки-разделителя
      // (ячейки из -, : и |), затем строк данных. Собираем всю таблицу
      // целиком, пока не встретим строку без |.
      if (trimmed.includes("|") && isTableSeparator(lines[i + 1])) {
        flushParagraph();
        closeList();
        const headerCells = splitRow(trimmed);
        const rows = [];
        i += 2; // пропускаем заголовок и разделитель
        while (i < lines.length && lines[i].trim().includes("|")) {
          rows.push(splitRow(lines[i].trim()));
          i += 1;
        }
        i -= 1; // цикл сам сделает i += 1
        html.push(renderTable(headerCells, rows));
        continue;
      }

      // --- Обычная строка абзаца ---
      closeList();
      paragraph.push(trimmed);
    }

    if (inCode && codeBuffer.length) {
      html.push("<pre><code>" + codeBuffer.join("\n") + "</code></pre>");
    }
    flushParagraph();
    closeList();
    return html.join("\n");
  }

  global.MD = { render: render, escapeHtml: escapeHtml };
})(window);