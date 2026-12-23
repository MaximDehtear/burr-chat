"""Сервис сессий: создание, список, загрузка истории.

Зачем нужен этот модуль
-----------------------
Бизнес-логика работы с сессиями НЕ должна жить в HTTP-роутерах. Роутер
парсит запрос и сериализует ответ; здесь же — правила: как создаётся
идентификатор сессии, как из состояния Burr достаётся история чата,
какой формат отдаём фронту.

Важный факт из разведки (проверено в docs/07-persistence.md):
``LocalTrackingClient.list_app_ids()`` — заглушка, возвращает [].
Поэтому источником истины для списка сессий служит SQLitePersister:
он реально хранит состояние каждого прогона (app_id) и умеет
``list_app_ids(partition_key)``.

Почему один персистор на всё приложение?
SQLitePersister потокобезопасен для нашего сценария (сервер один,
записи последовательные), а его initialize() вызывается один раз при
старте. Создавать персистор на каждый запрос — расточительно и опасно
(гонки за файл БД).
"""

from __future__ import annotations

import logging
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from burr.core import State
from burr.core.persistence import SQLitePersister

from burr_chat.config import Settings
from burr_chat.personas import Persona

logger = logging.getLogger(__name__)

PARTITION_KEY_ATTR = "partition_key"

# Позиция записей state, сделанных ВНЕ Burr-хода (add_persona /
# add_counter / set_speaker_mode): всегда "stream_llm".
#
# Почему именно "stream_llm"? Два ограничения, и эта позиция
# удовлетворяет обоим:
#
# 1. RESUME. Burr при старте хода ставит PRIOR_STEP=position
#    последней записи и вызывает get_next_node(prior_step) — ищет
#    переход ИЗ этой позиции. Для "stream_llm" в графе есть переход
#    stream_llm → read_prompt, поэтому resume корректно попадает в
#    entrypoint. Выдуманная позиция (например "manual") не имеет
#    исходящих переходов → get_next_node вернёт None →
#    ValueError "Cannot stream result -- no next action found".
#
# 2. UNIQUE. PRIMARY KEY таблицы burr_state =
#    (partition_key, app_id, sequence_id, position). Мутация берёт
#    sequence_id = last_seq + 1. Конфликт возможен только если Burr
#    запишет шаг С ТЕМ ЖЕ sequence_id И ТОЙ ЖЕ позиции. В
#    групповом режиме Burr-шаги пишут позиции read_prompt /
#    stream_group — "stream_llm" там не встречается (это действие
#    классического режима). А две быстрые мутации подряд не
#    конфликтуют: вторая прочитает last_seq уже увеличенным и
#    запишет (N+2, "stream_llm") — другой sequence_id.
MANUAL_POSITION = "stream_llm"


def _extract_state(persisted: Any) -> dict[str, Any]:
    """Достаёт состояние из результата persister.load().

    Почему не ``persisted.state.get_all()`` как в доках?
    Проверено на 0.43.0: SQLitePersister.load() возвращает ОБЫЧНЫЙ dict
    (аннотация говорит PersistedStateData, но фактически это dict с ключом
    "state", содержащим объект State). Обращение .state к dict —
    AttributeError. Хелпер инкапсулирует эту деталь, чтобы при обновлении
    Burr поправить нужно было одно место.

    Почему возвращаем dict[str, Any], а не dict[str, object]?
    State.get_all() отдаёт значения с богатыми типами (списки словарей и
    т.д.). Аннотация object заставляла бы type checker ругаться на каждую
    итерацию по history/personas. Any здесь честен: содержимое state
    приходит из JSON и его форма известна только на уровне доменных
    функций (stream_llm, build_group_messages), которые его читают.
    """
    # Вдруг в будущей версии Burr вернётся объект PersistedStateData —
    # тогда пойдём по атрибуту .state вместо ключа словаря.
    state = persisted["state"] if isinstance(persisted, dict) else persisted.state
    # State — Mapping со служебными ключами; get_all() отдаёт plain dict.
    return state.get_all() if hasattr(state, "get_all") else dict(state)


