"""Тонкая обёртка над OpenAI-совместимым API chat completions.

Зачем нужен этот модуль
-----------------------
Остальная часть приложения не должна знать, КАК вызывается LLM (какой SDK,
какой URL, какие типы ошибок). Этот модуль определяет:

1. ``ChatClient`` — структурный интерфейс (Protocol), от которого зависит
   приложение.
2. ``OpenAIChatClient`` — конкретная реализация.
3. ``build_messages`` — чистая функция, превращающая историю в payload API.

Концепции Python, которые здесь демонстрируются
-----------------------------------------------
- ``typing.Protocol``: *структурная* типизация («duck typing с типами»).
  Любой объект с подходящим методом ``complete`` удовлетворяет
  ``ChatClient`` — наследование не требуется. Это Python-версия принципа
  инверсии зависимостей: код верхнего уровня (action в Burr) зависит от
  абстракции, а не от SDK OpenAI.
- Алиас типа ``ChatMessage = dict[str, str]``: даёт осмысленное имя
  структуре. Заметьте: ОН НЕ проверяется во время выполнения (алиасы — это
  просто имена); для runtime-валидации нужен TypedDict или pydantic.
- ``logger = logging.getLogger(__name__)``: стандартная идиома
  по-модульного логгера. ``__name__`` равно, например, ``"burr_chat.llm"``,
  так что в выводе видно, какой модуль логировал, а уровни логирования
  можно настраивать по модулям.
- ``logger.exception(...)`` внутри блока ``except``: логирует сообщение *и*
  полный трейсбек. Предпочитайте его ``logger.error``, когда находитесь
  внутри обработчика исключения.
- ``raise ... from exc``: переводим стороннее исключение (OpenAIError) в
  собственное доменное (LLMError), сохраняя причину. Вызывающий код знает
  только про ``LLMError``; деталь SDK остаётся инкапсулированной.
"""

from __future__ import annotations

import base64
import io
import logging
from collections.abc import Generator
from pathlib import Path
from typing import Literal, Protocol, cast

from openai import OpenAI, OpenAIError
from openai.types.chat import ChatCompletionMessageParam

from burr_chat.config import Settings

logger = logging.getLogger(__name__)

# Сообщение чата в формате OpenAI: {"role": "user", "content": "..."}.
# Алиас типа документирует намерение; во время выполнения это всё ещё
# обычный dict.
ChatMessage = dict[str, str]

# Контент пользовательского сообщения может быть строкой ИЛИ списком
# parts (text + image_url) — это уже формат OpenAI multimodal API.
MessageContent = "str | list[dict]"

# Максимальная сторона изображения перед отправкой в модель. Vision-модели
# не выигрывают от огромных картинок, зато платят за каждый токен: сжатие
# до ~1568px (уровень, который используют современные vision-модели) сильно
# уменьшает base64 без потери качества распознавания.
IMAGE_MAX_SIDE = 1568


class LLMError(RuntimeError):
    """Бросается, когда LLM-бэкенд не смог дать ответ.

    Зачем переводить исключения SDK?
    Если бы приложение ловило ``OpenAIError`` напрямую, каждое место
    вызова должно было бы импортировать пакет openai только ради обработки
    ошибок. Домен-специфичная ошибка держит SDK деталью реализации.
    """


class ChatClient(Protocol):
    """Минимальный интерфейс, который приложению нужен от LLM-бэкенда.

    Protocol = структурный интерфейс. ``OpenAIChatClient`` НЕ наследуется
    от него, но type checker принимает его везде, где ожидается
    ``ChatClient``, потому что у него есть совместимый методы.

    Почему не ABC (abc.ABC + наследование)?
    ABC требуют явного наследования и номинальны («является ли»). Protocols
    структурны («ведёт себя как»). Для интерфейса, используемого только для
    инъекции и тестов, Protocol легче: тестовая «рыба» может быть обычным
    классом без единого импорта из этого модуля.

    Почему ``settings`` в протоколе?
    Действиям нужны system_prompt и max_context_turns для сборки
    сообщений. Объявив settings частью контракта, мы получаем проверку
    типов на месте использования вместо AttributeError в рантайме.
    """

    settings: Settings

    def complete(self, messages: list[ChatMessage]) -> str:
        """Вернуть ответ ассистента для данного диалога."""
        ...

    def stream_complete(
        self, messages: list[ChatMessage]
    ) -> Generator[tuple[str, str], None, None]:
        """Вернуть ответ ассистента по кускам (kind, text) для стриминга в UI."""
        ...


