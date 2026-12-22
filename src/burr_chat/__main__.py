"""Точка входа приложения.

Зачем нужен этот модуль
-----------------------
``main()`` — это *composition root* (корень сборки): единственное место,
где выбираются конкретные реализации и всё связывается вместе (Settings из
env, OpenAIChatClient, граф, цикл). Все остальные модули остаются
абстрактными и тестируемыми. Это классический паттерн «composition root»
из чистой архитектуры.

Два режима запуска:
- по умолчанию — веб-сервер (FastAPI/uvicorn) на WEB_HOST:WEB_PORT;
- ``--cli`` — старый интерактивный чат в терминале.

Python concepts demonstrated
----------------------------
- ``argparse``: стандартный модуль для разбора аргументов командной
  строки. ``--cli`` — флаг (store_true), потому что это переключатель
  режима, а не значение.
- guard ``if __name__ == "__main__":``: ``__name__`` равно ``"__main__"``
  только когда файл запущен напрямую (``python -m burr_chat``), а не при
  импорте. Без guard-а импорт этого модуля запустил бы приложение.
- ``python -m burr_chat`` работает потому, что Python затем выполняет
  ``__main__.py`` внутри пакета — стандартный способ сделать пакет
  запускаемым.
- Различные коды выхода (0 ок / 1 runtime / 2 конфигурация) позволяют
  shell-скриптам и CI различать виды сбоев.
"""

from __future__ import annotations

import argparse
import logging
import sys

from burr_chat.application import build_application
from burr_chat.cli import run_chat_loop
from burr_chat.config import ConfigError, Settings
from burr_chat.llm import OpenAIChatClient


def main(argv: list[str] | None = None) -> int:
    """Разбирает аргументы, настраивает логирование и запускает режим.

    Параметр ``argv`` (по умолчанию None → sys.argv[1:]) добавлен
    ради тестируемости: тест может вызвать main(["--cli"]) без
    подмены глобального sys.argv.
    """
    parser = argparse.ArgumentParser(
        prog="burr-chat",
        description="Чат-приложение на Burr: веб-интерфейс или CLI.",
    )
    parser.add_argument(
        "--cli",
        action="store_true",
        help="запустить интерактивный чат в терминале вместо веб-сервера",
    )
    args = parser.parse_args(argv)

    # basicConfig должен вызываться до любого логирования, чтобы корневой
    # обработчик и формат были настроены. %-8s выравнивает имя уровня до
    # 8 символов для аккуратного вывода ("INFO    ", "ERROR   ").
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )

    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        # Проблемы конфигурации фатальны и отличаются от runtime-проблем:
        # код выхода 2 (конвенция: 2 = неправильное использование программы).
        logging.getLogger(__name__).error("Invalid configuration: %s", exc)
        return 2

    if args.cli:
        # Старый режим: граф без персистора + терминальный цикл.
        app = build_application(settings, OpenAIChatClient(settings))
        return run_chat_loop(app)

    # Веб-режим: uvicorn запускает ASGI-приложение.
    # import внутри функции — чтобы --cli не требовал fastapi/uvicorn.
    import uvicorn

    from burr_chat.web.app import create_app

    web_app = create_app(settings, OpenAIChatClient(settings))
    logging.getLogger(__name__).info(
        "Запуск веб-сервера на http://%s:%d", settings.web_host, settings.web_port
    )
    # log_level="warning": uvicorn не должен дублировать наш логгер —
    # каждый HTTP-запрос в INFO слишком засоряет консоль.
    uvicorn.run(web_app, host=settings.web_host, port=settings.web_port, log_level="warning")
    return 0


if __name__ == "__main__":
    # sys.exit(main()) — не просто main() — чтобы вернувшийся int стал кодом
    # выхода процесса, видимым shell-ом ($LASTEXITCODE в pwsh).
    sys.exit(main())
