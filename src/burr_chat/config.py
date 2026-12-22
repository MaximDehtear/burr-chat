"""Конфигурация приложения, загружаемая из переменных окружения.

Зачем нужен этот модуль
-----------------------
Раскидывать ``os.getenv(...)`` по всему коду — распространённый
антипаттерн. Тогда невозможно ответить на вопрос «какая конфигурация
нужна этому приложению?» в одном месте, а тестирование усложняется:
каждый модуль читает глобальное состояние процесса.

Здесь ВЕСЬ доступ к окружению собран в один валидированный,
неизменяемый объект ``Settings``. Остальной код получает экземпляр
``Settings`` через параметр (инъекция зависимостей) и никогда не трогает
``os.environ`` напрямую.

Концепции Python, которые здесь демонстрируются
-----------------------------------------------
- ``from __future__ import annotations``: все аннотации типов в модуле
  становятся «ленивыми» строками, поэтому можно ссылаться на сам класс в
  аннотациях (``-> "Settings"``) без проблем с порядком объявления.
  Стандартная практика современного Python (3.7+).
- ``dataclass(frozen=True, slots=True)``: ``frozen=True`` делает
  экземпляры неизменяемыми (присваивание бросает ``FrozenInstanceError``) —
  конфигурация не должна меняться во время работы программы.
  ``slots=True`` (3.10+) убирает ``__dict__`` у каждого экземпляра: экономит
  память и ловит опечатки в именах атрибутов при присваивании.
- ``raise ... from exc``: цепочка исключений. Исходный ``ValueError``
  сохраняется как ``__cause__``, и трейсбек показывает ОБЕ ошибки — это
  критически важно для отладки.
- Keyword-only параметр (``*, minimum: int = 1``): заставляет вызывающий код
  писать ``_get_int(name, 20, minimum=5)``, делая места вызова
  самодокументируемыми.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


class ConfigError(RuntimeError):
    """Бросается, когда окружение даёт некорректную конфигурацию.

    Почему свой класс исключения вместо ValueError?
    Отдельный тип позволяет ловить именно проблемы *конфигурации*
    (``except ConfigError``), не захватывая случайно посторонние ValueError,
    поднятые глубже в стеке вызовов.
    """


def _get_int(name: str, default: int, *, minimum: int = 1) -> int:
    """Читает целое число из окружения с валидацией.

    Почему нельзя просто ``int(os.getenv(name, default))``?
    Потому что переменные окружения — это *строки*. При
    ``LLM_MAX_CONTEXT_TURNS=abc`` приложение упало бы с голым ValueError
    где-то в глубине кода. Здесь же мы превращаем это в понятное сообщение
    об ошибке, которое называет проблемную переменную и показывает плохое
    значение (``!r`` добавляет кавычки, поэтому пустая строка тоже видна).

    Пример:
        >>> _get_int("LLM_MAX_CONTEXT_TURNS", 20)  # переменная не задана -> 20
        20
    """
    raw = os.getenv(name)
    if raw is None:
        # Переменная вообще не задана: используем задокументированное
        # значение по умолчанию.
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        # `from exc` связывает исключения: трейсбек покажет, что ConfigError
        # возникла *именно из-за* исходного ValueError.
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc
    if value < minimum:
        # Падаем сразу при старте, а не ведём себя неправильно позже
        # (отрицательный max_tokens сервер LLM всё равно бы отверг).
        raise ConfigError(f"{name} must be >= {minimum}, got {value}")
    return value


@dataclass(frozen=True, slots=True)
class Settings:
    """Неизменяемые настройки времени выполнения.

    Почему dataclass, а не обычный dict?
    - Доступ через атрибут (``settings.model``) проверяется линтерами и
      IDE на опечатки; доступ через dict (``settings["model"]``) падает
      только во время выполнения.
    - Аннотации типов полей документируют ожидаемые типы.
    - ``frozen=True`` гарантирует, что никто не изменит конфиг на ходу.

    Почему не pydantic?
    Pydantic хорош для валидации *недоверенного* ввода (API, файлы
    пользователей). Здесь вход — наше собственное окружение; stdlib
    dataclass не добавляет зависимостей. Если понадобится — pydantic легко
    подменить позже, фабрика ``from_env`` изолирует это решение.
    """

    base_url: str
    model: str
    api_key: str
    system_prompt: str
    max_context_turns: int
    max_output_tokens: int
    tracker_project: str
    # --- Reasoning (глубина «размышлений» модели) ---
    # none | low | medium | high — проверено на сервере basalt:
    # higher effort = модель «думает» дольше (reasoning_content) перед ответом.
    reasoning_effort: str
    # --- Ограничение размера промпта (защита от «контекст переполнен») ---
    # Лимит на ВСЕ attachments одного хода, суммарно (байты до кодирования).
    # Иначе фото/видео/PDF раздувают промпт до миллионов токенов и сервер
    # отвечает 400 "request exceeds the context window".
    max_attachment_bytes: int
    # --- Веб-поиск (SearXNG) ---
    # URL инстанса SearXNG (self-hosted мета-поиск). Пустая строка = поиск
    # выключен. Проверено: http://192.168.0.155:8081, format=json включён.
    searxng_url: str
    # Сколько результатов отдавать модели на запрос (сниппеты режутся до
    # SEARCH_SNIPPET_CHARS символов — защита контекста, урок CSV 3.5 МБ).
    search_max_results: int
    search_snippet_chars: int
    # --- Веб-режим ---
    web_host: str
    web_port: int
    uploads_dir: Path
    db_path: Path
    max_upload_bytes: int
    # --- Групповой чат ---
    # Счётчик реплик каждого собеседника по умолчанию (editbox в настройках
    # группового чата; кнопка «Добавить» прибавляет это значение каждому).
    group_default_counter: int
    # Safety-кап: максимум реплик собеседников за ОДИН ход пользователя.
    # Без него диспетчер/round-robin могли бы зациклиться на «живых»
    # участниках с большим счётчиком и сжечь весь бюджет ответа.
    group_max_messages_per_turn: int
    # Пауза между репликами собеседников в групповом чате (мс).
    # Даёт пользователю «окно» между репликами: можно вставить своё
    # сообщение (кнопка «Вмешаться» прерывает дискуссию) или просто
    # следить за разговором в комфортном темпе. 0 = без паузы.
    group_pause_ms: int

    # Допустимые значения reasoning_effort (проверено на сервере).
    REASONING_EFFORTS = ("none", "low", "medium", "high")
    # Допустимые режимы выбора следующего говорящего в групповом чате.
    SPEAKER_MODES = ("dispatcher", "round_robin", "random")

    def validate_runtime(self) -> None:
        """Проверяет поля, которые могут меняться в рантайме (настройки UI).

        Why отдельный метод, а не __post_init__?
        Конфиг из env валидируется при создании; а PUT /api/settings
        создаёт НОВЫЙ Settings из пользовательского ввода — его нужно
        валидировать заново, не трогая путь «из окружения».
        """
        if self.reasoning_effort not in self.REASONING_EFFORTS:
            raise ConfigError(
                f"reasoning_effort должен быть одним из "
                f"{', '.join(self.REASONING_EFFORTS)}, got {self.reasoning_effort!r}"
            )
        if self.max_output_tokens < 1:
            raise ConfigError("max_output_tokens должен быть >= 1")
        if self.max_context_turns < 1:
            raise ConfigError("max_context_turns должен быть >= 1")
        if self.search_max_results < 1 or self.search_max_results > 20:
            raise ConfigError("search_max_results должен быть 1..20")
        if self.search_snippet_chars < 100:
            raise ConfigError("search_snippet_chars должен быть >= 100")
        if self.group_default_counter < 1:
            raise ConfigError("group_default_counter должен быть >= 1")
        if self.group_max_messages_per_turn < 1:
            raise ConfigError("group_max_messages_per_turn должен быть >= 1")
        if self.group_pause_ms < 0 or self.group_pause_ms > 60_000:
            raise ConfigError("group_pause_ms должен быть 0..60000")

    @classmethod
    def from_env(cls) -> Settings:
        """Создаёт настройки из окружения процесса.

        Почему фабрика-classmethod, а не чтение env в ``__init__``?
        Чистый ``__init__`` (только сохраняет поля) позволяет в тестах
        собрать Settings с фиктивными значениями, не трогая os.environ.

        Аннотация возврата в кавычках ``"Settings"`` работала бы и без
        ``from __future__ import annotations``, потому что имя класса ещё
        не существует, пока тело класса выполняется.
        """
        return cls(
            # os.getenv(name, default): возвращает default только когда
            # переменная ВООБЩЕ не задана. Пустая строка ("") возвращается
            # как есть — это намеренно: иногда "" осмысленное значение.
            base_url=os.getenv("LLM_BASE_URL", "http://192.168.0.155:9000/v1"),
            model=os.getenv("LLM_MODEL", "qwen3.8-flash-next-iq2_xs-vision-512k"),
            api_key=os.getenv("LLM_API_KEY", "none"),
            system_prompt=os.getenv(
                "LLM_SYSTEM_PROMPT",
                "You are a helpful assistant. Reply in the language of the user's prompt.",
            ),
            # Веб-сервер слушает на localhost (только этот компьютер).
            # Порт 9988 выбран пользователем. Для доступа из локальной
            # сети задайте WEB_HOST=0.0.0.0 или конкретный IP.
            web_host=os.getenv("WEB_HOST", "127.0.0.1"),
            web_port=_get_int("WEB_PORT", 9988, minimum=1),
            # Загрузки и база сессий лежат рядом с проектом; Path, а не str,
            # чтобы не склеивать пути вручную в бизнес-коде.
            uploads_dir=Path(os.getenv("UPLOADS_DIR", "uploads")),
            db_path=Path(os.getenv("SESSIONS_DB", "burr_sessions.sqlite")),
            max_upload_bytes=_get_int("MAX_UPLOAD_MB", 100, minimum=1) * 1024 * 1024,
            # Числовые настройки проходят через _get_int с валидацией.
            # 25_000 — подчёркивания как разделители разрядов (PEP 515):
            # чисто косметика, то же самое, что 25000.
            max_context_turns=_get_int("LLM_MAX_CONTEXT_TURNS", 20),
            max_output_tokens=_get_int("LLM_MAX_OUTPUT_TOKENS", 25_000),
            tracker_project=os.getenv("BURR_TRACKER_PROJECT", "burr-chat"),
            # Reasoning effort по умолчанию medium: баланс между качеством
            # и скоростью. none = модель отвечает сразу без «размышлений».
            reasoning_effort=os.getenv("LLM_REASONING_EFFORT", "medium").lower(),
            # Лимит на вложения одного хода: 25 МБ суммарно. Видеозаписи
            # легко весят 10-50 МБ, а base64 добавляет ~33% сверху — без
            # лимита промпт разрастался бы до миллионов токенов и сервер
            # отвечал 400 "request exceeds the context window".
            # Для видео/картинок 25 МБ достаточно (vision-энкодер не
            # раздувает контекст линейно); для ТЕКСТА действует отдельный
            # более строгий порог в llm.py (_MAX_TEXT_FILE_BYTES = 1 МБ),
            # потому что текст токенизируется линейно и один большой
            # CSV может превысить контекст модели сам по себе.
            max_attachment_bytes=_get_int("MAX_ATTACHMENT_MB", 25, minimum=1) * 1024 * 1024,
            # --- Веб-поиск (SearXNG) ---
            # Дефолтный URL инстанса проверен: http://192.168.0.155:8081,
            # format=json включён. Пустая строка выключает поиск.
            searxng_url=os.getenv("SEARXNG_URL", "http://192.168.0.155:8081"),
            # 10 результатов (было 5): в живом тесте «погода в бельцах»
            # реальные цифры (-2°C из rusmeteo, +1..-4°C из rp5) были на
            # позициях 8 и 10 — обрезка до 5 их скрывала от модели.
            # 10 × 500 симв = ~5K симв ≈ 1.5K токенов — приемлемо.
            search_max_results=_get_int("SEARCH_MAX_RESULTS", 10, minimum=1),
            search_snippet_chars=_get_int("SEARCH_SNIPPET_CHARS", 500, minimum=100),
            # --- Групповой чат ---
            # 10 реплик на собеседника по умолчанию (требование пользователя:
            # editbox со значением 10); кап 40 реплик на ход пользователя —
            # защита от бесконечной дискуссии при больших счётчиках.
            group_default_counter=_get_int("GROUP_DEFAULT_COUNTER", 10, minimum=1),
            group_max_messages_per_turn=_get_int("GROUP_MAX_MESSAGES_PER_TURN", 40, minimum=1),
            # Пауза 2 секунды между репликами (требование пользователя:
            # «окно», чтобы встрять в разговор). 0 = без паузы.
            group_pause_ms=_get_int("GROUP_PAUSE_MS", 2000, minimum=0),
        )
