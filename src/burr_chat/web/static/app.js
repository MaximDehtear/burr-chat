/* ============================================================
   burr-chat — клиентская логика (vanilla JS, без фреймворков).

   Архитектура фронтенда намеренно простая:
   - Состояние: currentSessionId + массив прикреплённых файлов.
   - Все обращения к API — через fetch; стриминг — через
     ReadableStream + TextDecoder (парсим SSE-события вручную).
   - DOM обновляется точечно (appendMessage), а не перерисовкой
     всего списка — стрим не должен «дёргаться».
   ============================================================ */

"use strict";

// ---------------- Состояние ----------------
let currentSessionId = null;
let pendingAttachments = []; // [{path, url, kind, name}]
let isStreaming = false;
// Флаг «искать в интернете» для следующего сообщения (кнопка 🔍).
let searchEnabled = false;
// Групповой чат: тип текущей сессии, карточки собеседников и режим
// выбора говорящего. Заполняются при открытии сессии (GET /api/sessions/{id}).
let currentMode = "classic"; // "classic" | "group"
let currentPersonas = []; // [{id, name, system_prompt, counter}]
let currentSpeakerMode = "dispatcher";
// Пауза между репликами собеседников (мс, 0 = без паузы). Заполняется
// при открытии сессии; редактируется в модалке настроек группы.
let currentGroupPauseMs = 0;
// Видимость панели карточек в главном окне (тумблер 🪪 в шапке).
// Сохраняется в localStorage: переживает перезагрузку страницы.
let personaBarVisible = localStorage.getItem("persona-bar-visible") !== "0";

// ---------------- Элементы ----------------
const $messages = document.getElementById("messages");
const $sessionList = document.getElementById("session-list");
const $chatTitle = document.getElementById("chat-title");
const $form = document.getElementById("chat-form");
const $input = document.getElementById("prompt-input");
const $sendBtn = document.getElementById("send-btn");
const $attachBtn = document.getElementById("attach-btn");
const $fileInput = document.getElementById("file-input");
const $searchBtn = document.getElementById("search-btn");
const $preview = document.getElementById("attachments-preview");
const $statusDot = document.getElementById("status-dot");
const $statusText = document.getElementById("status-text");

// ---------------- API ----------------
async function api(path, options = {}) {
  const response = await fetch(path, options);
  if (!response.ok) {
    let detail = response.statusText;
    try {
      const body = await response.json();
      detail = body.detail || detail;
    } catch { /* тело не JSON — используем statusText */ }
    throw new Error(detail);
  }
  return response;
}

// ---------------- Сессии ----------------
// Множество выбранных для массового удаления session_id.
// Выбор — через Ctrl+клик по сессии (как в файловых менеджерах).
const selectedForDelete = new Set();

async function loadSessions() {
  const sessions = await api("/api/sessions").then((r) => r.json());
  $sessionList.innerHTML = "";
  // Выбранные, которых больше нет в списке, убираем из выбора.
  const liveIds = new Set(sessions.map((s) => s.session_id));
  for (const id of selectedForDelete) {
    if (!liveIds.has(id)) selectedForDelete.delete(id);
  }
  for (const s of sessions) {
    const item = document.createElement("div");
    item.className = "session-item" + (s.session_id === currentSessionId ? " active" : "");
    item.dataset.sessionId = s.session_id;
    item.innerHTML =
      `<div class="session-text"><div class="title"></div><div class="meta"></div></div>` +
      `<button class="btn-delete" title="Удалить сессию">🗑</button>`;
    item.querySelector(".title").textContent = s.title;
    // Бейдж «групповой» — только у групповых сессий.
    const meta = `${s.turns} ${plural(s.turns, ["ход", "хода", "ходов"])}`;
    item.querySelector(".meta").textContent = s.mode === "group" ? `👥 ${meta}` : meta;

    // Клик по сессии:
    // - Ctrl+клик (или Cmd на macOS) — выбрать/снять выбор для удаления;
    // - обычный клик — открыть сессию.
    item.addEventListener("click", (e) => {
      if (e.ctrlKey || e.metaKey) {
        e.preventDefault();
        toggleSessionSelection(s.session_id);
      } else {
        openSession(s.session_id, s.title);
      }
    });

    // Кнопка удаления: stopPropagation, чтобы клик не открывал сессию.
    item.querySelector(".btn-delete").addEventListener("click", (e) => {
      e.stopPropagation();
      deleteSession(s.session_id, s.title);
    });
    $sessionList.appendChild(item);
  }
  updateBulkBar();
}

// Переключает выбор сессии (Ctrl+клик) и обновляет панель.
function toggleSessionSelection(sessionId) {
  if (selectedForDelete.has(sessionId)) selectedForDelete.delete(sessionId);
  else selectedForDelete.add(sessionId);
  // Подсветка выбранного элемента — классом, без перерисовки списка.
  const item = $sessionList.querySelector(`[data-session-id="${sessionId}"]`);
  if (item) item.classList.toggle("selected", selectedForDelete.has(sessionId));
  updateBulkBar();
}

// Панель «удалить выбранные» видна, когда есть selections.
function updateBulkBar() {
  const bar = document.getElementById("bulk-delete-bar");
  if (selectedForDelete.size > 0) {
    bar.hidden = false;
    document.getElementById("bulk-count").textContent = selectedForDelete.size;
  } else {
    bar.hidden = true;
  }
}

// Клик мимо сессий снимает выделение (стандартное поведение
// файловых менеджеров: пустой клик = сброс выбора).
$sessionList.addEventListener("click", (e) => {
  if (e.target === $sessionList && selectedForDelete.size > 0) {
    selectedForDelete.clear();
    for (const item of $sessionList.querySelectorAll(".session-item.selected")) {
      item.classList.remove("selected");
    }
    updateBulkBar();
  }
});

// Кнопка массового удаления (навешиваем один раз при старте).
document.getElementById("bulk-delete-btn").addEventListener("click", bulkDeleteSessions);

async function bulkDeleteSessions() {
  if (selectedForDelete.size === 0) return;
  const count = selectedForDelete.size;
  if (!confirm(`Удалить выбранные сессии (${count}) вместе с историей?`)) return;
  try {
    const result = await api("/api/sessions/bulk-delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_ids: [...selectedForDelete] }),
    }).then((r) => r.json());
    selectedForDelete.clear();
    // Если среди удалённых была открытая сессия — открываем другую.
    if (currentSessionId && !liveSessionIds().has(currentSessionId)) {
      currentSessionId = null;
    }
    const sessions = await api("/api/sessions").then((r) => r.json());
    if (sessions.length > 0) {
      await openSession(sessions[0].session_id, sessions[0].title);
    } else {
      await createSession();
    }
  } catch (err) {
    appendError(`Не удалось удалить сессии: ${err.message}`);
  }
}