class OpenAIChatClient:
    """Чат-клиент на базе OpenAI-совместимого сервера."""

    def __init__(self, settings: Settings) -> None:
        # Публичный атрибут: action call_llm нужны settings.system_prompt
        # и max_context_turns для сборки списка сообщений. (В более строгом
        # дизайне их передавали бы в build_messages отдельно; сделать
        # публичным здесь — осознанный, задокументированный компромисс.)
        self.settings = settings
        # Подчёркивание в начале = «приватно по соглашению»: SDK-клиент —
        # деталь реализации; внешний код должен использовать complete().
        self._client = OpenAI(base_url=settings.base_url, api_key=settings.api_key)

    def complete(self, messages: list[ChatMessage]) -> str:
        """Отправляет сообщения в LLM и возвращает ответ ассистента.

        Reasoning-токены отбрасываются: для CLI/простых вызовов нужен
        только финальный ответ. Стриминг-версия отдаёт их отдельно.
        """
        return "".join(text for kind, text in self.stream_complete(messages) if kind == "answer")

    def stream_complete(
        self, messages: list[ChatMessage]
    ) -> Generator[tuple[str, str], None, None]:
        """Стримит ответ LLM по кускам: (kind, text), где kind = "reasoning" | "answer".

        Почему кортеж (kind, text), а не два отдельных генератора?
        Reasoning-токены и ответ идут ОДНИМ потоком chunks от сервера:
        сначала модель «думает» (delta.reasoning_content), потом отвечает
        (delta.content). Разделить их на два генератора нельзя — это один
        HTTP-поток. Кортеж (kind, text) — минимальная структура, которая
        сохраняет порядок и позволяет UI показывать «размышления» отдельно.

        Почему generator, а не callback?
        Generator — самый «питонячий» способ отдать поток: вызывающий код
        сам решает, когда читать следующий кусок (for ... in), а при
        прерывании цикла генератор корректно закрывается (GeneratorExit),
        что SDK OpenAI использует для обрыва HTTP-соединения.

        Почему здесь try/except, а не в complete()?
        complete() теперь просто склеивает стрим — обработка ошибок
        живёт в одном месте, stream_complete().
        """
        try:
            stream = self._client.chat.completions.create(
                model=self.settings.model,
                # cast() нужен только для type checker: SDK ожидает
                # ChatCompletionMessageParam (структурно совместимый тип),
                # а у нас обычный dict[str, str]. Во время выполнения cast
                # ничего не делает — это подсказка для статического анализа.
                messages=cast("list[ChatCompletionMessageParam]", messages),
                max_tokens=self.settings.max_output_tokens,
                # reasoning_effort: управляемая глубина «размышлений».
                # Проверено на сервере basalt: none/low/medium/high
                # принимаются; при high модель генерирует reasoning_content.
                # cast нужен, потому что SDK типизирует параметр как
                # Literal["none"|"low"|"medium"|"high"], а у нас строка
                # из настроек — валидацию делает Settings.validate_runtime.
                reasoning_effort=cast(
                    "Literal['none', 'low', 'medium', 'high']",
                    self.settings.reasoning_effort,
                ),
                stream=True,
            )
        except OpenAIError as exc:
            logger.exception("LLM request failed (base_url=%s)", self.settings.base_url)
            raise LLMError(f"LLM request failed: {exc}") from exc

        try:
            for chunk in stream:
                delta = chunk.choices[0].delta
                # Reasoning-токены: сервер (basalt/Qwen) кладёт их в
                # нестандартное поле delta.reasoning_content (в OpenAI SDK
                # его нет — accessed через model_extra / getattr).
                reasoning = getattr(delta, "reasoning_content", None)
                if reasoning:
                    yield "reasoning", reasoning
                # Обычные токены ответа.
                if delta.content:
                    yield "answer", delta.content
        except OpenAIError as exc:
            # Ошибка могла случиться уже ПОСЛЕ начала стрима: пользователь
            # получит частичный ответ. Всё равно переводим в доменный тип.
            logger.exception("LLM stream failed mid-response")
            raise LLMError(f"LLM stream failed: {exc}") from exc


