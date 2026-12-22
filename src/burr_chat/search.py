"""Веб-поиск через SearXNG: провайдер, кэш, нормализация результатов.

Зачем нужен этот модуль
-----------------------
Модель (LLM) не имеет доступа к интернету: её знания обрываются на дате
обучения. Этот слой даёт чату возможность искать актуальную информацию
и подмешивать найденное в контекст запроса к модели.

Архитектура (те же принципы, что и в остальном проекте):
- ``SearchProvider`` — Protocol (структурный интерфейс): домен не знает
  про конкретный движок, только про «поиск по запросу».
- ``SearXNGProvider`` — реализация на self-hosted SearXNG (бесплатно,
  без ключей, приватно — запросы не уходят третьим лицам).
- ``SearchCache`` — TTL-кэш: повторный одинаковый запрос не тратит
  обращение к движку (паттерн из AnythingLLM webCache).
- Нормализация в единый ``SearchResult {title, link, snippet}``:
  модель видит одинаковую структуру независимо от движка.

Концепции, которые здесь демонстрируются:
- ``Protocol`` для интерфейса провайдера (как ChatClient в llm.py).
- dataclass(frozen=True) для результата — неизменяемый «конверт».
- ``time.monotonic()`` для TTL вместо ``time.time()``: монотонные часы
  не прыгают при смене системного времени/NTP-синхронизации.
- Поток результатов обрезается до ``max_results`` и сниппеты до
  ``snippet_chars`` — защита контекста модели (урок CSV 3.5 МБ).
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlencode

import httpx

from burr_chat.config import Settings

logger = logging.getLogger(__name__)


class SearchError(RuntimeError):
    """Поиск не удался: движок недоступен или вернул ошибку."""


# Слова-императивы, которые пользователь адресует ассистенту, а не
# поисковику. В живом тесте запрос «поищи погоду в бельцах» давал
# шумную выдачу — чистый «погода в бельцах» ищет лучше.
_QUERY_NOISE_PREFIXES = (
    "поищи",
    "найди",
    "посмотри",
    "погугли",
    "загугли",
    "search for",
    "find",
    "look up",
    "google",
)


def clean_query(prompt: str) -> str:
    """Очищает промпт пользователя от императивов обращения к ассистенту.

    Дешёвая эвристика вместо LLM-вызова: срезаем начальные слова-императивы
    и служебные конструкции («поищи в интернете», «найди в сети»). Если
    после очистки строка пуста — возвращаем исходную (лучше шумный, чем
    пустой запрос).

    Почему не LLM-вызов «выдели поисковый запрос»? Дороже (лишний round
    trip к модели) и медленнее; эвристика покрывает 90% случаев в чате.
    Если понадобится качество выше — заменим на LLM-вызов с кэшем.
    """
    query = prompt.strip()
    lowered = query.lower()
    for prefix in _QUERY_NOISE_PREFIXES:
        if lowered.startswith(prefix + " "):
            query = query[len(prefix) :].strip()
            lowered = query.lower()
            # Срезаем и «в интернете»/«в сети»/«online» после императива.
            for noise in ("в интернете", "в сети", "online", "на сайте"):
                if lowered.endswith(noise):
                    query = query[: -len(noise)].strip()
                    lowered = query.lower()
            break
    return query or prompt.strip()


@dataclass(frozen=True, slots=True)
class SearchResult:
    """Один результат поиска в нормализованном виде.

    Почему frozen? Результат — значение, а не мутable объект: его
    кладут в кэш и в контекст модели, изменение было бы багом.
    """

    title: str
    link: str
    snippet: str


class SearchProvider(Protocol):
    """Интерфейс поискового провайдера.

    Структурный Protocol: любая реализация с методом ``search``
    совместима. Тестовая «рыба» — обычный класс без импортов отсюда.
    """

    def search(self, query: str) -> list[SearchResult]:
        """Вернуть результаты поиска (пустой список, если ничего не найдено)."""
        ...


class SearchCache:
    """Простой TTL-кэш результатов поиска.

    Почему не Redis/SQLite? Для однопользовательского чата dict в
    памяти достаточен; TTL предотвращает рост памяти и даёт свежие
    результаты после истечения времени жизни.
    """

    def __init__(self, ttl_seconds: int = 900) -> None:
        self._ttl = ttl_seconds
        # query -> ( monotonic_deadline, results )
        self._store: dict[str, tuple[float, list[SearchResult]]] = {}

    def get(self, query: str) -> list[SearchResult] | None:
        entry = self._store.get(query)
        if entry is None:
            return None
        deadline, results = entry
        if time.monotonic() > deadline:
            # Просроченная запись удаляется сразу (лениная очистка):
            # не держим мёртвый мусор в памяти.
            del self._store[query]
            return None
        return results

    def set(self, query: str, results: list[SearchResult]) -> None:
        self._store[query] = (time.monotonic() + self._ttl, results)


class SearXNGProvider:
    """Поиск через self-hosted SearXNG (JSON API).

    API: GET {url}/search?q=<query>&format=json
    Ответ: {"results": [{"url", "title", "content", ...}]}

    Почему httpx, а не requests? Проект уже использует httpx (через
    openai SDK); одна HTTP-библиотека на всё — меньше зависимостей и
    согласованность. Sync-клиент: Burr-граф синхронный, асинхронный
    мост не нужен (см. web/app.py — worker в threadpool).
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._cache = SearchCache()
        # timeout: SearXNG агрегирует десятки движков — может думать
        # несколько секунд; 15 с покрывает почти все случаи.
        self._client = httpx.Client(timeout=15.0)
        # Последний запрос: нужен _normalize для эвристики релевантности.
        self._last_query = ""

    @property
    def enabled(self) -> bool:
        """Поиск включён, если задан непустой URL инстанса."""
        return bool(self._settings.searxng_url.strip())

    def search(self, query: str) -> list[SearchResult]:
        """Ищет в SearXNG; результат кэшируется на TTL.

        Запрос очищается от императивов («поищи», «найди») перед
        отправкой движку: сырой промпт пользователя содержит слова
        обращения к ассистенту, которые только шумят в поисковой
        выдаче.

        Ошибки сети/движка переводятся в SearchError с понятным
        сообщением — вызывающий код (stream_llm) решает, как показать
        их пользователю (не роняя весь ход диалога при недоступности
        поиска: см. обработку в application.py).
        """
        query = clean_query(query)
        if not query:
            return []
        # Запоминаем запрос для эвристики релевантности в _normalize.
        self._last_query = query

        cached = self._cache.get(query)
        if cached is not None:
            logger.debug("Search cache hit for %r", query)
            return cached

        if not self.enabled:
            raise SearchError("Поиск выключен: не задан URL SearXNG (SEARXNG_URL)")

        # categories=general: отсекает тематические движки (images,
        # videos, music), которые в тесте с погодой вернули Vimeo и
        # Instagram вместо прогнозов. language=ru-RU Boosting:
        # русскоязычные источники ранжируются выше для русских запросов.
        params = urlencode(
            {"q": query, "format": "json", "categories": "general", "language": "ru-RU"}
        )
        url = f"{self._settings.searxng_url.rstrip('/')}/search?{params}"
        try:
            response = self._client.get(url)
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPError as exc:
            logger.exception("SearXNG request failed: %s", url)
            raise SearchError(f"Поиск недоступен: {exc}") from exc
        except ValueError as exc:
            # Тело ответа не JSON: инстанс может требовать format=json
            # в настройках или быть за прокси с HTML-ошибкой.
            logger.exception("SearXNG returned non-JSON response")
            raise SearchError(
                "Поиск вернул некорректный ответ (проверь format=json в настройках SearXNG)"
            ) from exc

        results = self._normalize(data.get("results", []))
        self._cache.set(query, results)
        logger.info("Search %r -> %d results", query, len(results))
        return results

    def search_with_content(self, query: str) -> tuple[list[SearchResult], str]:
        """Ищет и ДОГРУЖАЕТ контент топ-страниц для полного контекста.

        Возвращает (results, content_block): results — для цитирования
        ссылок, content_block — извлечённый текст топ-страниц для модели.

        Почему отдельный метод, а не внутри search()?
        search() остаётся дешёвым (один запрос к SearXNG + кэш); догрузка
        контента — enhancement, который вызывается только когда нужно.
        Разделение позволяет кэшировать результаты поиска отдельно от
        контента (контент страниц устаревает быстрее, чем выдача).
        """
        results = self.search(query)
        if not results:
            return results, ""

        # Догружаем контент топ-N страниц параллельно не будем (синхронно,
        # просто и предсказуемо; N=3 — приемлемая задержка).
        content_parts: list[str] = []
        for result in results[:_CONTENT_FETCH_TOP_N]:
            page_text = fetch_page_content(result.link, self._client)
            if page_text:
                content_parts.append(f"[{result.title}]({result.link}):\n{page_text}")

        content_block = ""
        if content_parts:
            content_block = (
                "Полный контент найденных страниц (используй для точного ответа):\n\n"
                + "\n\n".join(content_parts)
            )
        return results, content_block

    def _normalize(self, raw_results: list[dict]) -> list[SearchResult]:
        """Приводит ответы SearXNG к единому SearchResult и режет размеры.

        Фильтрация мусора (проверено на живом запросе «погода в бельцах»):
        - результаты без ссылки — бесполезны для цитирования;
        - результаты с пустым сниппетом — модель не из чего будет
          отвечать;
        - нерелевантные результаты: в живом тесте топ-10 содержал
          «Ремонт бытовой техники» и «Набор столовых приборов» —
          отсекаем эвристикой релевантности заголовка/сниппета к запросу.

        Почему режем сниппеты? Контекст модели ограничен; 10 результатов
        по 2000 символов = 20K символов ≈ 6K токенов — это много для
        «просто сниппетов». 500 символов на результат — компромисс
        (тот же порог, что использует AnythingLLM).
        """
        settings = self._settings
        normalized: list[SearchResult] = []
        # Ключевые слова запроса для эвристики релевантности: берём
        # слова длиннее 3 символов из очищенного запроса.
        query_words = {w for w in re.split(r"\W+", clean_query(self._last_query)) if len(w) > 3}
        for item in raw_results:
            title = str(item.get("title", "")).strip()
            link = str(item.get("url", "")).strip()
            snippet = str(item.get("content", "") or item.get("snippet", "")).strip()
            if not link:
                continue  # результат без ссылки бесполезен для цитирования
            if not snippet:
                # Пустой сниппет = модель не получит из него ничего.
                continue
            # Эвристика релевантности: заголовок или сниппет должен
            # содержать хотя бы одно ключевое слово запроса. Отсекает
            # «Ремонт бытовой техники» и «Набор столовых приборов»
            # из запроса «погода в бельцах».
            if query_words and not any(
                w in title.lower() or w in snippet.lower() for w in query_words
            ):
                continue
            normalized.append(
                SearchResult(
                    title=title or link,
                    link=link,
                    snippet=snippet[: settings.search_snippet_chars],
                )
            )
            if len(normalized) >= settings.search_max_results:
                break
        return normalized