// Актуальные id сессий на сервере (для проверки открытой сессии).
function liveSessionIds() {
  return new Set(
    [...$sessionList.querySelectorAll(".session-item")].map((el) => el.dataset.sessionId)
  );
}

async function deleteSession(sessionId, title) {
  // Подтверждение: удаление истории необратимо.
  if (!confirm(`Удалить сессию «${title}» вместе с историей?`)) return;
  try {
    await api(`/api/sessions/${sessionId}`, { method: "DELETE" });
    if (sessionId === currentSessionId) {
      // Удалили открытую сессию: открываем другую или создаём новую.
      currentSessionId = null;
      const sessions = await api("/api/sessions").then((r) => r.json());
      if (sessions.length > 0) {
        await openSession(sessions[0].session_id, sessions[0].title);
      } else {
        await createSession();
      }
    } else {
      await loadSessions();
    }
  } catch (err) {
    appendError(`Не удалось удалить сессию: ${err.message}`);
  }
}

function plural(n, forms) {
  const mod100 = n % 100, mod10 = n % 10;
  if (mod100 >= 11 && mod100 <= 14) return forms[2];
  if (mod10 === 1) return forms[0];
  if (mod10 >= 2 && mod10 <= 4) return forms[1];
  return forms[2];
}

async function createSession(mode = "classic") {
  const { session_id } = await api("/api/sessions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode }),
  }).then((r) => r.json());
  await loadSessions();
  openSession(session_id, mode === "group" ? "Групповой чат" : "Новый чат");
}

async function openSession(sessionId, title) {
  currentSessionId = sessionId;
  $chatTitle.textContent = title || "Сессия";
  $messages.innerHTML = "";
  clearAttachments();
  await loadSessions(); // подсветить активную

  const data = await api(`/api/sessions/${sessionId}`).then((r) => r.json());
  // Групповой режим: заполняем состояние карточек и показываем
  // соответствующие кнопки шапки (＋ собеседник, 👥 настройки).
  currentMode = data.mode || "classic";
  currentPersonas = data.personas || [];
  currentSpeakerMode = data.speaker_mode || "dispatcher";
  currentGroupPauseMs = data.group_pause_ms || 0;
  updateGroupHeaderButtons();

  for (const message of data.messages) {
    if (message.role === "user") {
      // Вложения из истории: {"path": "uploads/xxx.png", "kind": "image"}
      // превращаем в URL для отображения (/uploads/<имя файла>).
      const attachments = (message.attachments || []).map((a) => ({
        path: a.path,
        kind: a.kind,
        url: "/uploads/" + a.path.split(/[\\/]/).pop(),
        name: "",
      }));
      appendUserMessage(message.content, attachments, { name: "Вы", ts: message.ts });
    } else if (message.role === "persona") {
      // Реплика собеседника: имя + время в шапке пузыря.
      appendPersonaMessage(message.content, {
        name: message.name || "?",
        ts: message.ts,
        personaId: message.persona_id,
      });
    } else {
      appendBotMessage(message.content);
    }
  }
  scrollToEnd();
}

// Показывает кнопки «＋», «👥» и «🪪» только в групповом чате.
function updateGroupHeaderButtons() {
  const isGroup = currentMode === "group";
  document.getElementById("add-persona-btn").hidden = !isGroup;
  document.getElementById("group-settings-btn").hidden = !isGroup;
  document.getElementById("persona-bar-toggle").hidden = !isGroup;
  renderPersonaBar();
}

// ---------------- Панель карточек собеседников (главное окно чата) ----------------
const $personaBar = document.getElementById("persona-bar");
const $personaBarToggle = document.getElementById("persona-bar-toggle");

// Тумблер видимости панели: состояние в localStorage. Кнопка 🪪
// ALSO подсвечивается (.active), когда панель видна — пользователь
// сразу видит текущее состояние.
function applyPersonaBarVisibility() {
  const isGroup = currentMode === "group" && currentPersonas.length > 0;
  $personaBar.hidden = !isGroup || !personaBarVisible;
  $personaBarToggle.classList.toggle("active", personaBarVisible);
  $personaBarToggle.title = personaBarVisible
    ? "Скрыть карточки собеседников"
    : "Показать карточки собеседников";
}

$personaBarToggle.addEventListener("click", () => {
  personaBarVisible = !personaBarVisible;
  localStorage.setItem("persona-bar-visible", personaBarVisible ? "1" : "0");
  applyPersonaBarVisibility();
});

// Рендерит панель карточек: аватар-инициал + имя + остаток реплик.
// Активная (печатающая) карточка получает класс .active (зелёная
// подсветка) — вызывается из SSE-обработчика persona_start/persona_done.
function renderPersonaBar() {
  applyPersonaBarVisibility();
  if ($personaBar.hidden) return;
  $personaBar.innerHTML = "";
  for (const persona of currentPersonas) {
    const chip = document.createElement("div");
    chip.className = "persona-chip";
    chip.dataset.personaId = persona.id;
    chip.title = `${persona.name} — осталось ${persona.counter} ${plural(persona.counter, ["реплика", "реплики", "реплик"])}`;
    // Аватар: первая буква имени (инициал) — как в мессенджерах.
    const avatar = document.createElement("span");
    avatar.className = "persona-chip-avatar";
    avatar.textContent = persona.name.charAt(0).toUpperCase();
    const name = document.createElement("span");
    name.className = "persona-chip-name";
    name.textContent = persona.name;
    // Цифра = сколько сообщений осталось написать собеседнику.
    const counter = document.createElement("span");
    counter.className = "persona-chip-counter";
    counter.textContent = persona.counter;
    chip.appendChild(avatar);
    chip.appendChild(name);
    chip.appendChild(counter);
    chip.addEventListener("click", () => openEditPersonaModal(persona.id));
    chip.style.cursor = "pointer";
    $personaBar.appendChild(chip);
  }
}

// Подсвечивает карточку активного (печатающего) собеседника зелёным.
// personaId=null — снять подсветку со всех.
function setActivePersonaChip(personaId) {
  for (const chip of $personaBar.querySelectorAll(".persona-chip")) {
    chip.classList.toggle("active", personaId !== null && chip.dataset.personaId === personaId);
  }
}