def encode_image_as_data_url(path: Path) -> str:
    """Читает изображение, сжимает его и кодирует в data: URL для vision API.

    Почему data URL, а не путь к файлу?
    OpenAI-совместимый API принимает изображения только как base64 в
    ``image_url.url`` (или http-ссылку). Локальный путь сервер LLM не видит.

    Почему сжимаем через Pillow?
    Фото с телефона — это часто 4000x3000 px и 8 МБ → ~11 МБ base64 в каждом
    запросе. Ресайз до IMAGE_MAX_SIDE по большей стороне + JPEG-качество 85
    обычно уменьшает в 10-20 раз, а модель почти не теряет в качестве.
    """
    from PIL import Image  # локальный импорт: Pillow нужен только здесь

    with Image.open(path) as img:
        # convert("RGB") — потому что JPEG не поддерживает прозрачность
        # (PNG с alpha иначе упал бы при save).
        img = img.convert("RGB")
        img.thumbnail((IMAGE_MAX_SIDE, IMAGE_MAX_SIDE))  # сохраняет пропорции
        buffer = io.BytesIO()
        img.save(buffer, format="JPEG", quality=85)
        encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{encoded}"


def encode_video_as_data_url(path: Path) -> str:
    """Читает видео и кодирует в data: URL для мультимодального API.

    Проверено на нашем сервере (basalt-инференс): видео принимается
    частью ``{"type": "video_url", "video_url": {"url": ...}}``.
    Отправка видео как ``image_url`` падает с 400 ("not a format this
    server decodes") — сервер декодирует видео только в video_url.

    Видео НЕ сжимаем (в отличие от фото): у Pillow нет декодера видео,
    а сервер принимает mp4 как есть. Ограничение размера — на загрузке
    (UploadStore, 100 МБ).
    """
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:video/mp4;base64,{encoded}"


# MIME-типы для file parts: OpenAI-сервер читает документ по data URL.
# Проверено на basalt: text/plain и application/pdf принимаются как
# {"type": "file", "file": {"filename": ..., "file_data": "data:...;base64,..."}}.
_FILE_MIME_BY_SUFFIX: dict[str, str] = {
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".csv": "text/csv",
    ".json": "application/json",
    ".pdf": "application/pdf",
}


def encode_file_as_data_part(path: Path) -> dict[str, object] | None:
    """Кодирует произвольный файл в OpenAI file part.

    Возвращает None, если тип файла сервер не поддерживает (тогда файл
    просто не отправляется в LLM — он виден в чате как вложение).

    Почему data URL, а не путь?
    Тот же принцип, что у изображений: сервер инференса не видит нашу
    файловую систему, поэтому содержимое передаётся inline в base64.
    """
    mime = _FILE_MIME_BY_SUFFIX.get(path.suffix.lower())
    if mime is None:
        return None
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return {
        "type": "file",
        "file": {
            "filename": path.name,
            "file_data": f"data:{mime};base64,{encoded}",
        },
    }


def _text_part(text: str) -> dict[str, object]:
    """Текстовая часть сообщения (общая для всех веток сборки parts)."""
    return {"type": "text", "text": text}


class AttachmentTooLarge(LLMError):
    """Суммарный размер вложений превышает лимит контекста."""


