"""FastAPI-приложение: роутеры, SSE-стриминг, раздача статики.

Зачем нужен этот модуль
-----------------------
Это «транспортный» слой: он превращает HTTP-запросы в вызовы сервисов
(SessionService, UploadStore) и Burr-приложения, а результаты — в JSON
или SSE-поток. Никакой бизнес-логики здесь нет.

Ключевые решения
----------------
1. **SSE (Server-Sent Events), а не WebSocket.**
   SSE — односторонний поток сервер→клиент поверх обычного HTTP. Для
   стриминга LLM этого достаточно (ответ только «течёт» вниз), а
   отладка проще: тот же URL открывается в браузере и в curl.
   Формат события: ``data: <json>\\n\\n``.

2. **Фабрика create_app(), а не глобальный app.**
   Тесты могут создать приложение со своими настройками (InMemory
   персистор, временная директория) без побочных эффектов на реальные
   файлы. Это тот же паттерн, что composition root в __main__.py.

3. **Блокирующий Burr внутри async-эндпоинтов.**
   Burr (стрим LLM) — синхронный и блокирующий. В async-эндпоинте его
   нельзя запускать напрямую в event loop (подвесит весь сервер).
   Решение: ``run_in_threadpool`` из starlette — функция уходит в
   отдельный поток, event loop свободен. Для SSE-генератора
   используем sync-генератор в StreamingResponse: starlette сам
   исполняет его в threadpool.

4. **Обрыв соединения клиента.**
   Когда клиент закрывает вкладку во время стрима, generator
   закрывается (GeneratorExit). Burr при досрочной остановке помечает
   шаг status="failed" — при следующем открытии сессии шаг повторится.
   Это документированное поведение 0.43.0 (docs/10-streaming.md).
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from pathlib import Path

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from burr_chat.config import Settings
from burr_chat.llm import ChatClient, ChatMessage, LLMError
from burr_chat.personas import (
    generate_character,
    generate_character_from_description,
    generate_name,
    new_persona,
)
from burr_chat.web.sessions import SessionService
from burr_chat.web.storage import UploadError, UploadStore

logger = logging.getLogger(__name__)

_WEB_DIR = Path(__file__).resolve().parent


class _ActiveStreams:
    """Реестр запущенных worker-потоков (генерация) по сессиям.

    Зачем нужен?
    Пользователь может УДАЛИТЬ чат во время генерации. Worker-поток
    (asyncio.to_thread) нельзя убить извне — Python не даёт примитивов
    для принудительного завершения потока. Единственный аккуратный
    способ — cooperative cancellation: флаг отмены, который worker
    проверяет в своих точках (итерация контейнера, пауза дискуссии).

    Почему не отмена asyncio-задачи?
    task.cancel() отменяет только await-точки event loop; worker —
    отдельный ОС-поток, его cancel() лишь помечает Future. Поток
    продолжит крутиться до конца. Поэтому флаг + проверки в worker'е.

    Почему dict, а не один глобальный флаг?
    Формально сервер однопользовательский (один стрим за раз), но
    bulk-delete и несколько вкладок теоретически могут запустить
    несколько worker'ов. Ключ = session_id: удаляем конкретную сессию
    — отменяем ЕЁ стрим, чужие не трогаем.

    Потокобезопасность: set/clear/pop вызываются из event loop
    (роутеры) и из worker-потока (finally). CPython-словарь с
    атомарными операциями достаточен; отдельный Lock — перестраховка
    на случай free-threaded Python.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._flags: dict[str, threading.Event] = {}

    def register(self, session_id: str) -> threading.Event:
        """Регистрирует worker сессии; возвращает его флаг отмены."""
        flag = threading.Event()
        with self._lock:
            self._flags[session_id] = flag
        return flag

    def unregister(self, session_id: str) -> None:
        """Снимает worker сессии с реестра (вызывается в finally)."""
        with self._lock:
            self._flags.pop(session_id, None)

    def cancel(self, session_id: str) -> bool:
        """Ставит флаг отмены worker'у сессии. True, если был найден."""
        with self._lock:
            flag = self._flags.get(session_id)
        if flag is None:
            return False
        flag.set()
        return True


# Реестр на всё приложение (создаётся в create_app и замыкается
# в роутерах/worker'ах — как current_settings).
_active_streams = _ActiveStreams()


class ChatRequest(BaseModel):
    """Тело POST-запроса на отправку сообщения."""

    prompt: str = ""
    # Вложения уже сохранены (/api/sessions/{id}/files) и передаются
    # как список {"path": ..., "kind": ...}.
    attachments: list[dict[str, str]] = []
    # Включить веб-поиск (SearXNG) для этого хода. Флаг из UI:
    # пользователь сам решает, нужен ли поиск конкретному вопросу.
    use_search: bool = False
    # Групповой чат: «продолжить дискуссию БЕЗ сообщения пользователя».
    # Ставится, когда пользователь добавил счётчик реплик в настройках
    # группы и закрыл окно: stream_group не добавляет сообщение в
    # историю, а продолжает дискусию с того Speaking, чья очередь по
    # ротации после последнего говорившего.
    continue_discussion: bool = False
    # Групповой чат: «СТАРТ дискуссии без сообщения» — пользователь
    # нажал «Отправить» с пустым полем. stream_group не добавляет
    # сообщение в историю и запускает фазу 1 обычным порядком
    # (по кругу — первый в списке; диспетчер — модель выбирает;
    # случайно — случайная).
    start_discussion: bool = False