// Живое уменьшение счётчика на карточке панели после реплики персоны
// (событие persona_done). Локально, без запроса к серверу; полная
// синхронизация придёт в событии done (event.counters).
function decrementPersonaCounter(personaId) {
  const persona = currentPersonas.find((p) => p.id === personaId);
  if (!persona) return;
  persona.counter = Math.max(0, persona.counter - 1);
  const chip = $personaBar.querySelector(`[data-persona-id="${personaId}"]`);
  if (chip) {
    const counterEl = chip.querySelector(".persona-chip-counter");
    if (counterEl) counterEl.textContent = persona.counter;
    chip.title = `${persona.name} — осталось ${persona.counter} ${plural(persona.counter, ["реплика", "реплики", "реплик"])}`;
  }
}

// ---------------- Сообщения ----------------
// Шапка сообщения: имя автора + время. У классических сообщений
// (старая история) ts нет — время скрывается, имя показывается только
// если передано явно (например, «Вы»).
function appendMessageHeader(div, name, ts) {
  if (!name && !ts) return;
  const header = document.createElement("div");
  header.className = "msg-header";
  if (name) {
    const nameEl = document.createElement("span");
    nameEl.className = "msg-author";
    nameEl.textContent = name; // textContent — безопасно от XSS
    header.appendChild(nameEl);
  }
  if (ts) {
    const timeEl = document.createElement("span");
    timeEl.className = "msg-time";
    timeEl.textContent = formatTime(ts);
    header.appendChild(timeEl);
  }
  div.appendChild(header);
}

// ISO-строка времени → «ЧЧ:ММ» в локальной таймзоне. Пустое/битое
// значение → пустая строка (время просто не показывается).
function formatTime(ts) {
  if (!ts) return "";
  const date = new Date(ts);
  if (isNaN(date.getTime())) return "";
  return date.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
}

function appendUserMessage(text, attachments = [], meta = {}) {
  const div = document.createElement("div");
  div.className = "msg user";
  appendMessageHeader(div, meta.name || "Вы", meta.ts);
  const textNode = document.createElement("div");
  textNode.textContent = text; // textContent — безопасно от XSS
  div.appendChild(textNode);
  for (const att of attachments) {
    div.appendChild(renderAttachment(att));
  }
  $messages.appendChild(div);
  scrollToEnd();
  return div;
}

function appendBotMessage(markdown) {
  const div = document.createElement("div");
  div.className = "msg bot";
  // Markdown.render экранирует вход, поэтому вставка через innerHTML безопасна.
  div.innerHTML = window.MD.render(markdown);
  $messages.appendChild(div);
  scrollToEnd();
  return div;
}

// Реплика AI-собеседника (групповой чат): свой класс .persona с
// акцентным цветом и шапкой «имя + время».
function appendPersonaMessage(markdown, meta = {}) {
  const div = document.createElement("div");
  div.className = "msg persona";
  if (meta.personaId) div.dataset.personaId = meta.personaId;
  appendMessageHeader(div, meta.name || "?", meta.ts);
  const body = document.createElement("div");
  body.className = "msg-body";
  body.innerHTML = window.MD.render(markdown);
  div.appendChild(body);
  $messages.appendChild(div);
  scrollToEnd();
  return div;
}

function appendError(text) {
  const div = document.createElement("div");
  div.className = "msg error";
  div.textContent = text;
  $messages.appendChild(div);
  scrollToEnd();
}

function renderAttachment(att) {
  const wrap = document.createElement("div");
  wrap.className = "attachment";
  if (att.kind === "image") {
    const img = document.createElement("img");
    img.src = att.url;
    img.alt = att.name || "изображение";
    wrap.appendChild(img);
  } else if (att.kind === "video") {
    const video = document.createElement("video");
    video.src = att.url;
    video.controls = true;
    wrap.appendChild(video);
  } else {
    // kind === "file": произвольный файл — карточка «скачать».
    // В LLM такие файлы не отправляются (модель их не понимает).
    const link = document.createElement("a");
    link.className = "file-card";
    link.href = att.url;
    link.download = att.name || "";
    link.innerHTML = `<span class="file-icon">📄</span><span class="file-label"></span>`;
    link.querySelector(".file-label").textContent = att.name || "файл";
    wrap.appendChild(link);
  }
  if (att.name && att.kind !== "file") {
    const name = document.createElement("div");
    name.className = "file-name";
    name.textContent = att.name;
    wrap.appendChild(name);
  }
  return wrap;
}

function scrollToEnd() {
  $messages.scrollTop = $messages.scrollHeight;
}

// ---------------- Вложения ----------------
$attachBtn.addEventListener("click", () => $fileInput.click());

// Кнопка 🔍: тумблер-переключатель. Включена — поиск разрешён для
// всех сообщений (состояние сохраняется, пока не выключишь).
// РЕШАЕТ модель: если вопрос про актуальные данные — она поищет,
// если нет — ответит по знаниям. Это «разрешение», а не «обязательный поиск».
$searchBtn.addEventListener("click", () => {
  searchEnabled = !searchEnabled;
  $searchBtn.classList.toggle("active", searchEnabled);
  $searchBtn.title = searchEnabled
    ? "Поиск разрешён (нажми ещё раз, чтобы выключить)"
    : "Разрешить модели поиск в интернете (если вопрос требует актуальных данных)";
});

$fileInput.addEventListener("change", async () => {
  if (!currentSessionId) {
    appendError("Сначала создайте или выберите сессию.");
    $fileInput.value = "";
    return;
  }
  for (const file of $fileInput.files) {
    const formData = new FormData();
    formData.append("file", file);
    try {
      const stored = await api(
        `/api/sessions/${currentSessionId}/files`,
        { method: "POST", body: formData }
      ).then((r) => r.json());
      pendingAttachments.push(stored);
    } catch (err) {
      appendError(`Файл «${file.name}»: ${err.message}`);
    }
  }
  $fileInput.value = "";
  renderPreview();
});