# Максимальный размер ОДНОГО текстового файла, отправляемого в LLM как
# file part. Почему так мало, хотя лимит вложений 20 МБ?
# CSV 3.5 МБ = ~2.1 млн токенов при токенизации — сервер (basalt) не
# обрезает промпт и отвечает 400 "request exceeds the context window"
# (контекст модели 1 МБ токенов). Текст токенизируется примерно 1 токен
# на 3-4 байта, поэтому безопасный порог — ~1 МБ (≈300K токенов), что
# оставляет запас в контексте 1M вместе с системным промптом и историей.
# Изображения/видео кодируются vision-энкодером и в контекст не раздуваются
# линейно, поэтому для них действует общий лимит max_attachment_bytes.
_MAX_TEXT_FILE_BYTES = 1 * 1024 * 1024


def _attachment_parts(
    attachments: list[dict[str, str]],
    max_bytes: int,
) -> list[dict[str, object]]:
    """Превращает список вложений в OpenAI message parts.

    Вынесено в функцию, потому что один и тот же код нужен и для
    вложений ТЕКУЩЕГО промпта, и для вложений каждого хода ИСТОРИИ
    (иначе модель забывала бы файлы после первого хода).

    Неподдерживаемые типы молча пропускаются: файл виден в чате как
    вложение, но в LLM не уходит. Отсутствующий на диске файл (удалён
    вручную) тоже пропускается — запрос не должен падать из-за
    пропавшего вложения.

    Почему два лимита (общий + текстовый)?
    - Общий ``max_bytes`` защищает от «диск-бомбы» в промпте (много
      больших файлов суммарно).
    - Текстовый порог ``_MAX_TEXT_FILE_BYTES`` — отдельная защита: один
      большой CSV/TXT токсичен для контекста сам по себе (2 МБ текста ≈
      1.3M токенов > контекст модели). Такой файл пропускается с
      понятным сообщением, а не роняет запрос 400 от сервера.
    """
    parts: list[dict[str, object]] = []
    total_bytes = 0
    for attachment in attachments:
        kind = attachment.get("kind")
        path = Path(attachment["path"])
        if not path.exists():
            continue
        size = path.stat().st_size
        if total_bytes + size > max_bytes:
            raise AttachmentTooLarge(
                f"Суммарный размер вложений ({(total_bytes + size) // (1024 * 1024)} МБ) "
                f"превышает лимит ({max_bytes // (1024 * 1024)} МБ). "
                f"Уменьшите число/размер вложений или лимит MAX_ATTACHMENT_MB."
            )
        total_bytes += size
        if kind == "image":
            parts.append(
                {
                    "type": "image_url",
                    "image_url": {"url": encode_image_as_data_url(path)},
                }
            )
        elif kind == "video":
            parts.append(
                {
                    "type": "video_url",
                    "video_url": {"url": encode_video_as_data_url(path)},
                }
            )
        elif kind == "file":
            # Текстовые файлы (csv/txt/json/md) ограничиваем отдельно:
            # они токенизируются линейно и могут превысить контекст.
            if size > _MAX_TEXT_FILE_BYTES:
                logger.warning(
                    "Skipping large text file %s (%d bytes > %d limit)",
                    path.name,
                    size,
                    _MAX_TEXT_FILE_BYTES,
                )
                continue
            file_part = encode_file_as_data_part(path)
            if file_part is not None:
                parts.append(file_part)
    return parts