class BulkDeleteRequest(BaseModel):
    """Тело POST-запроса на массовое удаление сессий.

    Почему отдельная модель, а не list[str] напрямую?
    FastAPI лучше валидирует и документирует именованные поля; плюс
    сюда легко добавить фильтры (например, "удалить все пустые") без
    смены контракта API.
    """

    session_ids: list[str]


class CreateSessionRequest(BaseModel):
    """Тело POST-запроса на создание сессии.

    mode: "classic" (обычный чат, ИИ отвечает) или "group" (групповой
    чат с AI-собеседниками). По умолчанию classic — старый клиент
    (без тела запроса) продолжает работать.
    """

    mode: str = "classic"


class AddPersonaRequest(BaseModel):
    """Тело POST-запроса на добавление собеседника в групповой чат.

    Все поля опциональны: пустое имя/характер генерируются сервером
    (кнопка «🎲» в модалке — это просто автозаполнение, сервер не
    доверяет клиенту и генерирует сам, если поля пусты).
    """

    name: str = ""
    system_prompt: str = ""
    # Стартовый текст = первое сообщение собеседника в чате.
    starter_text: str = ""


class ImportPersonasRequest(BaseModel):
    """Тело POST-запроса «Импортировать из файла» (модалка собеседника).

    Пользователь вставляет (или грузит из файла) лог реального чата,
    где под именами/никами идут сообщения. Сервер отдаёт текст LLM с
    просьбой найти участников, психологически профилировать каждого и
    вернуть СТРОГИЙ JSON. Поле ``base_system_prompt`` — общая часть
    системного промпта из формы «Добавить собеседника»: она приклеивается
    к характеристике каждого участника, чтобы импортированные персоны не
    теряли базовые правила группового чата (длина реплик, язык и т.п.).
    """

    # Текст чата (сырой лог). Может быть большим — сервер обрезает.
    text: str = ""
    # Общая часть системного промпта из формы добавления собеседника.
    base_system_prompt: str = ""


class PersonaCounterRequest(BaseModel):
    """Тело PUT-запроса: прибавить N реплик к счётчику каждого собеседника."""

    amount: int


class UpdatePersonaRequest(BaseModel):
    """Тело PUT-запроса: обновить имя и/или характер собеседника.

    Оба поля опциональны: если одно пустое — оно не меняется (или можно
    передать пустую строку, чтобы очистить, но обычно это не нужно).
    """

    name: str | None = None
    system_prompt: str | None = None


class GroupSettingsRequest(BaseModel):
    """Тело PUT-запроса: настройки группового чата.

    speaker_mode — режим выбора следующего говорящего
    (dispatcher/round_robin/random). group_pause_ms — пауза между
    репликами собеседников в мс (0 = без паузы); опциональна, чтобы
    старый клиент (только speaker_mode) продолжал работать.
    """

    speaker_mode: str
    group_pause_ms: int | None = None


class SettingsUpdate(BaseModel):
    """Тело PUT-запроса на изменение настроек.

    Почему только «безопасные» поля?
    base_url/api_key/db_path трогать из UI нельзя: смена адреса — это
    пересоздание SDK-клиента, а смена БД — потеря сессий. UI управляет
    только параметрами КАЧЕСТВА/ПОВЕДЕНИЯ модели, контекста и поиска.
    """

    model: str | None = None
    system_prompt: str | None = None
    max_context_turns: int | None = None
    max_output_tokens: int | None = None
    reasoning_effort: str | None = None
    # --- Поиск ---
    searxng_url: str | None = None
    search_max_results: int | None = None
    search_snippet_chars: int | None = None