function renderPreview() {
  $preview.innerHTML = "";
  pendingAttachments.forEach((att, index) => {
    const chip = document.createElement("div");
    chip.className = "attachment-chip";
    if (att.kind === "image") {
      const img = document.createElement("img");
      img.src = att.url;
      chip.appendChild(img);
    } else if (att.kind === "video") {
      const icon = document.createElement("span");
      icon.textContent = "🎬";
      chip.appendChild(icon);
    } else {
      const icon = document.createElement("span");
      icon.textContent = "📄";
      chip.appendChild(icon);
    }
    const label = document.createElement("span");
    label.textContent = att.name;
    chip.appendChild(label);
    const remove = document.createElement("button");
    remove.className = "remove";
    remove.textContent = "✕";
    remove.title = "Убрать";
    remove.addEventListener("click", () => {
      pendingAttachments.splice(index, 1);
      renderPreview();
    });
    chip.appendChild(remove);
    $preview.appendChild(chip);
  });
}

function clearAttachments() {
  pendingAttachments = [];
  renderPreview();
}

// ---------------- Отправка + SSE-стрим ----------------
// Единая функция стрима: используется и для отправки сообщения
// пользователем, и для «продолжить дискуссию» (continue_discussion —
// ход без сообщения: бэкенд продолжает дискусию с чьей очереди).
async function streamTurn(body) {
  // Пустой «ботовский» пузырь, в который будем дописывать токены.
  const botDiv = document.createElement("div");
  botDiv.className = "msg bot";
  $messages.appendChild(botDiv);
  scrollToEnd();

  // Блок «размышлений» (reasoning): показывается отдельным свёрнутым
  // блоком над ответом, если модель думает (reasoning_effort > none).
  let reasoningDiv = null;
  let reasoningText = "";
  // Индикатор поиска: «🔍 Ищу в интернете...» пока идёт поиск.
  let searchDiv = null;

  let fullText = "";
  // Групповой чат: карта «persona_id → {div, text}» — на каждое событие
  // persona_token дописываем в пузырь СООТВЕТСТВУЮЩЕГО собеседника.
  // Создаётся лениво на первом persona_start.
  const personaBubbles = new Map();
  try {
    const response = await fetch(
      `/api/sessions/${currentSessionId}/messages`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }
    );
    if (!response.ok || !response.body) {
      throw new Error(`HTTP ${response.status}`);
    }

    // Ручной парсинг SSE из ReadableStream.
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      // События разделены двойным переводом строки.
      let boundary;
      while ((boundary = buffer.indexOf("\n\n")) !== -1) {
        const chunk = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        for (const line of chunk.split("\n")) {
          if (!line.startsWith("data: ")) continue;
          const event = JSON.parse(line.slice(6));
          if (event.type === "reasoning") {
            // Токен «размышлений»: копим и показываем в свёрнутом блоке.
            reasoningText += event.text;
            if (!reasoningDiv) {
              reasoningDiv = document.createElement("details");
              reasoningDiv.className = "reasoning";
              reasoningDiv.innerHTML =
                "<summary>💭 Размышления модели</summary><div class='reasoning-text'></div>";
              botDiv.before(reasoningDiv);
            }
            reasoningDiv.querySelector(".reasoning-text").textContent = reasoningText;
            scrollToEnd();
          } else if (event.type === "token") {
            fullText += event.text;
            botDiv.innerHTML = window.MD.render(fullText);
            scrollToEnd();
          } else if (event.type === "search_decision") {
            // Модель решила: нужен поиск или нет. Показываем решение.
            if (!searchDiv) {
              searchDiv = document.createElement("div");
              searchDiv.className = "search-info";
              botDiv.before(searchDiv);
            }
            searchDiv.textContent = event.needed
              ? "🔍 Модель решила: нужен поиск в интернете"
              : "🔍 Поиск не понадобился (вопрос без актуальных данных)";
            scrollToEnd();
          } else if (event.type === "search") {
            // Поиск выполнен: показываем «🔍 Найдено N результатов».
            if (!searchDiv) {
              searchDiv = document.createElement("div");
              searchDiv.className = "search-info";
              botDiv.before(searchDiv);
            }
            searchDiv.textContent = `🔍 Найдено ${event.count} результатов по запросу «${event.query}»`;
            scrollToEnd();
          } else if (event.type === "search_error") {
            // Поиск не удался: ход продолжается без результатов
            // (graceful degradation), но пользователь должен знать.
            appendError(`Поиск не сработал: ${event.text}`);
          } else if (event.type === "persona_start") {
            // Начало реплики собеседника: создаём его пузырь с шапкой
            // «имя + время» (лениво — по первому событию персоны).
            const bubble = appendPersonaMessage("", {
              name: event.name,
              ts: new Date().toISOString(),
              personaId: event.persona_id,
            });
            personaBubbles.set(event.persona_id, { div: bubble, text: "" });
            // Панель карточек: активная (печатающая) — зелёная подсветка.
            setActivePersonaChip(event.persona_id);
            // Дискуссия идёт — показываем кнопку «Вмешаться».
            showInterruptButton(true);
          } else if (event.type === "persona_token") {
            // Токен реплики собеседника: дописываем в его пузырь.
            const entry = personaBubbles.get(event.persona_id);
            if (entry) {
              entry.text += event.text;
              entry.div.querySelector(".msg-body").innerHTML = window.MD.render(entry.text);
              scrollToEnd();
            }
          } else if (event.type === "persona_done") {
            // Конец реплики: если пузырь остался пустым — убираем его.
            const entry = personaBubbles.get(event.persona_id);
            if (entry && !entry.text.trim()) entry.div.remove();
            // Подсветка активной карточки снята (говорит следующий).
            setActivePersonaChip(null);
            // Счётчик на карточке панели: реплика сказана — минус 1.
            // Живое обновление без запроса к серверу (сервершная
            // синхронизация придёт в событии done).
            decrementPersonaCounter(event.persona_id);
          } else if (event.type === "done") {
            // Ход завершён: сервер присылает актуальные счётчики персон
            // (event.counters = {persona_id: counter}). Синхронизируем
            // панель карточек — иначе счётчики «застревают» после хода.
            if (event.counters) {
              for (const persona of currentPersonas) {
                if (persona.id in event.counters) {
                  persona.counter = event.counters[persona.id];
                }
              }
              renderPersonaBar();
            }
            // Дискуссия закончилась (в т.ч. после вмешательства) —
            // прячем кнопку «Вмешаться» и восстанавливаем её состояние.
            showInterruptButton(false);
            $interruptBtn.disabled = false;
            $interruptBtn.textContent = "✋ Вмешаться";
          } else if (event.type === "error") {
            appendError(event.text);
          }
        }
      }
    }
  } catch (err) {
    appendError(`Не удалось получить ответ: ${err.message}`);
  } finally {
    // Если ответ пустой — убираем пустой пузырь (и reasoning/search, если были).
    if (!fullText) {
      botDiv.remove();
      if (reasoningDiv) reasoningDiv.remove();
      if (searchDiv) searchDiv.remove();
    }
    isStreaming = false;
    $sendBtn.disabled = false;
    $input.focus();
    loadSessions(); // обновить счётчик ходов в сайдбаре
  }
}