def build_messages(
    settings: Settings,
    history: list[dict[str, object]],
    prompt: str,
    attachments: list[dict[str, str]] | None = None,
    system_prompt: str | None = None,
) -> list[ChatMessage]:
    """Собирает список сообщений чата из системного промпта, истории и промпта.

    Почему свободная функция, а не метод клиента?
    Это *чистое* преобразование (одинаковый вход → одинаковый выход, без
    I/O), поэтому его легко покрыть юнит-тестами без сети и моков:

        msgs = build_messages(settings, [{"prompt": "hi", "response": "hello"}], "again")
        assert msgs[1] == {"role": "user", "content": "hi"}

    LLM не имеет состояния: каждый запрос должен нести всю историю целиком.
    ``history[-settings.max_context_turns :]`` оставляет только последние N
    ходов, чтобы ограничить размер промпта (и стоимость). Пробел перед
    ``:`` требуется форматтером при срезе со сложным выражением
    (стиль Black/ruff) — ``history[-n:]`` без пробелов тоже валидно.

    Attachments (мультимодальность):
    ``attachments`` — список {"path": ..., "kind": "image"|"video"|"file"}.
    - image → image_url part (модель vision видит изображение);
    - video → video_url part (проверено: сервер basalt читает видео);
    - file  → file part (OpenAI-формат: filename + data URL); сервер
      читает текст из .txt/.md/.csv/.json и структуру из .pdf.
      Неизвестные типы (kind="file" с неизвестным расширением) в LLM
      не отправляются — файл виден в чате как вложение, но модель его
      не получает.

    ВАЖНО: вложения каждого хода ИСТОРИИ тоже включаются в его
    пользовательское сообщение. Без этого модель «забывала» файл после
    первого хода: она видела только текст прошлых ходов, а сам файл
    приходил один раз в сообщении текущего хода. Теперь при повторном
    вопросе «а что там в файле?» модель снова получает сам файл.
    """
    messages: list[ChatMessage] = [
        {"role": "system", "content": system_prompt or settings.system_prompt}
    ]
    for turn in history[-settings.max_context_turns :]:
        # Вложения хода истории: те же правила, что и для текущего
        # промпта (image/video/file parts). Файл может быть уже удалён
        # с диска — тогда пропускаем (модель просто не получит его).
        raw_attachments = turn.get("attachments") or []
        turn_attachments: list[dict[str, str]] = (
            raw_attachments if isinstance(raw_attachments, list) else []
        )
        turn_parts = _attachment_parts(turn_attachments, settings.max_attachment_bytes)
        # search_context хода истории: если в прошлом ходе был веб-поиск,
        # модель «вспомнит» найденное и не предложит искать заново.
        # Подмешиваем к тексту промпта этого хода (как в текущем).
        turn_prompt = str(turn["prompt"])
        turn_search_context = str(turn.get("search_context", "") or "")
        if turn_search_context:
            turn_prompt = f"{turn_prompt}\n\n---\n{turn_search_context}"
        if turn_parts:
            messages.append(
                {
                    "role": "user",
                    "content": [_text_part(turn_prompt), *turn_parts],  # type: ignore[list-item]
                }
            )
        else:
            messages.append({"role": "user", "content": turn_prompt})
        messages.append({"role": "assistant", "content": str(turn["response"])})

    # Контент последнего сообщения: строка, либо список parts, если есть
    # вложения. Формат parts — стандарт OpenAI chat completions:
    # [{"type": "text", ...}, {"type": "image_url", ...},
    #  {"type": "video_url", ...}, {"type": "file", ...}]
    content_parts: list[dict[str, object]] = [_text_part(prompt)]
    content_parts.extend(_attachment_parts(attachments or [], settings.max_attachment_bytes))

    if len(content_parts) == 1:
        # Только текст — отправляем строкой (проще и совместимее).
        messages.append({"role": "user", "content": prompt})
    else:
        messages.append({"role": "user", "content": content_parts})  # type: ignore[arg-type]
    return messages


