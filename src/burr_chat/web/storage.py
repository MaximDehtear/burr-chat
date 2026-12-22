"""Хранилище загруженных файлов (любой тип).

Зачем нужен этот модуль
-----------------------
Слой «storage» изолирует ВСЁ, что связано с файлами на диске: лимиты
размера, генерацию имён, пути и определение «kind» (что можно отправить
в LLM). Роутеры FastAPI не должны знать, где и как лежат файлы — они
передают байты, получают готовую запись ``StoredFile``.

Концепции, которые здесь демонстрируются
----------------------------------------
- «Kind» — НЕ валидация, а маршрутизация: любой файл принимается, но
  только image/video имеют kind, достаточный для отправки в модель
  (vision API). Остальные файлы получают kind="file" — они хранятся,
  показываются в чате карточкой «скачать» и в LLM не отправляются.
- uuid4 для имён: пользовательские имена файлов содержат опасные символы
  (../, пробелы, юникод) и могут конфликтовать. UUID безопасен и не
  раскрывает порядок загрузки. Расширение исходного имени сохраняется
  (для скачивания), но Никогда не используется как путь на диске.
- dataclass для результата: типизированный «конверт» вместо кортежа
  (path, kind) — самодокументируемый.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)


class UploadError(ValueError):
    """Файл не принят: превышен лимит размера или файл пустой."""


@dataclass(frozen=True, slots=True)
class StoredFile:
    """Результат успешной загрузки одного файла."""

    path: Path  # абсолютный путь на диске
    url_path: str  # URL-путь для отдачи клиенту (/uploads/<name>)
    kind: str  # "image" | "video" | "file" (file = не отправляется в LLM)
    original_name: str  # исходное имя (для показа в UI)


# Типы, которые модель реально понимает (проверено на сервере basalt:
# image_url и video_url parts принимаются). Остальное — kind="file".
_LLM_KINDS: dict[str, str] = {
    "image/jpeg": "image",
    "image/png": "image",
    "image/gif": "image",
    "image/webp": "image",
    "video/mp4": "video",
    "video/webm": "video",
    "video/quicktime": "video",
}

# Магические байты для определения image/video по содержимому (а не по
# заголовку/расширению — они подделываются). Порядок важен: RIFF у WebP.
_MAGIC_SIGNATURES: list[tuple[bytes, str]] = [
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG", "image/png"),
    (b"GIF8", "image/gif"),
    (b"\x1a\x45\xdf\xa3", "video/webm"),
]


class UploadStore:
    """Сохраняет загруженные файлы на диск (любой тип)."""

    def __init__(self, uploads_dir: Path, max_bytes: int) -> None:
        self._dir = uploads_dir
        self._max_bytes = max_bytes
        # exist_ok=True: каталог создаётся один раз при старте сервера,
        # а не при каждой загрузке.
        self._dir.mkdir(parents=True, exist_ok=True)

    def save(self, filename: str, content: bytes, content_type: str | None) -> StoredFile:
        """Сохраняет файл. Бросает UploadError только при отказе по размеру.

        Почему нет whitelist типов?
        Пользователь просит принимать ЛЮБОЙ файл. Безопасность здесь
        обеспечивается не списком разрешённых типов, а:
        1. лимитом размера (защита от диск-бомб);
        2. uuid-именами на диске (исходное имя не используется как путь —
           path traversal невозможен);
        3. раздачей через StaticFiles (не исполняет содержимое).
        Единственная реальная риска — XSS через HTML/SVG, но мы отдаём
        файлы как вложения (Content-Disposition), а не рендерим в
        странице, поэтому он не реализуется.
        """
        if len(content) > self._max_bytes:
            raise UploadError(
                f"Файл слишком большой: {len(content)} байт "
                f"(лимит {self._max_bytes // (1024 * 1024)} МБ)"
            )
        if not content:
            raise UploadError("Пустой файл")

        kind = self._detect_kind(content, content_type)
        extension = self._safe_extension(filename)

        # uuid4().hex — 32 символа без дефисов: безопасно для любой ФС.
        # Расширение из исходного имени — только для скачивания, на диске
        # путь всегда uuid-имя.
        stored_name = f"{uuid.uuid4().hex}{extension}"
        path = self._dir / stored_name
        # "wb" — бинарный режим: текстовый режим на Windows ломает
        # двоичные данные (переносы строк \r\n).
        path.write_bytes(content)
        logger.info("Saved upload %s (%s, %d bytes)", stored_name, kind, len(content))

        return StoredFile(
            path=path,
            url_path=f"/uploads/{stored_name}",
            kind=kind,
            original_name=filename,
        )

    @staticmethod
    def _detect_kind(content: bytes, content_type: str | None) -> str:
        """Определяет kind файла: image/video (для LLM) или file (хранить).

        Сначала смотрим на заявленный content_type (быстрый путь), но
        для image/video ВСЕГДА подтверждаем по магическим байтам —
        заголовок подделывается. Неизвестное/неподтверждённое → "file".
        """
        declared = ""
        if content_type:
            # Отбрасываем параметры типа: "video/mp4; codecs=..." -> "video/mp4"
            declared = content_type.split(";")[0].strip().lower()

        if declared in _LLM_KINDS:
            # Подтверждаем по содержимому, если есть сигнатура.
            for magic, mime in _MAGIC_SIGNATURES:
                if content.startswith(magic):
                    return _LLM_KINDS.get(mime, "file")
            # Для типов без простой сигнатуры (mp4/mov/webp) доверяем
            # content_type: даже если подделали — файл просто нейдёт в
            # LLM и сервер его отвергнет, а хранилище не пострадает.
            if declared in ("video/mp4", "video/quicktime", "image/webp"):
                return _LLM_KINDS[declared]
        return "file"

    @staticmethod
    def _safe_extension(filename: str) -> str:
        """Извлекает безопасное расширение из имени файла.

        Why не просто Path.suffix?
        Имя может содержать что угодно ("archive.tar.gz" → ".gz" — ок,
        но "../../evil.exe" → ".exe" — тоже ок как строка, однако мы
        НИКОГДА не используем его как путь). Ограничиваем длину и
        выкидываем всё кроме [a-z0-9], чтобы имя на диске было предсказуемым.
        """
        suffix = Path(filename).suffix.lower()
        cleaned = "".join(ch for ch in suffix if ch.isalnum())
        # Лимит 10 символов: ".tar.gz"-подобные составные не нужны,
        # а длинные/странные расширения режем.
        return f".{cleaned[:10]}" if cleaned else ""
        return None