def create_app(settings: Settings, chat_client: ChatClient) -> FastAPI:
    """Фабрика FastAPI-приложения (composition root для веба)."""
    from burr.core.persistence import SQLitePersister

    from burr_chat.application import build_streaming_application
    from burr_chat.search import SearXNGProvider

    # --- Инфраструктура: создаётся ОДИН раз при старте ---
    persister = SQLitePersister.from_values(db_path=str(settings.db_path), table_name="burr_state")
    persister.initialize()  # обязательно до передачи в builder
    sessions = SessionService(settings, persister)
    uploads = UploadStore(settings.uploads_dir, settings.max_upload_bytes)
    # Поисковый провайдер: один httpx-клиент и кэш на всё приложение.
    # Settings подменяются в рантайме (PUT /api/settings) — провайдер
    # читает settings из current_settings[0] при каждом вызове search,
    # поэтому изменения URL/лимитов применяются сразу.
    search_provider = SearXNGProvider(settings)

    # mutable-контейнер для рантайм-настроек: chat_client.settings
    # заменяется на НОВЫЙ Settings при PUT /api/settings (данныеclass
    # frozen=True — мутация запрещена, поэтому подменяем целиком).
    current_settings: list[Settings] = [settings]

    app = FastAPI(title="burr-chat", docs_url=None, redoc_url=None)

    # --- Раздача загруженных файлов и статического фронтенда ---
    settings.uploads_dir.mkdir(parents=True, exist_ok=True)
    app.mount(
        "/uploads",
        StaticFiles(directory=str(settings.uploads_dir)),
        name="uploads",
    )

    # ------------------------------------------------------------------
    # Страница
    # ------------------------------------------------------------------
    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(_WEB_DIR / "templates" / "index.html")

    app.mount(
        "/static",
        StaticFiles(directory=str(_WEB_DIR / "static")),
        name="static",
    )

    # ------------------------------------------------------------------
    # Настройки
    # ------------------------------------------------------------------
    @app.get("/api/settings")
    async def get_settings() -> dict[str, object]:
        """Текущие настройки для формы в UI.

        api_key и base_url НЕ отдаём: ключ — секрет, а адрес сервера
        UI не меняет. Отдаём только то, что можно осмысленно показать
        и отредактировать.
        """
        s = current_settings[0]
        return {
            "model": s.model,
            "system_prompt": s.system_prompt,
            "max_context_turns": s.max_context_turns,
            "max_output_tokens": s.max_output_tokens,
            "reasoning_effort": s.reasoning_effort,
            "reasoning_efforts": list(Settings.REASONING_EFFORTS),
            # --- Поиск ---
            "searxng_url": s.searxng_url,
            "search_max_results": s.search_max_results,
            "search_snippet_chars": s.search_snippet_chars,
            "search_enabled": bool(s.searxng_url.strip()),
            # Метаданные сервера (read-only): показываются в UI как справка.
            "base_url": s.base_url,
            "tracker_project": s.tracker_project,
            "db_path": str(s.db_path),
            "max_upload_mb": s.max_upload_bytes // (1024 * 1024),
        }

    @app.put("/api/settings")
    async def update_settings(body: SettingsUpdate) -> dict[str, object]:
        """Обновляет настройки «качества модели» в рантайме.

        Почему replace, а не mutate?
        Settings — frozen dataclass (immutable by design). Правильный
        способ «изменить» — собрать НОВЫЙ экземпляр через dataclasses.replace
        и подставить его в контейнер. Все потоки, читающие current_settings[0],
        увидят новый объект (атомарная подмена ссылки в CPython).

        Валидация: validate_runtime() поймает неверный reasoning_effort
        или нулевые лимиты — клиент получит 400 с понятным сообщением.
        """
        from dataclasses import replace

        from burr_chat.config import ConfigError

        s = current_settings[0]
        try:
            new_settings = replace(
                s,
                model=body.model if body.model is not None else s.model,
                system_prompt=(
                    body.system_prompt if body.system_prompt is not None else s.system_prompt
                ),
                max_context_turns=(
                    body.max_context_turns
                    if body.max_context_turns is not None
                    else s.max_context_turns
                ),
                max_output_tokens=(
                    body.max_output_tokens
                    if body.max_output_tokens is not None
                    else s.max_output_tokens
                ),
                reasoning_effort=(
                    body.reasoning_effort.lower()
                    if body.reasoning_effort is not None
                    else s.reasoning_effort
                ),
                # --- Поиск ---
                searxng_url=(
                    body.searxng_url.strip() if body.searxng_url is not None else s.searxng_url
                ),
                search_max_results=(
                    body.search_max_results
                    if body.search_max_results is not None
                    else s.search_max_results
                ),
                search_snippet_chars=(
                    body.search_snippet_chars
                    if body.search_snippet_chars is not None
                    else s.search_snippet_chars
                ),
            )
            new_settings.validate_runtime()
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        current_settings[0] = new_settings
        # Клиент читает settings в build_messages/stream_complete через
        # chat_client.settings — подменяем и там.
        chat_client.settings = new_settings
        logger.info(
            "Settings updated: model=%s effort=%s",
            new_settings.model,
            new_settings.reasoning_effort,
        )
        return await get_settings()

    # ------------------------------------------------------------------
    # Сессии
    # ------------------------------------------------------------------
    @app.get("/api/sessions")
    async def list_sessions() -> list[dict[str, object]]:
        return [
            {
                "session_id": s.session_id,
                "title": s.title,
                "turns": s.turns,
                "updated_at": s.updated_at,
                "mode": s.mode,
            }
            for s in sessions.list_sessions()
        ]

    @app.post("/api/sessions", status_code=201)
    async def create_session(body: CreateSessionRequest | None = None) -> dict[str, str]:
        # Тело опционально: старый клиент шлёт POST без тела — получаем
        # classic. Валидация mode: неизвестное значение → 400.
        mode = body.mode if body is not None else "classic"
        if mode not in ("classic", "group"):
            raise HTTPException(status_code=400, detail="mode должен быть classic или group")
        session_id = sessions.create_session(mode)
        return {"session_id": session_id, "mode": mode}

    @app.delete("/api/sessions/{session_id}", status_code=204)
    async def delete_session(session_id: str) -> None:
        """Удаляет сессию вместе с историей.

        Почему 204, а не 404 для несуществующей сессии?
        DELETE идемпотентен по HTTP-спеке: повторное удаление уже
        удалённого ресурс — успешная операция (состояние сервера не
        изменилось). Клиенту важно знать «сессии больше нет», а не
        «была ли она вообще». 204 No Content — стандартный ответ.

        Акуратная остановка генерации: если для сессии идёт worker
        (стрим LLM), сначала ставим ему флаг отмены — worker перестанет
        читать контейнер и завершится. Только ПОСЛЕ этого удаляем
        запись из БД: иначе Burr-персистор worker'а попытался бы
        сохранить шаг в уже удалённую сессию (или, наоборот, удаление
        прошло бы между шагами worker'а, и он «воскресил» бы сессию).
        """
        # 1. Отменяем запущенный стрим (если есть). Worker увидит флаг
        # на следующей итерации контейнера и выйдет сам.
        _active_streams.cancel(session_id)
        # 2. Удаляем сессию (БД + файлы).
        sessions.delete_session(session_id)

    @app.post("/api/sessions/bulk-delete")
    async def bulk_delete_sessions(body: BulkDeleteRequest) -> dict[str, int]:
        """Удаляет несколько сессий за один запрос.

        Почему POST, а не DELETE с телом?
        Тело в DELETE — нестандартно (не все прокси/клиенты его
        передают), поэтому массовые операции принято делать через
        POST с явным именем действия. Возвращаем число удалённых —
        клиенту полезно знать, что реально было удалено (идемпотентность:
        несуществующие id просто не удалены).

        Почему не транзакция на весь список?
        SQLite-персистор выполняет DELETE по одному запросу на id;
        оборвать всё или ничего здесь не имеет смысла — каждая сессия
        удаляется независимо, а повторный запрос доудалит остаток.

        Акуратная остановка: для каждой сессии сначала отменяем
        запущенный worker (флаг), потом удаляем — как в DELETE.
        """
        deleted = 0
        for session_id in body.session_ids:
            # Отменяем стрим сессии, если он идёт (не ждём конца —
            # worker сам завершится на следующей итерации контейнера).
            _active_streams.cancel(session_id)
            if sessions.delete_session(session_id):
                deleted += 1
        return {"deleted": deleted}

    @app.get("/api/sessions/{session_id}")
    async def get_session(session_id: str) -> dict[str, object]:
        history = sessions.load_history(session_id)
        if history is None:
            raise HTTPException(status_code=404, detail="Сессия не найдена")
        return {
            "session_id": history.session_id,
            "messages": history.messages,
            # Групповой режим: карточки собеседников и режим выбора
            # говорящего — UI рисует карточки и показывает настройки.
            "mode": history.mode,
            "personas": history.personas,
            "speaker_mode": history.speaker_mode,
            # Пауза между репликами (мс) — UI показывает в модалке группы.
            "group_pause_ms": history.group_pause_ms,
        }

    # ------------------------------------------------------------------
    # Групповой чат: собеседники и настройки
    # ------------------------------------------------------------------
    @app.get("/api/personas/suggest")
    async def suggest_persona() -> dict[str, str]:
        """Предложение имени и характера для модалки «добавить собеседника».

        Генерация серверная и детерминированно-случайная (без LLM):
        мгновенный отклик кнопки «🎲» и работа офлайн. Уникальность
        имени в рамках сессии обеспечивает вызывающий код (существующие
        имена не передаются — повтор допустим, пользователь увидит
        предложение и может поправить вручную).
        """
        name = generate_name()
        return {"name": name, "character": generate_character(name)}

    @app.post("/api/sessions/{session_id}/personas", status_code=201)
    async def add_persona(session_id: str, body: AddPersonaRequest) -> dict[str, object]:
        """Добавляет карточку собеседника в групповой чат.

        Сессия может быть «заготовлена», но ещё не материализована в БД
        (первый ход не сделан) — add_persona создаёт запись с mode="group"
        сама. Проверка режима выполняется только если сессия уже есть в БД
        и её mode != "group" (классический чат нельзя перевести в групповой).
        """
        existing = sessions.load_history(session_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Сессия не найдена")
        has_db_record = sessions.has_db_record(session_id)
        if has_db_record and existing.mode != "group":
            raise HTTPException(
                status_code=400, detail="Собеседники добавляются только в групповой чат"
            )
        existing_names = {str(p.get("name", "")) for p in existing.personas}
        name = body.name.strip() or generate_name(existing_names)
        system_prompt = body.system_prompt.strip() or generate_character(name)
        persona = new_persona(
            name=name,
            system_prompt=system_prompt,
            counter=current_settings[0].group_default_counter,
            existing_names=existing_names,
        )
        result = sessions.add_persona(session_id, persona, body.starter_text)
        return result

    @app.post("/api/personas/import")
    async def import_personas(body: ImportPersonasRequest) -> dict[str, object]:
        """«Импортировать из файла»: из сырого лога чата — карточки собеседников.

        Пользователь вставляет (или грузит из файла) лог переписки с
        именами/никами и сообщениями. Текст отдаётся LLM, которая находит
        реальных участников, психологически профилирует каждого и
        возвращает СТРОГИЙ JSON. Для каждого участника строится карточка:
        его профиль склеивается с ОБЩЕЙ частью системного промпта из формы
        «Добавить собеседника» (``base_system_prompt``), чтобы импортированные
        персоны не теряли базовые правила группового чата.

        Endpoint НЕ пишет в сессию — это «черновик»: он отдаёт список
        карточек, а фронтенд показывает их в модалке и добавляет выбранные
        через обычный POST /personas. Так импорт остаётся предсказуемым и
        не мутирует state без явного действия пользователя.
        """
        text = body.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="Текст чата пуст")
        # Обрезаем сверху по символам: длинный лог всё равно не влезет в
        # контекст целиком, а обрыв «с хвоста» сохраняет начало диалога.
        if len(text) > _IMPORT_MAX_CHARS:
            text = text[:_IMPORT_MAX_CHARS]

        prompt = _import_analysis_prompt(text, body.base_system_prompt)
        messages: list[ChatMessage] = [
            {
                "role": "system",
                "content": "Ты — анализатор диалогов. Отвечай только строгим JSON.",
            },
            {"role": "user", "content": prompt},
        ]

        def _analyze() -> str:
            # chat_client.complete() блокирующий (HTTP к LLM): уводим в
            # threadpool, чтобы не подвесить event loop (тот же паттерн,
            # что у Burr-стрима в send_message).
            return chat_client.complete(messages)

        try:
            raw = await asyncio.to_thread(_analyze)
        except LLMError as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Не удалось проанализировать чат: {exc}",
            ) from exc
        except ValueError as exc:
            # LLM вернула не-JSON: это не «наша» ошибка конфигурации, а
            # сбой формата ответа — переводим в 502 с понятным текстом.
            raise HTTPException(
                status_code=502, detail=f"Модель вернула не разобранная: {exc}"
            ) from exc

        try:
            parsed = _parse_llm_json(raw)
        except ValueError as exc:
            raise HTTPException(
                status_code=502, detail=f"Модель вернула не разобранная: {exc}"
            ) from exc

        raw_participants = parsed.get("participants")
        if not isinstance(raw_participants, list):
            raw_participants = []

        counter = current_settings[0].group_default_counter
        language = str(parsed.get("language") or "") or None

        participants: list[dict[str, object]] = []
        for item in raw_participants:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "")).strip()
            character = str(item.get("character", "")).strip()
            if not name and not character:
                continue
            # Имя-заглушка, если модель не дала его: генерируем читабельное.
            if not name:
                name = generate_name({str(p.get("name", "")) for p in participants})
            # Формируем системный промпт из описания характера участника.
            # НЕ включаем sample_messages (текст из проанализированных чатов)
            # в системный промпт — это нарушает требование.
            profile = character or "Участник группового чата."
            system_prompt = generate_character_from_description(name, profile)
            samples = item.get("sample_messages")
            sample_list = (
                [str(s) for s in samples if str(s).strip()] if isinstance(samples, list) else []
            )
            participants.append(
                {
                    "name": name,
                    "character": profile,
                    "system_prompt": system_prompt,
                    "sample_messages": sample_list,
                    "counter": counter,
                }
            )

        return {"participants": participants, "language": language}

    @app.put("/api/sessions/{session_id}/persona-counter")
    async def add_persona_counter(session_id: str, body: PersonaCounterRequest) -> dict[str, int]:
        """Кнопка «Добавить» в настройках группового чата: +N каждому."""
        if body.amount < 1:
            raise HTTPException(status_code=400, detail="amount должен быть >= 1")
        affected = sessions.add_counter(session_id, body.amount)
        return {"affected": affected}

    @app.put("/api/sessions/{session_id}/personas/{persona_id}")
    async def update_persona(
        session_id: str, persona_id: str, body: UpdatePersonaRequest
    ) -> dict[str, object]:
        """Редактирование собеседника: имя и/или характер.

        Клик по карточке в панели или в модалке настроек открывает форму
        редактирования. Оба поля опциональны: если одно не передано (None)
        — оно остаётся прежним. Пустая строка clears поле (редкий случай).
        """
        existing = sessions.load_history(session_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Сессия не найдена")
        # Найдём текущую персону, чтобы подставить старые значения для полей,
        # которые не передали.
        persona_dict = next((p for p in existing.personas if p.get("id") == persona_id), None)
        if persona_dict is None:
            raise HTTPException(status_code=404, detail="Собеседник не найден")
        name = body.name if body.name is not None else str(persona_dict.get("name", ""))
        system_prompt = (
            body.system_prompt
            if body.system_prompt is not None
            else str(persona_dict.get("system_prompt", ""))
        )
        if not name.strip():
            raise HTTPException(status_code=400, detail="Имя не может быть пустым")
        if not sessions.update_persona(session_id, persona_id, name, system_prompt):
            raise HTTPException(status_code=500, detail="Не удалось обновить собеседника")
        # Возвращаем обновлённую сессию (клиент синхронизирует currentPersonas).
        history = sessions.load_history(session_id)
        return {
            "persona": next((p for p in history.personas if p.get("id") == persona_id), None),
            "personas": history.personas,
        }

    @app.put("/api/sessions/{session_id}/group-settings")
    async def update_group_settings(
        session_id: str, body: GroupSettingsRequest
    ) -> dict[str, object]:
        """Сохраняет настройки группового чата: режим говорящего и паузу.

        group_pause_ms опционален: старый клиент шлёт только
        speaker_mode — пауза не меняется. Валидация диапазона та же,
        что в Settings.validate_runtime (0..60000 мс).
        """
        if body.speaker_mode not in Settings.SPEAKER_MODES:
            raise HTTPException(
                status_code=400,
                detail=f"speaker_mode должен быть одним из {', '.join(Settings.SPEAKER_MODES)}",
            )
        if body.group_pause_ms is not None and (
            body.group_pause_ms < 0 or body.group_pause_ms > 60_000
        ):
            raise HTTPException(status_code=400, detail="group_pause_ms должен быть 0..60000")
        if not sessions.set_speaker_mode(session_id, body.speaker_mode):
            raise HTTPException(status_code=404, detail="Сессия не найдена")
        if body.group_pause_ms is not None:
            sessions.set_group_pause_ms(session_id, body.group_pause_ms)
        return {"speaker_mode": body.speaker_mode, "group_pause_ms": body.group_pause_ms}

    @app.post("/api/sessions/{session_id}/interrupt")
    async def interrupt_group(session_id: str) -> dict[str, bool]:
        """Просит запущенную групповую дискуссию остановиться.

        Кнопка «Вмешаться» во фронтенде: пользователь хочет вставить
        своё сообщение между репликами собеседников. Флаг проверяется
        в паузе stream_group (см. application.request_group_interrupt) —
        дискуссия завершается досрочно, всё сказанное сохраняется.

        Почему 200, а не 404 для несуществующей сессии?
        Флаг глобальный (одна дискуссия за раз на сервере); если
        дискуссии нет — просто нечего прерывать, ответ успешен.
        """
        from burr_chat.application import request_group_interrupt

        request_group_interrupt()
        return {"interrupted": True}

    # ------------------------------------------------------------------
    # Загрузка файлов
    # ------------------------------------------------------------------
    @app.post("/api/sessions/{session_id}/files")
    async def upload_file(session_id: str, file: UploadFile) -> dict[str, object]:
        # Читаем весь файл в память: лимит 100 МБ делает это допустимым,
        # а потоковая запись с проверкой magic bytes усложнила бы код.
        content = await file.read()
        try:
            stored = uploads.save(file.filename or "file", content, file.content_type)
        except UploadError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "path": str(stored.path),
            "url": stored.url_path,
            "kind": stored.kind,
            "name": stored.original_name,
        }

    # ------------------------------------------------------------------
    # Отправка сообщения + SSE-стрим ответа
    # ------------------------------------------------------------------
    @app.post("/api/sessions/{session_id}/messages")
    async def send_message(session_id: str, body: ChatRequest) -> StreamingResponse:
        """Запускает ход диалога и стримит токены ответом SSE.

        Почему Burr крутится ЦЕЛИКОМ в одном worker-потоке?
        Это обход бага Burr 0.43.0: внутри ``call_post`` стоит
        ``_run_call_var.get(dict)`` — в default передан ТИП dict вместо {}.
        Contextvar устанавливается в потоке, вызвавшем stream_result, но
        starlette исполняет каждый ``next()`` синхронного генератора в
        threadpool-ПOTOKE с другим контекстом → contextvar=None →
        ``app.uid in dict`` → TypeError. Решение: весь стрим (построение
        графа + итерация контейнера) выполняется в ОДНОМ потоке через
        asyncio.to_thread, а токены складываются в asyncio.Queue,
        которую асинхронный генератор читает и отдаёт клиенту.

        Побочный плюс: SQLite-персистор создаётся в том же потоке, где
        используется (sqlite3 требует этого).
        """
        # Пустое сообщение допустимо при continue_discussion (ход из
        # настроек группы) и start_discussion (пустая отправка в
        # групповом чате = старт дискуссии). В остальных случаях — 400.
        if not body.prompt.strip() and not (body.continue_discussion or body.start_discussion):
            raise HTTPException(status_code=400, detail="Пустое сообщение")

        # Тип сессии нужен worker'у: в групповом режиме первый ход
        # записывает mode="group" в state (read_prompt принимает mode
        # как input). Классический режим его просто игнорирует.
        session_meta = sessions.load_history(session_id)
        session_mode = session_meta.mode if session_meta is not None else "classic"

        queue: asyncio.Queue = asyncio.Queue()
        _sentinel = object()  # сигнал «поток закончил работу»
        # Флаг отмены: удаляется ли сессия во время генерации. Worker
        # проверяет его в точках итерации контейнера; stream_group
        # дополнительно прерывается по interrupt-флагам (пауза/вмешательство).
        cancel_flag = _active_streams.register(session_id)

        def worker() -> None:
            """Весь блокирующий Burr — в одном потоке, один контекст."""
            from burr.core.persistence import SQLitePersister

            # Персистор создаётся ЗДЕСЬ: sqlite3-соединение привязано
            # к создавшему его потоку (sqlite3.check_same_thread).
            request_persister = SQLitePersister.from_values(
                db_path=str(settings.db_path), table_name="burr_state"
            )
            request_persister.initialize()

            try:
                app_graph = build_streaming_application(
                    settings, chat_client, request_persister, session_id, search_provider
                )
                node, container = app_graph.stream_result(
                    halt_after=["stream_llm", "stream_group", "finish"],
                    inputs={
                        "prompt": body.prompt,
                        "attachments": body.attachments,
                        "use_search": body.use_search,
                        "mode": session_mode,
                        # Групповой чат: ход «продолжить дискуссию» без
                        # сообщения пользователя (из настроек группы).
                        "continue_discussion": body.continue_discussion,
                        # Групповой чат: старт дискуссии с пустой
                        # отправки (первый ход по режиму speaker_mode).
                        "start_discussion": body.start_discussion,
                    },
                )
                if node is None:
                    queue.put_nowait(("error", "Граф не знает, куда идти"))
                    return
                if node.name == "finish":
                    queue.put_nowait(("done", {"turns": 0}))
                    return

                # Итерация контейнера и stream_result — в одном потоке,
                # поэтому contextvar Burr установлен и баг не проявляется.
                # Контейнер отдаёт два вида результатов: {"token": ...}
                # (ответ) и {"reasoning": ...} («размышления» модели при
                # reasoning_effort > none). Оба идут в очередь как события.
                # В групповом режиме добавляются persona_start /
                # persona_token / persona_done — UI рисует отдельный
                # «пузырь» на каждую реплику собеседника.
                for result in container:
                    # Акуратная остановка при удалении сессии: флаг
                    # ставит DELETE-роутер. Проверяем на КАЖДОЙ итерации
                    # контейнера — worker перестаёт читать результаты и
                    # выходит; Burr-шаг будет помечен failed и при
                    # следующем открытии сессии повторится (но сессия
                    # удалена — повторяться нечему).
                    if cancel_flag.is_set():
                        logger.info("Stream cancelled (session deleted): %s", session_id)
                        break
                    token = result.get("token")
                    if token:
                        queue.put_nowait(("token", token))
                    reasoning = result.get("reasoning")
                    if reasoning:
                        queue.put_nowait(("reasoning", reasoning))
                    # События поиска: «найдено N результатов» или ошибка
                    # поиска (graceful degradation — ход продолжается).
                    search_info = result.get("search")
                    if search_info:
                        queue.put_nowait(("search", search_info))
                    search_error = result.get("search_error")
                    if search_error:
                        queue.put_nowait(("search_error", search_error))
                    # События группового чата: начало/токены/конец реплики.
                    persona_start = result.get("persona_start")
                    if persona_start:
                        queue.put_nowait(("persona_start", persona_start))
                    persona_token = result.get("persona_token")
                    if persona_token:
                        queue.put_nowait(("persona_token", persona_token))
                    persona_done = result.get("persona_done")
                    if persona_done:
                        queue.put_nowait(("persona_done", persona_done))

                _final, state = container.get()
                history = state.get("history", [])
                # Счётчики персон для фронтенда: панель карточек
                # обновляет остатки реплик по событию done (иначе
                # счётчики на карточках «застывают» после хода).
                personas_state = state.get("personas", [])
                counters = {
                    str(p.get("id", "")): int(p.get("counter", 0))
                    for p in personas_state
                    if isinstance(p, dict)
                }
                queue.put_nowait(("done", {"turns": len(history), "counters": counters}))
            except LLMError as exc:
                logger.error("Stream failed for session %s: %s", session_id, exc)
                queue.put_nowait(("error", str(exc)))
            except Exception:
                # Неизвестная ошибка: логируем полностью, клиенту —
                # общее сообщение (не раскрываем внутренности).
                logger.exception("Unexpected error in stream for %s", session_id)
                queue.put_nowait(("error", "Внутренняя ошибка сервера"))
            finally:
                # Снимаем worker с реестра (иначе флаг остался бы в
                # словаре — утечка при каждом ходе) и сигнал «поток
                # закончил работу». При отмене (сессия удалена)
                # sentinel не нужен: клиент уже отключился, но кладём
                # его же — sse_generator может всё ещё ждать.
                _active_streams.unregister(session_id)
                # Сессия удалена во время хода: Burr успевает записать
                # failed-шаг ПОСЛЕ удаления (персистор worker'а —
                # отдельное соединение, DELETE его не останавливает).
                # Без этой чистки сессия «воскресает» в сайдбаре.
                # Вычистляем записи этой сессии и каталог трекера.
                if cancel_flag.is_set():
                    _cleanup_deleted_session(request_persister, settings, session_id)
                queue.put_nowait(_sentinel)

        async def sse_generator():
            # Worker стартует в отдельном потоке; event loop свободен.
            # Если клиент отключится, генератор отменится — worker
            # доработает в фон и его результаты просто соберёт GC
            # (очистка Burr в этом случае не критична: шаг будет
            # повторён при следующем открытии сессии).
            task = asyncio.create_task(asyncio.to_thread(worker))
            try:
                while True:
                    item = await queue.get()
                    if item is _sentinel:
                        break
                    kind, payload = item
                    if kind == "token":
                        yield _sse({"type": "token", "text": payload})
                    elif kind == "reasoning":
                        yield _sse({"type": "reasoning", "text": payload})
                    elif kind == "search":
                        yield _sse({"type": "search", **payload})
                    elif kind == "search_error":
                        yield _sse({"type": "search_error", "text": payload})
                    elif kind == "persona_start":
                        yield _sse({"type": "persona_start", **payload})
                    elif kind == "persona_token":
                        yield _sse({"type": "persona_token", **payload})
                    elif kind == "persona_done":
                        yield _sse({"type": "persona_done", **payload})
                    elif kind == "error":
                        yield _sse({"type": "error", "text": payload})
                    elif kind == "done":
                        yield _sse({"type": "done", **payload})
            finally:
                # Отмена при обрыве соединения: ждём завершения worker,
                # чтобы не оставить висящий поток (shield не нужен —
                # worker сам по себе безопасен).
                if not task.done():
                    task.cancel()

        return StreamingResponse(
            sse_generator(),
            media_type="text/event-stream",
            headers={
                # Заголовки, отключающие буферизацию прокси:
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",  # nginx
            },
        )

    return app