def detect_chat_language(text: str) -> str:
    """Определяет язык чата по тексту первого сообщения пользователя.

    Поддерживаемые языки: русский, английский, румынский. Логика —
    эвристика (без внешних библиотек):
    - русская кириллица (а-яА-Я + ё) → "ru";
    - румынские признаки → "ro": диакритики (ă â î ș ț) ИЛИ
      характерные румынские слова (noroc, mulțumesc, ce, cum, faci,
      bine, ziua, seara, dimineața, etc.);
    - иначе (латиница без румынских признаков) → "en".

    Почему эвристика, а не LLM? Детекция языка по одному сообщению —
    тривиальная задача; вызов LLM ради этого удвоил бы стоимость
    каждого хода. Почему не langdetect? Зависимость ради трёх языков
    избыточна.

    Почему слова, а не только диакритики? Румынский часто пишут без
    диакритик («Noroc» вместо «Noroc!», «multumesc» вместо
    «mulțumesc»). Словарь характерных слов покрывает этот случай.

    Возвращает код языка: "ru" | "ro" | "en".
    """
    if not text:
        return "en"
    # Русская кириллица: а-я, А-Я, ё, Ё (юникод-диапазоны).
    cyrillic = sum(1 for ch in text if "\u0400" <= ch <= "\u04ff")
    if cyrillic > 0:
        return "ru"
    # Румынские диакритики: ă â î ș ț (и заглавные variants).
    diacritics = sum(1 for ch in text if ch in "ăâîșțĂÂÎȘȚ")
    if diacritics > 0:
        return "ro"
    # Румынские слова без диакритик: нормализуем (lowercase, без
    # пунктуации) и ищем характерные формы. Словарь — частые румынские
    # слова, которых нет в английском.
    words = set(_RE_ROMANIAN_STOPWORDS & set(_tokenize_words(text)))
    if words:
        return "ro"
    return "en"


# Токенизация для словарной проверки: split по не-буквенным символам,
# lowercase. Простая и достаточная для детекции языка.
_WORD_RE = __import__("re").compile(r"[a-zăâîșț]+", __import__("re").IGNORECASE)


def _tokenize_words(text: str) -> list[str]:
    """Разбивает текст на слова (lowercase, только буквы)."""
    return _WORD_RE.findall(text.lower())


# Характерные румынские слова (без диакритик и с ними), которых нет
# в английском. Покрыты: приветствия, вежливые формы, вопросительные
# слова, частые глаголы/прилагательные, время суток.
_RE_ROMANIAN_STOPWORDS: frozenset[str] = frozenset(
    {
        # Приветствия / вежливость
        "noroc",
        "salut",
        "buna",
        "bune",
        "cee",
        "multumesc",
        "mulțumesc",
        "te rog",
        "rog",
        "persoane",
        "domnule",
        "doamna",
        # Вопросительные / связки
        "ce",
        "cum",
        "unde",
        "cand",
        "cine",
        "care",
        "cati",
        "câte",
        "cat",
        "cât",
        "acesta",
        "aceasta",
        "acest",
        # Частые глаголы / формы
        "faci",
        "face",
        "facem",
        "faceti",
        "faceți",
        "mai",
        "ai",
        "vrem",
        "vreți",
        "vrei",
        "pot",
        "poți",
        "putem",
        "merge",
        "mergi",
        "suntem",
        "este",
        "sunt",
        "eram",
        "fi",
        # Прилагательные / наречия
        "bine",
        "rele",
        "frumos",
        "frumoasă",
        "mult",
        "puțin",
        "putin",
        "foarte",
        "destul",
        "acum",
        "azi",
        "maine",
        "ieri",
        "diseara",
        "dimineata",
        "dimineața",
        "seara",
        "noaptea",
        "zi",
        "noapte",
        # Предлоги / союзы характерные
        "si",
        "și",
        "sau",
        "dar",
        "decât",
        "decat",
        "pentru",
        "cu",
        "fara",
        "fără",
        "pe",
        "la",
        "din",
        "in",
        "în",
        # Прочее характерное
        "da",
        "nu",
        "sigur",
        "ok",
        "perfect",
        "treaba",
        "treabă",
        "lucru",
        "ceva",
        "nimic",
        "tot",
        "toate",
    }
)


# Инструкции языка для системного промпта персоны. Ключ — код языка
# из detect_chat_language. Формулировка принудительная: модель по
# умолчанию склонна отвечать на «своём» языке (русском), поэтому
# инструкция дублируется явно.
_LANGUAGE_INSTRUCTIONS: dict[str, str] = {
    "ru": "Отвечай ВСЕГДА на русском языке, независимо от языка реплик других участников.",
    "ro": (
        "Răspunde INTELEGI întotdeauna în limba română, "
        "indiferent de limba replicilor celorlalți participanți."
    ),
    "en": "Always respond in English, regardless of the language of other participants' messages.",
}