def format_results_for_llm(results: list[SearchResult]) -> str:
    """Форматирует результаты поиска в текстовый блок для контекста модели.

    Почему текст, а не structured parts? SearXNG отдаёт сниппеты —
    это именно текст для чтения моделью, а не вложения. Markdown-список
    со ссылками — формат, который модели понимают лучше всего и который
    легко отобразить в ответе с цитатами.
    """
    if not results:
        return ""
    lines = ["Результаты веб-поиска (используй их, если релевантны):"]
    for i, result in enumerate(results, start=1):
        lines.append(f"{i}. {result.title}\n   Ссылка: {result.link}\n   {result.snippet}")
    return "\n".join(lines)


# Сколько топ-страниц догружать для извлечения полного контента.
# 2-3 страницы — компромисс: больше = медленнее и больше контекста,
# меньше = модель может не найти ответ в сниппетах.
_CONTENT_FETCH_TOP_N = 3
# Максимальный размер извлечённого текста на страницу (символов).
# ~2000 симв ≈ 600 токенов на страницу; 3 страницы ≈ 1.8K токенов.
_CONTENT_MAX_CHARS = 2000
# Таймаут догрузки контента: страницы могут быть медленными.
_CONTENT_TIMEOUT = 8.0


def fetch_page_content(url: str, client: httpx.Client) -> str:
    """Выкачивает страницу и извлекает основной текст (без HTML-мусора).

    Зачем это нужно? Сниппеты SearXNG — это meta-описания («Подробный
    прогноз погоды на 14 дней...»), а не содержимое страницы. В живом
    тесте модель жаловалась: «нашлись только ссылки, а самих цифр нет» —
    цифры (температура, ветер) рендерятся НА странице, а не в сниппете.
    Догрузка топ-страниц даёт модели реальный контент.

    Извлечение текста: грубая, но рабочая эвристика — убираем script/style,
    теги, схлопываем пробелы. Полноценная extract-библиотека (readability)
    была бы лучше, но добавляет зависимость; для чата хватает.

    При любой ошибке возвращаем пустую строку: догрузка контента —
    enhancement, а не критический путь (graceful degradation).
    """
    try:
        response = client.get(url, timeout=_CONTENT_TIMEOUT, follow_redirects=True)
        response.raise_for_status()
        html = response.text
    except httpx.HTTPError:
        logger.warning("Content fetch failed for %s", url, exc_info=True)
        return ""

    # Убираем script/style/комментарии — в них нет текста для модели.
    text = re.sub(
        r"<(script|style|noscript)[^>]*>.*?</\1>", " ", html, flags=re.DOTALL | re.IGNORECASE
    )
    text = re.sub(r"<!--.*?-->", " ", text, flags=re.DOTALL)
    # Убираем все остальные теги, оставляя текст.
    text = re.sub(r"<[^>]+>", " ", text)
    # Декодируем частые HTML-сущности.
    for entity, char in (
        ("&amp;", "&"),
        ("&lt;", "<"),
        ("&gt;", ">"),
        ("&quot;", '"'),
        ("&nbsp;", " "),
    ):
        text = text.replace(entity, char)
    # Схлопываем пробелы и переносы.
    text = re.sub(r"\s+", " ", text).strip()
    return text[:_CONTENT_MAX_CHARS]