$form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const prompt = $input.value.trim();
  if (isStreaming) return;
  if (!currentSessionId) {
    appendError("Сначала создайте или выберите сессию.");
    return;
  }

  // Пустая отправка в ГРУППОВОМ чате = старт дискуссии без личного
  // сообщения пользователя (требование): бэкенд запускает фазу 1 по
  // режиму speaker_mode — по кругу первый в списке, диспетчер выбирает
  // моделью, случайно — случайная. В обычном чате пустая отправка
  // просто игнорируется (нечего отправлять).
  if (!prompt) {
    if (currentMode === "group" && currentPersonas.length > 0) {
      isStreaming = true;
      $sendBtn.disabled = true;
      await streamTurn({
        prompt: "",
        attachments: [],
        use_search: false,
        start_discussion: true,
      });
    }
    return;
  }

  isStreaming = true;
  $sendBtn.disabled = true;
  $input.value = "";
  autoResize();

  // Флаг поиска НЕ сбрасывается после отправки: кнопка 🔍 — это
  // переключатель-тумблер. Включил — поиск разрешён для ВСЕХ
  // следующих сообщений, пока пользователь сам не нажмёт ещё раз.
  // (Решает по-прежнему модель: разрешение ≠ обязательный поиск.)
  const useSearch = searchEnabled;

  // Показываем сообщение пользователя (с превью вложений).
  const attachmentsForDisplay = pendingAttachments.slice();
  appendUserMessage(prompt, attachmentsForDisplay, { name: "Вы", ts: new Date().toISOString() });
  clearAttachments();

  // В групповом чате без собеседников никто не отвечает: сообщение
  // сохранится, но стримить нечего. Показываем подсказку и не дёргаем SSE.
  if (currentMode === "group" && currentPersonas.length === 0) {
    isStreaming = false;
    $sendBtn.disabled = false;
    $input.focus();
    appendError("В групповом чате пока нет собеседников — добавьте их кнопкой ＋.");
    return;
  }

  await streamTurn({
    prompt,
    attachments: pendingAttachmentsForSend(attachmentsForDisplay),
    use_search: useSearch,
  });
});

// В state Burr вложения хранятся как {"path", "kind"} — те же ключи,
// что ожидает build_messages на сервере.
function pendingAttachmentsForSend(attachments) {
  return attachments.map((a) => ({ path: a.path, kind: a.kind }));
}

// ---------------- Автоувеличение textarea ----------------
function autoResize() {
  $input.style.height = "auto";
  $input.style.height = Math.min($input.scrollHeight, 200) + "px";
}
$input.addEventListener("input", autoResize);

// Enter — отправить, Shift+Enter — новая строка.
$input.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    $form.requestSubmit();
  }
});

// ---------------- Настройки ----------------
const $settingsBtn = document.getElementById("settings-btn");
const $settingsModal = document.getElementById("settings-modal");
const $settingsClose = document.getElementById("settings-close");
const $settingsSave = document.getElementById("settings-save");
const $settingsStatus = document.getElementById("settings-status");

$settingsBtn.addEventListener("click", openSettings);
$settingsClose.addEventListener("click", closeSettings);
// Клик по затемнению (вне самого модала) закрывает окно.
$settingsModal.addEventListener("click", (e) => {
  if (e.target === $settingsModal) closeSettings();
});
// Escape закрывает ЛЮБУЮ открытую модалку (настройки, собеседник, группа).
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  if (!$settingsModal.hidden) closeSettings();
  else if (!$personaModal.hidden) closePersonaModal();
  else if (!$editPersonaModal.hidden) closeEditPersonaModal();
  else if (!$groupModal.hidden) closeGroupModal();
});

async function openSettings() {
  $settingsModal.hidden = false;
  $settingsStatus.textContent = "";
  $settingsStatus.className = "settings-status";
  try {
    const s = await api("/api/settings").then((r) => r.json());
    document.getElementById("set-model").value = s.model;
    document.getElementById("set-effort").value = s.reasoning_effort;
    document.getElementById("set-max-tokens").value = s.max_output_tokens;
    document.getElementById("set-system-prompt").value = s.system_prompt;
    document.getElementById("set-context-turns").value = s.max_context_turns;
    // --- Поиск ---
    document.getElementById("set-searxng-url").value = s.searxng_url;
    document.getElementById("set-search-max").value = s.search_max_results;
    document.getElementById("set-search-snippet").value = s.search_snippet_chars;
    // Read-only информация об инфраструктуре.
    document.getElementById("info-base-url").textContent = s.base_url;
    document.getElementById("info-tracker").textContent = s.tracker_project;
    document.getElementById("info-db").textContent = s.db_path;
    document.getElementById("info-upload").textContent = s.max_upload_mb + " МБ";
  } catch (err) {
    $settingsStatus.textContent = "Не удалось загрузить настройки: " + err.message;
    $settingsStatus.className = "settings-status error";
  }
}

function closeSettings() {
  $settingsModal.hidden = true;
}