@dataclass(slots=True)
class SessionInfo:
    """Краткая информация о сессии для сайдбара."""

    session_id: str
    title: str
    turns: int
    updated_at: str
    # "classic" | "group" — тип чата (бейдж «групповой» в сайдбаре).
    mode: str = "classic"


@dataclass(slots=True)
class SessionHistory:
    """Полная история сессии для чата."""

    session_id: str
    messages: list[dict[str, object]] = field(default_factory=list)
    # Групповой режим: карточки собеседников и режим выбора говорящего.
    mode: str = "classic"
    personas: list[dict[str, object]] = field(default_factory=list)
    speaker_mode: str = "dispatcher"
    # Пауза между репликами собеседников (мс, 0 = без паузы).
    group_pause_ms: int = 0


class SessionService:
    """Управляет сессиями поверх SQLitePersister."""

    def __init__(self, settings: Settings, persister: SQLitePersister) -> None:
        self._settings = settings
        self._persister = persister
        # Лок сериализует ручные мутации state (add_persona/add_counter/
        # set_speaker_mode) между потоками: HTTP-роутеры стартуют в
        # threadpool starlette и могут выполнить две мутации одной
        # сессии параллельно. Без лока — гонка load→save (оба читают
        # один sequence_id, второй save падает на UNIQUE). Лок НЕ
        # покрывает Burr-ход (он идёт своим персистором в worker-потоке
        # и защищён sequencing'ом Burr'а), только наши быстрые мутации.
        self._mutation_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Создание
    # ------------------------------------------------------------------
    def create_session(self, mode: str = "classic") -> str:
        """Создаёт новую сессию и возвращает её идентификатор.

        Почему uuid4, а не автоинкремент?
        - Не раскрывает количество сессий и порядок создания.
        - Не требует координации между процессами.
        Это стандартный подход для публичных идентификаторов.

        Почему для mode="group" сразу пишем запись в БД?
        Сессия «заготовлена» (id выдан, ходов нет) — Burr материализует
        её только после ПЕРВОГО хода. Но пользователь может добавить
        собеседника ДО первого сообщения: тогда add_persona должен
        найти state с mode="group". Поэтому групповые сессии
        материализуем сразу: запись с sequence_id=0 и
        position="stream_llm" (resume попадёт в read_prompt — см.
        докстринг add_persona про выбор position).
        """
        session_id = uuid.uuid4().hex
        if mode == "group":
            new_state = State(
                {
                    "history": [],
                    "attachments": [],
                    "mode": "group",
                    "personas": [],
                    "speaker_mode": "dispatcher",
                    # Пауза между репликами (мс) — из настроек по
                    # умолчанию; пользователь меняет в модалке группы.
                    "group_pause_ms": self._settings.group_pause_ms,
                }
            )
            self._persister.save(
                self._settings.tracker_project,
                session_id,
                0,
                "stream_llm",
                new_state,
                "completed",
            )
            logger.info("Created GROUP session %s", session_id)
        else:
            logger.info("Created session %s", session_id)
        return session_id

    # ------------------------------------------------------------------
    # Список
    # ------------------------------------------------------------------
    def list_sessions(self) -> list[SessionInfo]:
        """Возвращает все сессии, отсортированные по свежести updates.

        Сортировка по created_at из данных персистора: у нас одна
        partition_key (имя проекта), поэтому list_app_ids отдаёт все
        app_id этого проекта.
        """
        sessions: list[SessionInfo] = []
        for app_id in self._persister.list_app_ids(self._settings.tracker_project):
            try:
                persisted = self._persister.load(self._settings.tracker_project, app_id)
            except Exception:  # noqa: BLE001 - битая запись не должна ронять список
                logger.warning("Skipping unreadable session %s", app_id, exc_info=True)
                continue
            if persisted is None:
                continue
            state = _extract_state(persisted)
            history: list[dict[str, object]] = list(state.get("history", []) or [])
            title = self._make_title(history)
            sessions.append(
                SessionInfo(
                    session_id=app_id,
                    title=title,
                    turns=len(history),
                    updated_at=persisted["created_at"] or "",
                    mode=str(state.get("mode", "classic")),
                )
            )
        # Свежие сверху. created_at — ISO-строка, лексикографическая
        # сортировка ISO-дат == хронологическая (это свойство формата).
        sessions.sort(key=lambda s: s.updated_at, reverse=True)
        return sessions

    # ------------------------------------------------------------------
    # История
    # ------------------------------------------------------------------
    def has_db_record(self, session_id: str) -> bool:
        """Есть ли у сессии запись в БД (т.е. сделан ли хотя бы один ход).

        Нужно endpoint'у добавления собеседника: «заготовленная» сессия
        (id выдан, ходов нет) может стать групповой без проверки режима,
        а сессия с записью и mode="classic" — нет.
        """
        try:
            persisted = self._persister.load(self._settings.tracker_project, session_id)
        except Exception:
            return False
        return persisted is not None

    def load_history(self, session_id: str) -> SessionHistory | None:
        """Загружает историю сессии; None, если сессии нет.

        Что считается «сессией есть»?
        1. Есть запись в БД (персистор) — обычный случай.
        2. Сессия «заготовлена» без записи в БД: POST /api/sessions
           вернул id, но первый ход ещё не сделан (БД материализуется
           только после первого шага Burr). Для такого id мы НЕ знаем
           режим (classic/group) — он живёт в state и появится после
           первого хода. Возвращаем пустую историю с mode="classic":
           frontend по presence personas/кнопок определит режим после
           первого хода; add_persona для такого id создаст запись с
           mode="group" (см. его докстринг).
        """
        try:
            persisted = self._persister.load(self._settings.tracker_project, session_id)
        except Exception:
            logger.warning("Failed to load session %s", session_id, exc_info=True)
            return None
        if persisted is None:
            # Сессия без записи в БД: id валиден (выдан create_session),
            # но история пуста. Это НЕ ошибка — так выглядят «новые» чаты.
            return SessionHistory(session_id=session_id, messages=[])

        state = _extract_state(persisted)
        mode = str(state.get("mode", "classic"))
        history: list[dict[str, object]] = list(state.get("history", []) or [])
        messages: list[dict[str, object]] = []
        if mode == "group":
            # Групповая история: каждый элемент — сообщение с автором.
            for entry in history:
                messages.append(
                    {
                        "role": "user" if entry.get("author") != "persona" else "persona",
                        "name": str(entry.get("name", "?")),
                        "persona_id": entry.get("persona_id"),
                        "content": str(entry.get("content", "")),
                        "ts": entry.get("ts"),
                        "attachments": entry.get("attachments", []),
                    }
                )
        else:
            for turn in history:
                messages.append(
                    {
                        "role": "user",
                        "content": str(turn.get("prompt", "")),
                        # Вложения сохраняются в истории хода (см. stream_llm),
                        # поэтому после перезагрузки страницы фото/видео
                        # снова показываются в чате.
                        "attachments": turn.get("attachments", []),
                    }
                )
                messages.append({"role": "assistant", "content": str(turn.get("response", ""))})
        personas = [dict(p) for p in state.get("personas", []) if isinstance(p, dict)]
        return SessionHistory(
            session_id=session_id,
            messages=messages,
            mode=mode,
            personas=personas,
            speaker_mode=str(state.get("speaker_mode", "dispatcher")),
            group_pause_ms=int(state.get("group_pause_ms", 0)),
        )

    # ------------------------------------------------------------------
    # Удаление
    # ------------------------------------------------------------------
    def delete_session(self, session_id: str) -> bool:
        """Удаляет сессию (все её шаги) из БД и связанные загруженные файлы.

        Почему прямой SQL, а не метод персистора?
        У SQLitePersister (0.43.0) нет delete-метода — только save/load/
        list_app_ids/cleanup. cleanup() удаляет ВСЁ, что нам не подходит.
        Поэтому единственная возможность — параметризованный DELETE.
        Параметр ``?`` (а не f-строка) защищает от SQL-инъекций: имя
        таблицы берётся из доверенного конфига, а session_id — из
        пользовательского URL.

        Почему файлы удаляются вместе с сессией?
        Вложения (фото/видео/файлы) хранятся в uploads/ и привязаны к
        сессии только через пути в её истории. Если удалить сессию, но
        оставить файлы — они останутся «сиротами» и будут засорять диск.
        Поэтому сначала собираем ВСЕ пути вложений из истории сессии,
        потом удаляем запись из БД, потом файлы с диска.

        Почему порядок именно такой (сначала БД, потом файлы)?
        Если удалить файлы раньше и упасть на DELETE — история уже
        ссылается на несуществующие файлы (битые превью). Если удалить
        БД раньше и упасть на удалении файла — останется сирота на диске,
        который можно вычистить позже. Второй случай предпочтительнее:
        данные не потеряны, а мусорный файл виден и удаляется вручную.

        Почему удаление без проверки существования?
        DELETE ... WHERE app_id = ? просто не удалит ничего, если сессии
        нет; rowcount покажет, было ли что удалять. Отдельный SELECT
        перед удалением — лишнее обращение к БД (и гонка между ними).
        """
        # 1. Собираем пути вложений из истории сессии (до удаления из БД).
        file_paths = self._collect_attachment_paths(session_id)

        # 2. Удаляем запись из БД.
        cursor = self._persister.connection.cursor()
        try:
            cursor.execute(
                f"DELETE FROM {self._persister.table_name} WHERE app_id = ? AND partition_key = ?",
                (session_id, self._settings.tracker_project),
            )
            self._persister.connection.commit()
        finally:
            cursor.close()
        deleted = cursor.rowcount > 0

        # 3. Удаляем файлы с диска (после БД — см. докстринг про порядок).
        if deleted:
            self._delete_files(file_paths)
            logger.info("Deleted session %s (+%d files)", session_id, len(file_paths))

        # 4. Чистим каталог трекера (~/.burr/<project>/<session_id>).
        # Трекер "local" создаёт директорию на ПЕРВОМ ходе сессии
        # (graph.json, steps/...). DELETE из БД её не трогает — без
        # этого шага от удалённой сессии оставались бы «сироты» на
        # диске, которые накапливаются с каждым удалением.
        self._delete_tracker_dir(session_id)
        return deleted

    def _delete_tracker_dir(self, session_id: str) -> None:
        """Удаляет каталог трекера сессии (~/.burr/<project>/<session_id>).

        Почему shutil.rmtree, а не os.remove?
        Трекер хранит директорию с graph.json и подпапкой steps/ —
        это дерево, удаляется рекурсивно. Отсутствующий каталог
        (сессия без единого хода) — не ошибка: ignore_errors=True.
        """
        import shutil

        tracker_root = Path.home() / ".burr" / self._settings.tracker_project / session_id
        if tracker_root.is_dir():
            shutil.rmtree(tracker_root, ignore_errors=True)
            logger.info("Deleted tracker dir %s", tracker_root)

    def _collect_attachment_paths(self, session_id: str) -> list[Path]:
        """Собирает абсолютные пути всех вложений сессии из её истории.

        Вложения лежат в history[].attachments[] как {"path": ..., "kind": ...}.
        Путь может быть относительным ("uploads/xxx.png") — нормализуем
        относительно корня проекта (uploads_dir.parent), потому что
        сервер запускается из корня проекта.
        """
        try:
            persisted = self._persister.load(self._settings.tracker_project, session_id)
        except Exception:
            logger.warning("Cannot read session %s for file cleanup", session_id, exc_info=True)
            return []
        if persisted is None:
            return []

        state = _extract_state(persisted)
        history: list[Any] = list(state.get("history", []) or [])
        root = self._settings.uploads_dir.parent  # корень проекта
        paths: list[Path] = []
        for turn in history:
            if not isinstance(turn, dict):
                continue
            for attachment in turn.get("attachments", []) or []:
                if not isinstance(attachment, dict):
                    continue
                raw_path = attachment.get("path")
                if not raw_path:
                    continue
                path = Path(raw_path)
                if not path.is_absolute():
                    path = root / path
                paths.append(path)
        return paths

    @staticmethod
    def _delete_files(paths: list[Path]) -> None:
        """Удаляет файлы с диска; отсутствующие/недоступные пропускает."""
        for path in paths:
            try:
                path.unlink(missing_ok=True)  # missing_ok: файла уже нет — ок
            except OSError:
                # Файл занят другим процессом или нет прав — не роняем
                # удаление сессии из-за этого; логируем и идём дальше.
                logger.warning("Could not delete attached file %s", path, exc_info=True)

    # ------------------------------------------------------------------
    # Вспомогательное
    # ------------------------------------------------------------------
    @staticmethod
    def _make_title(history: list[dict[str, object]]) -> str:
        """Название сессии = первое сообщение, обрезанное до 40 символов.

        Поддерживает оба формата истории: classic (ключ ``prompt``) и
        group (ключ ``content`` — сообщение с автором).
        """
        if not history:
            return "Пустая сессия"
        first_entry = history[0]
        first = str(first_entry.get("prompt") or first_entry.get("content") or "").strip()
        return (first[:37] + "...") if len(first) > 40 else (first or "Без названия")

    # ------------------------------------------------------------------
    # Групповой чат: карточки собеседников и настройки
    # ------------------------------------------------------------------
    def add_persona(self, session_id: str, persona: Persona, starter_text: str = "") -> dict:
        """Добавляет карточку собеседника в сессию (групповой режим).

        Возвращает dict ``{"persona": {...}, "message": {...}}``: карточка
        для UI и стартовое сообщение (если задан стартовый текст) — оно
        сразу появляется в чате как реплика собеседника.

        Как это записывается в БД?
        Burr-прогон хранит историю шагов (sequence_id × position). Мы не
        можем «проиграть» полный ход ради одной карточки, поэтому пишем
        запись с обновлённым состоянием: load() берёт строку с
        максимальным sequence_id, так что новое состояние станет
        актуальным. sequence_id увеличиваем на 1, position —
        MANUAL_POSITION ("stream_llm"; см. докстринг константы:
        resume должен попасть в read_prompt через переход
        stream_llm→read_prompt, а UNIQUE не конфликтует с Burr-шагами
        группового режима).
        Это осознанный компромисс: state-мутации вне Burr-хода
        (добавление карточки, счётчик) пишутся тем же персистором, но без
        генерации нового шага диалога.
        """
        persisted = self._persister.load(self._settings.tracker_project, session_id)
        if persisted is None:
            # Сессия ещё не материализована в БД (первый ход не сделан).
            # Карточку сохраняем как «стартовое состояние» с нулевым
            # sequence_id: при первом ходе Burr загрузит его и продолжит.
            #
            # ВАЖНО: position="stream_llm", а НЕ "read_prompt"!
            # Burr resume по position: PRIOR_STEP=position →
            # get_next_node(prior_step) ищет СЛЕДУЮЩЕЕ действие. С
            # position="read_prompt" следующим стало бы stream_group, и
            # inputs (prompt!) ушли бы не туда + условие expr("exit")
            # упало бы на встроенную функцию exit (ключа нет в state) →
            # переход в finish. С position="stream_llm" resume попадает
            # в read_prompt (существующий переход stream_llm→read_prompt),
            # который корректно принимает inputs первого хода.
            state_dict: dict[str, object] = {
                "history": [],
                "attachments": [],
                "mode": "group",
                "personas": [persona.to_dict()],
                "speaker_mode": "dispatcher",
            }
            if starter_text.strip():
                state_dict["history"] = [
                    {
                        "author": "persona",
                        "persona_id": persona.id,
                        "name": persona.name,
                        "content": starter_text.strip(),
                        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    }
                ]
            new_state = State(
                {
                    "history": [],
                    "attachments": [],
                    "mode": "classic",
                    "personas": [],
                    "speaker_mode": "dispatcher",
                }
            ).update(**state_dict)
            self._persister.save(
                self._settings.tracker_project,
                session_id,
                0,
                "stream_llm",  # см. докстринг: resume должен попасть в read_prompt
                new_state,
                "completed",
            )
            starter_history: list[Any] = state_dict["history"]  # type: ignore[assignment]
            message = (
                {
                    "role": "persona",
                    "name": persona.name,
                    "persona_id": persona.id,
                    "content": starter_text.strip(),
                    "ts": starter_history[0]["ts"] if starter_history else None,
                    "attachments": [],
                }
                if starter_text.strip()
                else None
            )
            return {"persona": persona.to_dict(), "message": message}

        # Сессия уже существует: мутация последнего состояния.
        state = _extract_state(persisted)
        sequence_id = int(persisted.get("sequence_id", 0))
        raw_personas = state.get("personas", []) or []
        personas = [Persona.from_dict(p) for p in raw_personas if isinstance(p, dict)]
        personas.append(persona)
        updates: dict[str, object] = {
            "mode": "group",
            "personas": [p.to_dict() for p in personas],
        }
        if starter_text.strip():
            history = list(state.get("history", []) or [])
            starter_entry = {
                "author": "persona",
                "persona_id": persona.id,
                "name": persona.name,
                "content": starter_text.strip(),
                "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
            history.append(starter_entry)
            updates["history"] = history
            message: dict[str, object] | None = {
                "role": "persona",
                "name": persona.name,
                "persona_id": persona.id,
                "content": starter_entry["content"],
                "ts": starter_entry["ts"],
                "attachments": [],
            }
        else:
            message = None

        old_state = State(
            {
                "history": [],
                "attachments": [],
                "mode": "classic",
                "personas": [],
                "speaker_mode": "dispatcher",
            }
        ).update(**{k: v for k, v in state.items() if not k.startswith("__")})
        new_state = old_state.update(**updates)
        # Мутация вне Burr-хода: position="manual" (см. константу),
        # под локацией — две параллельные мутации не схлопнутся в один PK.
        with self._mutation_lock:
            self._persister.save(
                self._settings.tracker_project,
                session_id,
                sequence_id + 1,
                MANUAL_POSITION,
                new_state,
                "completed",
            )
        logger.info("Added persona %s to session %s", persona.name, session_id)
        return {"persona": persona.to_dict(), "message": message}

    def add_counter(self, session_id: str, amount: int) -> int:
        """Прибавляет ``amount`` к счётчику реплик КАЖДОГО собеседника.

        Возвращает число затронутых персон (0, если сессии нет или в ней
        нет собеседников). Кнопка «Добавить» в настройках группового чата.
        """
        with self._mutation_lock:
            persisted = self._persister.load(self._settings.tracker_project, session_id)
            if persisted is None:
                return 0
            state = _extract_state(persisted)
            sequence_id = int(persisted.get("sequence_id", 0))
            raw_personas = state.get("personas", []) or []
            personas = [Persona.from_dict(p) for p in raw_personas if isinstance(p, dict)]
            if not personas:
                return 0
            from dataclasses import replace

            updated = [replace(p, counter=p.counter + amount) for p in personas]
            old_state = State(
                {
                    "history": [],
                    "attachments": [],
                    "mode": "classic",
                    "personas": [],
                    "speaker_mode": "dispatcher",
                }
            ).update(**{k: v for k, v in state.items() if not k.startswith("__")})
            new_state = old_state.update(personas=[p.to_dict() for p in updated])
            self._persister.save(
                self._settings.tracker_project,
                session_id,
                sequence_id + 1,
                MANUAL_POSITION,
                new_state,
                "completed",
            )
        logger.info("Added %d to counters of %d personas in %s", amount, len(updated), session_id)
        return len(updated)

    def update_persona(
        self, session_id: str, persona_id: str, name: str, system_prompt: str
    ) -> bool:
        """Обновляет имя и/или характер собеседника в сессии.

        Возвращает True при успехе, False если сессия или персона не найдены.
        Мутация вне Burr-хода: position=MANUAL_POSITION (как у add_counter).
        """
        with self._mutation_lock:
            persisted = self._persister.load(self._settings.tracker_project, session_id)
            if persisted is None:
                return False
            state = _extract_state(persisted)
            sequence_id = int(persisted.get("sequence_id", 0))
            raw_personas = state.get("personas", []) or []
            personas = [Persona.from_dict(p) for p in raw_personas if isinstance(p, dict)]
            # Ищем персону по id.
            target = next((p for p in personas if p.id == persona_id), None)
            if target is None:
                return False
            from dataclasses import replace

            updated = [
                replace(p, name=name.strip(), system_prompt=system_prompt.strip())
                if p.id == persona_id
                else p
                for p in personas
            ]
            old_state = State(
                {
                    "history": [],
                    "attachments": [],
                    "mode": "classic",
                    "personas": [],
                    "speaker_mode": "dispatcher",
                }
            ).update(**{k: v for k, v in state.items() if not k.startswith("__")})
            new_state = old_state.update(personas=[p.to_dict() for p in updated])
            self._persister.save(
                self._settings.tracker_project,
                session_id,
                sequence_id + 1,
                MANUAL_POSITION,
                new_state,
                "completed",
            )
        logger.info("Updated persona %s in session %s", name, session_id)
        return True

    def set_speaker_mode(self, session_id: str, speaker_mode: str) -> bool:
        """Сохраняет режим выбора говорящего (dispatcher/round_robin/random)."""
        with self._mutation_lock:
            persisted = self._persister.load(self._settings.tracker_project, session_id)
            if persisted is None:
                return False
            state = _extract_state(persisted)
            sequence_id = int(persisted.get("sequence_id", 0))
            old_state = State(
                {
                    "history": [],
                    "attachments": [],
                    "mode": "classic",
                    "personas": [],
                    "speaker_mode": "dispatcher",
                }
            ).update(**{k: v for k, v in state.items() if not k.startswith("__")})
            new_state = old_state.update(speaker_mode=speaker_mode)
            self._persister.save(
                self._settings.tracker_project,
                session_id,
                sequence_id + 1,
                MANUAL_POSITION,
                new_state,
                "completed",
            )
        return True

    def set_group_pause_ms(self, session_id: str, pause_ms: int) -> bool:
        """Сохраняет паузу между репликами собеседников (мс, 0 = без паузы).

        Пауза — «окно» для вмешательства пользователя в дискуссию:
        пока собеседники «обдумывают» следующую реплику, пользователь
        может нажать «Вмешаться» и вставить своё сообщение.
        """
        with self._mutation_lock:
            persisted = self._persister.load(self._settings.tracker_project, session_id)
            if persisted is None:
                return False
            state = _extract_state(persisted)
            sequence_id = int(persisted.get("sequence_id", 0))
            old_state = State(
                {
                    "history": [],
                    "attachments": [],
                    "mode": "classic",
                    "personas": [],
                    "speaker_mode": "dispatcher",
                }
            ).update(**{k: v for k, v in state.items() if not k.startswith("__")})
            new_state = old_state.update(group_pause_ms=pause_ms)
            self._persister.save(
                self._settings.tracker_project,
                session_id,
                sequence_id + 1,
                MANUAL_POSITION,
                new_state,
                "completed",
            )
        return True