def _sse(data: dict[str, object]) -> str:
    """Форматирует одно событие в формате Server-Sent Events.

    Спецификация SSE требует: строка "data: <payload>" и ПУСТАЯ строка
    в конце (двойной перевод строки) — это граница события. Payload
    сериализуем в JSON, поэтому кавычки и переводы строк внутри
    текста безопасны.
    """
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


def _parse_llm_json(raw: str) -> dict[str, object]:
    """Вытащить JSON-объект из ответа LLM, даже если он обёрнут в текст.

    Модель часто добавляет преамбулу или оборачивает объект в
    markdown-заборчик. Ищем первую «{» и парсим сбалансированный объект
    по счётчику скобок (учитывая строки и экранированные кавычки), а не
    «до последней }» — так корректно работать вложенные объекты и скобки
    внутри строк.
    """
    text = raw.strip()
    start = text.find("{")
    if start < 0:
        raise ValueError("в ответе модели нет JSON-объекта")
    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                candidate = text[start : i + 1]
                parsed = json.loads(candidate)
                if not isinstance(parsed, dict):
                    raise ValueError("модель вернула не объект")
                return parsed
    raise ValueError("JSON-объект в ответе модели не закрыт")


# Ограничение на объём текста, который уйдёт в LLM за один импорт.
# Символьный лимит (а не токенный): он грубее, но не требует токенизатора
# и защищает и промпт, и кошелёк. 100k символов ≈ десятки тысяч слов чата.
_IMPORT_MAX_CHARS = 100_000