$settingsSave.addEventListener("click", async () => {
  $settingsStatus.textContent = "Сохранение…";
  $settingsStatus.className = "settings-status";
  try {
    const body = {
      model: document.getElementById("set-model").value.trim(),
      reasoning_effort: document.getElementById("set-effort").value,
      max_output_tokens: parseInt(document.getElementById("set-max-tokens").value, 10),
      system_prompt: document.getElementById("set-system-prompt").value,
      max_context_turns: parseInt(document.getElementById("set-context-turns").value, 10),
      // --- Поиск ---
      searxng_url: document.getElementById("set-searxng-url").value.trim(),
      search_max_results: parseInt(document.getElementById("set-search-max").value, 10),
      search_snippet_chars: parseInt(document.getElementById("set-search-snippet").value, 10),
    };
    await api("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    $settingsStatus.textContent = "✓ Сохранено";
    $settingsStatus.className = "settings-status ok";
    setTimeout(closeSettings, 800);
  } catch (err) {
    $settingsStatus.textContent = "Ошибка: " + err.message;
    $settingsStatus.className = "settings-status error";
  }
});

// ---------------- Кнопка «Новый чат» / «Групповой чат» ----------------
document.getElementById("new-session").addEventListener("click", () => {
  createSession("classic").catch((err) => appendError(err.message));
});
document.getElementById("new-group-btn").addEventListener("click", () => {
  createSession("group").catch((err) => appendError(err.message));
});

// ---------------- Групповой чат: модалка собеседника ----------------
const $personaModal = document.getElementById("persona-modal");
const $personaName = document.getElementById("persona-name");
const $personaCharacter = document.getElementById("persona-character");
const $personaStarter = document.getElementById("persona-starter");
const $personaStatus = document.getElementById("persona-status");

document.getElementById("add-persona-btn").addEventListener("click", openPersonaModal);
document.getElementById("persona-close").addEventListener("click", closePersonaModal);
document.getElementById("persona-cancel").addEventListener("click", closePersonaModal);
// Клик по затемнению закрывает модалку (тот же паттерн, что у настроек).
$personaModal.addEventListener("click", (e) => {
  if (e.target === $personaModal) closePersonaModal();
});
// Escape закрывает ЛЮБУЮ открытую модалку (настройки, собеседник, группа).
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  if (!$settingsModal.hidden) closeSettings();
  else if (!$personaModal.hidden) closePersonaModal();
  else if (!$groupModal.hidden) closeGroupModal();
});

async function openPersonaModal() {
  $personaModal.hidden = false;
  $personaStatus.textContent = "";
  $personaStatus.className = "settings-status";
  $personaStarter.value = "";
  // Сброс секции импорта: панель свёрнута, поля и результаты очищены.
  resetImportSection();
  // Автозаполнение имени и характера: серверный генератор (мгновенно).
  await suggestPersona();
}

async function suggestPersona() {
  try {
    const suggestion = await api("/api/personas/suggest").then((r) => r.json());
    $personaName.value = suggestion.name;
    $personaCharacter.value = suggestion.character;
  } catch (err) {
    $personaStatus.textContent = "Не удалось сгенерировать: " + err.message;
    $personaStatus.className = "settings-status error";
  }
}

// Кнопка 🎲: сгенерировать имя и характер заново.
document.getElementById("persona-dice").addEventListener("click", () => {
  suggestPersona();
});

// Единая точка добавления карточки собеседника в сессию. Используется и
// кнопкой «Добавить» (одна персона из формы), и импортом (несколько персон
// из файла): не дублируем логику POST + обновление локального состояния.
// Возвращает true при успехе (иначе бросает Error).
async function addPersonaCard(name, systemPrompt, starterText = "") {
  const result = await api(`/api/sessions/${currentSessionId}/personas`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      name: name,
      system_prompt: systemPrompt,
      starter_text: starterText,
    }),
  }).then((r) => r.json());
  // Карточка появляется в локальном состоянии; стартовое сообщение —
  // в чате (как реплика собеседника с именем и временем).
  currentPersonas.push(result.persona);
  if (result.message) {
    appendPersonaMessage(result.message.content, {
      name: result.message.name,
      ts: result.message.ts,
      personaId: result.message.persona_id,
    });
    scrollToEnd();
  }
  // Обновляем карточки в модалке настроек группы и панель в чате.
  renderPersonaCards();
  renderPersonaBar();
  return true;
}

// Кнопка «Добавить»: создаёт карточку собеседника (+ стартовое сообщение).
document.getElementById("persona-add").addEventListener("click", async () => {
  $personaStatus.textContent = "Добавление…";
  $personaStatus.className = "settings-status";
  try {
    await addPersonaCard(
      $personaName.value.trim(),
      $personaCharacter.value.trim(),
      $personaStarter.value.trim(),
    );
    closePersonaModal();
  } catch (err) {
    $personaStatus.textContent = "Ошибка: " + err.message;
    $personaStatus.className = "settings-status error";
  }
});

function closePersonaModal() {
  $personaModal.hidden = true;
}

// ---------------- Импорт собеседников из файла ----------------
// Пользователь грузит/вставляет лог чата (имена/ники + сообщения). Текст
// уходит на POST /api/personas/import: сервер отдаёт его LLM, которая находит
// участников, психологически профилирует каждого и возвращает карточки.
// Мы показываем их списком (имя можно поправить, карточку — убрать), а по
// кнопке «Добавить всех» создаём собеседников через addPersonaCard(). Общая
// часть системного промпта = значение поля «Характер» в форме (base_prompt).

const $importToggle = document.getElementById("persona-import-toggle");
const $importPanel = document.getElementById("persona-import-panel");
const $importFile = document.getElementById("persona-import-file");
const $importText = document.getElementById("persona-import-text");
const $importRun = document.getElementById("persona-import-run");
const $importStatus = document.getElementById("persona-import-status");
const $importResults = document.getElementById("persona-import-results");

// Состояние импорта: массив карточек {name, character, sample_messages[]}.
let importPersonas = [];

// Сброс секции к исходному состоянию (при открытии модалки и после импорта).
function resetImportSection() {
  $importPanel.hidden = true;
  $importFile.value = "";
  $importText.value = "";
  $importStatus.textContent = "";
  $importStatus.className = "settings-status";
  $importResults.innerHTML = "";
  $importResults.hidden = true;
  importPersonas = [];
}

// Переключатель панели «Импорт из файла».
$importToggle.addEventListener("click", () => {
  $importPanel.hidden = !$importPanel.hidden;
});

// Выбор файла: читаем как текст и подставляем в textarea (можно править).
$importFile.addEventListener("change", async () => {
  const file = $importFile.files && $importFile.files[0];
  if (!file) return;
  try {
    $importText.value = await file.text();
    setImportStatus(`Загружен файл: ${file.name}`, "ok");
  } catch (err) {
    setImportStatus("Не удалось прочитать файл: " + err.message, "error");
  }
});

function setImportStatus(text, kind) {
  $importStatus.textContent = text;
  $importStatus.className = "settings-status" + (kind ? " " + kind : "");
}

// Кнопка «Проанализировать»: отправляем текст + общую часть характера на сервер.
$importRun.addEventListener("click", async () => {
  const text = $importText.value.trim();
  if (!text) {
    setImportStatus("Вставьте или загрузите текст чата", "error");
    return;
  }
  $importRun.disabled = true;
  setImportStatus("Анализирую чат…", "");
  $importResults.hidden = true;
  $importResults.innerHTML = "";
  try {
    const data = await api("/api/personas/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        text: text,
        base_system_prompt: $personaCharacter.value.trim(),
      }),
    }).then((r) => r.json());
    importPersonas = Array.isArray(data.participants) ? data.participants : [];
    if (importPersonas.length === 0) {
      setImportStatus("Участники не найдены", "error");
      return;
    }
    renderImportResults();
    setImportStatus(`Найдено участников: ${importPersonas.length}`, "ok");
  } catch (err) {
    setImportStatus("Ошибка: " + err.message, "error");
  } finally {
    $importRun.disabled = false;
  }
});