def _format_entry_time(ts: object) -> str:
    """Форматирует метку времени сообщения для истории: «ЧЧ:ММ» или "".

    ts хранится в ISO-формате (UTC). Парсим через datetime.fromisoformat;
    при ошибке (старые записи без ts) возвращаем пустую строку — время
    просто не показывается.
    """
    if not ts:
        return ""
    try:
        from datetime import datetime

        return datetime.fromisoformat(str(ts)).strftime("%H:%M")
    except (ValueError, TypeError):
        return ""


def build_group_messages(
    settings: Settings,
    group_history: list[dict[str, object]],
    persona: dict[str, object],
    current_prompt: str,
    attachments: list[dict[str, str]] | None = None,
    search_context: str = "",
) -> list[ChatMessage]:
    """Собирает сообщения чата для ОДНОЙ реплики персоны в групповом чате.

    Чем отличается от ``build_messages``?
    В классическом чате история — это чередование «промпт пользователя →
    ответ ассистента», и роль assistant всегда одна. В групповом чате
    история — это поток сообщений РАЗНЫХ авторов (пользователь и N персон),
    и каждый раз генерируется ответ КОНКРЕТНОЙ персоны. Поэтому:

    - system = характер персоны (``persona["system_prompt"]``) + список
      участников, чтобы модель знала, с кем говорит;
    - чужие реплики рендерятся как user-сообщения вида
      «[ЧЧ:ММ] Имя сказал(а): текст» — для модели это «внешний мир»,
      её текущая реплика не дублируется; формат с именем и временем
      гарантирует, что персона НЕ спутает, кто что сказал (баг: без
      явного указания автора персоны приписывали реплики друг другу);
    - ПРОШлые реплики ЭТОЙ же персоны — assistant-сообщения: модель
      помнит, что сама уже говорила, и не повторяется;
    - вложения (фото/видео/файлы) есть только у сообщений пользователя —
      персоны их не «приносят», но видят, что пользователь что-то прислал.

    ``search_context`` — результаты веб-поиска (SearXNG), подмешанные
    к системному промпту персоны. Поиск выполняется ОДИН раз за ход
    (по сообщению пользователя) и даётся всем персонам: они видят
    найденные данные и могут использовать их в дискуссии. Пустая
    строка = поиск не выполнялся / не нужен.

    Язык чата: определяется по ПЕРВОМУ сообщению пользователя
    (``detect_chat_language``) и фиксируется для всей дискуссии —
    все персоны отвечают на этом языке, даже если реплики других
    участников на другом языке. Инструкция языка добавляется в
    системный промпт персоны.

    Почему persona передаётся dict, а не типизированная Persona?
    Функция работает на границе сериализации: state Burr — это dict из
    JSON. Приведение к ``Persona`` делает вызывающий код (action), а не
    этот чистый преобразователь.
    """
    persona_name = str(persona["name"])
    participants = _group_participants(group_history, persona_name)
    # Язык чата = язык ПЕРВОГО сообщения пользователя (фиксирован для
    # всей дискуссии). Ищем первое сообщение с author="user".
    chat_language = "en"
    for entry in group_history:
        if entry.get("author") == "user":
            chat_language = detect_chat_language(str(entry.get("content", "")))
            break
    language_instruction = _LANGUAGE_INSTRUCTIONS.get(chat_language, "")
    system_content = (
        f"{persona['system_prompt']}\n\n"
        f"Участники чата: {', '.join(participants)}. "
        "Ты — одна из них; отвечай от своего имени. "
        "В истории чата каждая реплика помечена именем автора и временем — "
        "ВСЕГДА смотри, КТО именно сказал(а) каждую реплику, и не приписывай "
        "свои слова другим участникам.\n"
        "КРИТИЧЕСКИ ВАЖНО про свой ответ: ты генерируешь СВОЮ собственную "
        "реплику. НИКОГДА не копируй, не пересказывай и не цитируй чужие "
        "реплики как свой ответ. Твой ответ должен быть НОВЫМ текстом от "
        "твоего имени — не дубликатом того, что уже сказал кто-то другой. "
        "Если хочешь сослаться на чужую реплику — ответь НА НЕЁ своими "
        "словами, а не повторяй её.\n"
        f"{language_instruction}"
    )
    if search_context:
        # Результаты поиска — как справочный блок: персона может
        # цитировать найденные данные в дискуссии.
        system_content = f"{system_content}\n\n---\n{search_context}"
    messages: list[ChatMessage] = [{"role": "system", "content": system_content}]

    # Берём последние N сообщений истории (лимит как в классике — защита
    # контекста). Считаем в сообщениях, а не в «ходах»: в группе ход ≠ пара.
    window = group_history[-settings.max_context_turns * 2 :]
    for entry in window:
        author = str(entry.get("author", "user"))
        content = str(entry.get("content", ""))
        time_prefix = _format_entry_time(entry.get("ts"))
        if author == "persona":
            entry_name = str(entry.get("name", "?"))
            if entry_name == persona_name:
                # своя прошлая реплика — роль assistant
                messages.append({"role": "assistant", "content": content})
            else:
                # чужая реплика — роль user с ЯВНЫМ указанием автора и
                # времени: «[ЧЧ:ММ] Имя сказал(а): текст». Персона не
                # спутает, кто что сказал (баг: без явного автора персоны
                # приписывали реплики друг другу).
                prefix = f"[{time_prefix}] " if time_prefix else ""
                messages.append(
                    {"role": "user", "content": f"{prefix}{entry_name} сказал(а): {content}"}
                )
        else:
            # сообщение пользователя: текст + вложения этого сообщения
            raw_attachments = entry.get("attachments") or []
            entry_attachments: list[dict[str, str]] = (
                raw_attachments if isinstance(raw_attachments, list) else []
            )
            user_prefix = f"[{time_prefix}] Пользователь: " if time_prefix else "Пользователь: "
            parts = [_text_part(f"{user_prefix}{content}")]
            parts.extend(_attachment_parts(entry_attachments, settings.max_attachment_bytes))
            if len(parts) == 1:
                messages.append({"role": "user", "content": f"{user_prefix}{content}"})
            else:
                messages.append({"role": "user", "content": parts})  # type: ignore[arg-type]

    # Текущий запрос: реплика пользователя, на которую отвечает персона.
    # Вложения текущего сообщения — только здесь.
    # ВАЖНО: current_prompt может быть ПУСТЫМ, если вызывающий код уже
    # добавил сообщение пользователя в group_history (так делает
    # stream_group). Тогда финальное сообщение НЕ добавляем — иначе
    # текст пользователя задваивается в запросе и модель «видит» его
    # дважды (баг: персоны считали повторяющиеся «приветы»).
    if not current_prompt:
        return messages
    content_parts: list[dict[str, object]] = [_text_part(f"Пользователь: {current_prompt}")]
    content_parts.extend(_attachment_parts(attachments or [], settings.max_attachment_bytes))
    if len(content_parts) == 1:
        messages.append({"role": "user", "content": f"Пользователь: {current_prompt}"})
    else:
        messages.append({"role": "user", "content": content_parts})  # type: ignore[arg-type]
    return messages


def _group_participants(group_history: list[dict[str, object]], persona_name: str) -> list[str]:
    """Уникальный список участников чата: «Пользователь» + имена персон.

    Порядок: пользователь первым, затем персоны в порядке первого
    появления в истории. Имя текущей персоны не дублируется.
    """
    participants = ["Пользователь"]
    seen = {persona_name}
    for entry in group_history:
        if entry.get("author") == "persona":
            name = str(entry.get("name", "?"))
            if name not in seen:
                seen.add(name)
                participants.append(name)
    return participants