def _import_analysis_prompt(text: str, base_system_prompt: str) -> str:
    """Собрать промпт для LLM: найти участников чата и профилировать их.

    Задача — из сырого лога чата (имена/ники + сообщения под ними)
    выделить РЕАЛЬНЫХ участников, для каждого сделать психологический
    профиль и стиль речи по его собственным сообщениям, и вернуть
    СТРОГИЙ JSON (без markdown и пояснений). Язык вывода = язык чата.
    """
    base = base_system_prompt.strip()
    if base:
        base_note = (
            "Общая базовая часть системного промпта, которую нужно "
            'ПРИКЛЕИТЬ к характеристике каждого участника:\n"""' + base + '"""'
        )
    else:
        base_note = "Общей базовой части нет — приклей к каждому участнику только его профиль."
    return f"""Ты — анализатор диалогов. Ниже — сырой лог чата. Под именами или
никами идут сообщения их авторов.

Твоя задача:
1. Определить РЕАЛЬНЫХ участников этой переписки (людей/собеседников),
у которых есть собственные сообщения. Не включай системных ботов,
уведомления и «залипшие» service-строки.
2. Для каждого участника собрать его типичные сообщения и сделать
психологический профиль и стилевую характеристику: темперамент, манера
речи (длина реплик, сленг, эмодзи, пунктуация), типичные темы,
эмоциональный тон, отношение к собеседникам. Опирайся на ЕГО сообщения.
3. Сформулировать для каждого короткий системный промпт-характеристику
(2-4 предложения), описывающую его характер и манеру общения.

{base_note}

Верни СТРОГО JSON-объект без markdown-заборчиков и без пояснений.
Схема ответа:
{{
  "language": "<ru|en|ro>",
  "participants": [
    {{
      "name": "<имя или ник из лога>",
      "character": "<психологический профиль и стиль речи>",
      "sample_messages": ["<1-3 типичные реплики участника>"]
    }}
  ]
}}

Правила: имя бери из лога как есть (ник). Если участников несколько —
верни всех в порядке появления. Если участников не нашлось — верни
{{"language": "...", "participants": []}}.

=== ЛОГ ЧАТА ===
{text}
=== КОНЕЦ ЛОГА ==="""