// Отрисовка карточек-результатов: имя (редактируемое) + профиль + примеры.
function renderImportResults() {
  $importResults.innerHTML = "";
  importPersonas.forEach((persona, index) => {
    const card = document.createElement("div");
    card.className = "import-persona";

    const head = document.createElement("div");
    head.className = "import-persona-head";
    const nameInput = document.createElement("input");
    nameInput.type = "text";
    nameInput.className = "import-persona-name";
    nameInput.value = persona.name || "";
    nameInput.addEventListener("input", () => {
      persona.name = nameInput.value;
    });
    const removeBtn = document.createElement("button");
    removeBtn.type = "button";
    removeBtn.className = "import-persona-remove";
    removeBtn.title = "Убрать";
    removeBtn.textContent = "✕";
    removeBtn.addEventListener("click", () => {
      importPersonas.splice(index, 1);
      renderImportResults();
    });
    head.appendChild(nameInput);
    head.appendChild(removeBtn);
    card.appendChild(head);

    const character = document.createElement("div");
    character.className = "import-persona-character";
    character.textContent = persona.character || "";
    card.appendChild(character);

    const samples = Array.isArray(persona.sample_messages)
      ? persona.sample_messages.filter((s) => String(s).trim())
      : [];
    if (samples.length > 0) {
      const samplesEl = document.createElement("div");
      samplesEl.className = "import-persona-samples";
      samplesEl.textContent = "Примеры: " + samples.join(" · ");
      card.appendChild(samplesEl);
    }

    $importResults.appendChild(card);
  });

  // Кнопка «Добавить всех» под списком карточек.
  const actions = document.createElement("div");
  actions.className = "import-actions";
  const addAll = document.createElement("button");
  addAll.type = "button";
  addAll.className = "btn-save";
  addAll.textContent = "Добавить всех";
  addAll.addEventListener("click", addAllImportedPersonas);
  actions.appendChild(addAll);
  $importResults.appendChild(actions);

  $importResults.hidden = false;
}

// Добавление всех проанализированных участников в чат. system_prompt уже
// собран на сервере (профиль + общая часть характера из формы).
async function addAllImportedPersonas() {
  if (importPersonas.length === 0) return;
  setImportStatus("Добавляю участников…", "");
  let added = 0;
  try {
    for (const persona of importPersonas) {
      const name = String(persona.name || "").trim();
      if (!name) continue;
      await addPersonaCard(name, persona.system_prompt || persona.character || name);
      added += 1;
    }
    setImportStatus(`Добавлено участников: ${added}`, "ok");
    closePersonaModal();
  } catch (err) {
    setImportStatus("Ошибка при добавлении: " + err.message, "error");
  }
}

// ---------------- Групповой чат: модалка настроек ----------------
const $groupModal = document.getElementById("group-modal");
const $groupStatus = document.getElementById("group-status");
const $speakerMode = document.getElementById("speaker-mode");

document.getElementById("group-settings-btn").addEventListener("click", openGroupModal);
document.getElementById("group-close").addEventListener("click", closeGroupModal);
document.getElementById("group-save").addEventListener("click", closeGroupModal);
$groupModal.addEventListener("click", (e) => {
  if (e.target === $groupModal) closeGroupModal();
});

async function openGroupModal() {
  $groupModal.hidden = false;
  $groupStatus.textContent = "";
  $groupStatus.className = "settings-status";
  $speakerMode.value = currentSpeakerMode;
  document.getElementById("group-pause").value = currentGroupPauseMs;
  renderPersonaCards();
}

function closeGroupModal() {
  $groupModal.hidden = true;
}

// Карточки собеседников в модалке настроек: имя, характер (обрезка),
// остаток реплик. Имя через textContent — безопасно от XSS.
function renderPersonaCards() {
  const container = document.getElementById("persona-cards");
  container.innerHTML = "";
  if (currentPersonas.length === 0) {
    const empty = document.createElement("div");
    empty.className = "persona-cards-empty";
    empty.textContent = "Собеседников пока нет — добавьте кнопкой ＋ в шапке чата.";
    container.appendChild(empty);
    return;
  }
  for (const persona of currentPersonas) {
    const card = document.createElement("div");
    card.className = "persona-card";
    const name = document.createElement("div");
    name.className = "persona-card-name";
    name.textContent = persona.name;
    const character = document.createElement("div");
    character.className = "persona-card-character";
    // Показываем первую строку характера (до ~120 символов).
    const firstLine = String(persona.system_prompt || "").split("\n")[0];
    character.textContent = firstLine.length > 120 ? firstLine.slice(0, 117) + "…" : firstLine;
    const counter = document.createElement("div");
    counter.className = "persona-card-counter";
    counter.textContent = `✉ ${persona.counter} ${plural(persona.counter, ["реплика", "реплики", "реплик"])}`;
    card.appendChild(name);
    card.appendChild(character);
    card.appendChild(counter);
    card.addEventListener("click", () => openEditPersonaModal(persona.id));
    card.style.cursor = "pointer";
    container.appendChild(card);
  }
}

// Кнопка «Добавить» рядом со счётчиком: +N реплик каждому собеседнику.
// После успешного добавления — ПРОДОЛЖАЕМ дискуссию: закрываем окно и
// запускаем ход continue_discussion (бэкенд продолжит с того Speaking,
// чья очередь по ротации после последнего говорившего).
document.getElementById("group-counter-add").addEventListener("click", async () => {
  const amount = parseInt(document.getElementById("group-counter").value, 10);
  if (!amount || amount < 1) {
    $groupStatus.textContent = "Введите целое число >= 1";
    $groupStatus.className = "settings-status error";
    return;
  }
  $groupStatus.textContent = "Добавление…";
  $groupStatus.className = "settings-status";
  try {
    await api(`/api/sessions/${currentSessionId}/persona-counter`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ amount }),
    });
    // Синхронизируем локальные счётчики (сервер — источник истины).
    const data = await api(`/api/sessions/${currentSessionId}`).then((r) => r.json());
    currentPersonas = data.personas || [];
    renderPersonaCards();
    renderPersonaBar();
    $groupStatus.textContent = `✓ Добавлено по ${amount} реплик каждому`;
    $groupStatus.className = "settings-status ok";
    // Закрываем окно и продолжаем дискуссию (чья очередь — по ротации).
    closeGroupModal();
    continueGroupDiscussion();
  } catch (err) {
    $groupStatus.textContent = "Ошибка: " + err.message;
    $groupStatus.className = "settings-status error";
  }
});