def _cleanup_deleted_session(persister, settings: Settings, session_id: str) -> None:
    """Вычистляет следы удалённой сессии после отменённого worker'а.

    Почему это нужно?
    DELETE удаляет записи из БД, но worker-поток в этот момент ещё
    жив: Burr-персистор worker'а (отдельное sqlite-соединение) успевает
    записать failed-шаг ПОСЛЕ удаления — сессия «воскресает» в
    сайдбаре. Worker видит cancel_flag и сам доочищает:

    1. DELETE всех записей сессии из burr_state (параметризованный
       SQL — как в SessionService.delete_session; у SQLitePersister
       0.43.0 нет delete-метода).
    2. Удаление каталога трекера ~/.burr/<project>/<session_id>
       (graph.json, log.jsonl, steps/) — иначе сироты на диске.

    Вызывается из worker-потока (свой персистор, свой контекст) —
    sqlite3.check_same_thread соблюдён. Ошибки логируются, но не
    пробрасываются: worker уже завершается, ронять его нельзя.
    """
    try:
        cursor = persister.connection.cursor()
        try:
            cursor.execute(
                f"DELETE FROM {persister.table_name} WHERE app_id = ? AND partition_key = ?",
                (session_id, settings.tracker_project),
            )
            persister.connection.commit()
        finally:
            cursor.close()
        logger.info("Cleaned up deleted session records: %s", session_id)
    except Exception:  # noqa: BLE001 - не роняем завершающийся worker
        logger.warning("Cleanup of deleted session failed: %s", session_id, exc_info=True)
    try:
        import shutil

        tracker_root = Path.home() / ".burr" / settings.tracker_project / session_id
        if tracker_root.is_dir():
            shutil.rmtree(tracker_root, ignore_errors=True)
            logger.info("Cleaned up tracker dir of deleted session: %s", session_id)
    except Exception:  # noqa: BLE001
        logger.warning("Tracker cleanup failed: %s", session_id, exc_info=True)