// Ход «продолжить дискуссию» без сообщения пользователя: SSE-стрим
// с continue_discussion=true. Запускается после закрытия окна настроек
// группы (кнопка «Добавить» счётчика).
async function continueGroupDiscussion() {
  if (isStreaming || currentMode !== "group" || currentPersonas.length === 0) return;
  isStreaming = true;
  $sendBtn.disabled = true;
  await streamTurn({
    prompt: "",
    attachments: [],
    use_search: false,
    continue_discussion: true,
  });
}

// Смена режима выбора говорящего сохраняется сразу (PUT group-settings).
$speakerMode.addEventListener("change", async () => {
  try {
    await api(`/api/sessions/${currentSessionId}/group-settings`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ speaker_mode: $speakerMode.value }),
    });
    currentSpeakerMode = $speakerMode.value;
    $groupStatus.textContent = "✓ Режим сохранён";
    $groupStatus.className = "settings-status ok";
  } catch (err) {
    $groupStatus.textContent = "Ошибка: " + err.message;
    $groupStatus.className = "settings-status error";
  }
});

// Пауза между репликами (мс): сохраняется при изменении поля (change —
// после потери фокуса или стрелок у number-input). Значение 0 = без
// паузы; диапазон 0..60000 валидируется и на клиенте, и на сервере.
const $groupPause = document.getElementById("group-pause");
$groupPause.addEventListener("change", async () => {
  let value = parseInt($groupPause.value, 10);
  if (isNaN(value) || value < 0) value = 0;
  if (value > 60000) value = 60000;
  $groupPause.value = value;
  try {
    await api(`/api/sessions/${currentSessionId}/group-settings`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ speaker_mode: currentSpeakerMode, group_pause_ms: value }),
    });
    currentGroupPauseMs = value;
    $groupStatus.textContent =
      value > 0 ? `✓ Пауза ${value} мс сохранена` : "✓ Пауза отключена";
    $groupStatus.className = "settings-status ok";
  } catch (err) {
    $groupStatus.textContent = "Ошибка: " + err.message;
    $groupStatus.className = "settings-status error";
  }
});

// ---------------- Редактирование собеседника ----------------
const $editPersonaModal = document.getElementById("edit-persona-modal");
const $editPersonaName = document.getElementById("edit-persona-name");
const $editPersonaCharacter = document.getElementById("edit-persona-character");
const $editPersonaStatus = document.getElementById("edit-persona-status");

let editingPersonaId = null;  // id персоны, которую редактируем.

function openEditPersonaModal(personaId) {
  const persona = currentPersonas.find((p) => p.id === personaId);
  if (!persona) return;
  editingPersonaId = personaId;
  $editPersonaName.value = persona.name;
  $editPersonaCharacter.value = persona.system_prompt || "";
  $editPersonaStatus.textContent = "";
  $editPersonaStatus.className = "settings-status";
  $editPersonaModal.hidden = false;
}

function closeEditPersonaModal() {
  $editPersonaModal.hidden = true;
  editingPersonaId = null;
}

document.getElementById("edit-persona-close").addEventListener("click", closeEditPersonaModal);
document.getElementById("edit-persona-cancel").addEventListener("click", closeEditPersonaModal);
$editPersonaModal.addEventListener("click", (e) => {
  if (e.target === $editPersonaModal) closeEditPersonaModal();
});

document.getElementById("edit-persona-save").addEventListener("click", async () => {
  if (!editingPersonaId) return;
  const name = $editPersonaName.value.trim();
  const systemPrompt = $editPersonaCharacter.value.trim();
  if (!name) {
    $editPersonaStatus.textContent = "Имя не может быть пустым";
    $editPersonaStatus.className = "settings-status error";
    return;
  }
  $editPersonaStatus.textContent = "Сохранение…";
  $editPersonaStatus.className = "settings-status";
  try {
    const data = await api(`/api/sessions/${currentSessionId}/personas/${editingPersonaId}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, system_prompt: systemPrompt }),
    }).then((r) => r.json());
    // Синхронизируем локальные данные.
    currentPersonas = data.personas || [];
    renderPersonaCards();
    renderPersonaBar();
    closeEditPersonaModal();
  } catch (err) {
    $editPersonaStatus.textContent = "Ошибка: " + err.message;
    $editPersonaStatus.className = "settings-status error";
  }
});


// ---------------- Вмешательство в дискуссию ----------------
// Кнопка «✋ Вмешаться» в шапке: видна только во время группового хода
// (показывается на первом persona_start, скрывается на done). POST
// /api/sessions/{id}/interrupt — серверный флаг прерывает паузу
// stream_group, дискуссия завершается досрочно (всё сказанное
// сохраняется). После вмешательства пользователь может написать
// своё сообщение — оно попадёт в историю как обычный ход.
const $interruptBtn = document.getElementById("interrupt-btn");

function showInterruptButton(visible) {
  $interruptBtn.hidden = !visible;
}

$interruptBtn.addEventListener("click", async () => {
  if (!currentSessionId) return;
  try {
    await api(`/api/sessions/${currentSessionId}/interrupt`, { method: "POST" });
    // Кнопка скроется на событии done (дискуссия завершится сама).
    $interruptBtn.disabled = true;
    $interruptBtn.textContent = "⏳ Останавливаю…";
  } catch (err) {
    appendError("Не удалось прервать дискуссию: " + err.message);
  }
});

// ---------------- Старт ----------------
(async function init() {
  try {
    await loadSessions();
    $statusDot.classList.add("ok");
    $statusText.textContent = "онлайн";
    // Если есть сессии — открываем последнюю; иначе создаём новую.
    const sessions = await api("/api/sessions").then((r) => r.json());
    if (sessions.length > 0) {
      await openSession(sessions[0].session_id, sessions[0].title);
    } else {
      await createSession();
    }
  } catch (err) {
    $statusText.textContent = "ошибка соединения";
    appendError(`Сервер недоступен: ${err.message}`);
  }
})();