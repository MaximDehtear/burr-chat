"""Интерактивный CLI-цикл, управляющий Burr-приложением.

Зачем нужен этот модуль
-----------------------
CLI — это самый *внешний* слой: он владеет stdin/stdout, кодами выхода и
представлением ошибок. Он ничего не знает про LLM API или внутренности
графа — просто крутит ``app.run()`` и показывает результаты. Такая
слоистость означает, что этот файл можно заменить веб-обработчиком или
тестовой обвязкой, не трогая ничего остального.

Концепции Python, которые здесь демонстрируются
-----------------------------------------------
- Возвращать ``int`` код выхода из ``main`` вместо вызова ``sys.exit()``
  в глубине кода: делает функции тестируемыми (тест может вызвать
  ``run_chat_loop`` и проверить возвращаемое значение) и оставляет единственный
  вызов ``sys.exit`` на границе программы.
- ``except (EOFError, KeyboardInterrupt)``: ``input()`` бросает EOFError при
  закрытом stdin (например, при вводе из пайпа вроде
  ``echo hi | python app.py``) и KeyboardInterrupt на Ctrl+C. Относиться к
  обоим как к «пользователь хочет уйти» делает приложение пригодным для
  скриптов и дружелюбным к Ctrl+C.
- Распаковка кортежа с «одноразовым» именем (``node, _result, state``):
  ведущее подчёркивание сигнализирует «намеренно не используется» читателям
  и линтерам.
"""

from __future__ import annotations

import logging

from burr.core import Application

from burr_chat.llm import LLMError

logger = logging.getLogger(__name__)

# Дублируется из application.py намеренно: этот модуль не должен импортировать
# слой графа ради строковой константы. Если это когда-нибудь разъедется,
# решение — крошечный общий модуль констант, а не импорт, нарушающий
# слоистость.
EXIT_COMMAND = "exit"


def _read_prompt(prompt: str) -> str:
    """Читает одну строку из stdin, относясь к EOF/Ctrl+C как к команде выхода.

    Почему голый ``print()`` в обработчике?
    Ctrl+C прерывает строку *до* того, как напечатан перевод строки, оставляя
    курсор прилипшим к промпту. Пустой print() восстанавливает чистую строку.
    """
    try:
        return input(prompt)
    except (EOFError, KeyboardInterrupt):
        print()
        return EXIT_COMMAND


def run_chat_loop(app: Application) -> int:
    """Запускает human-in-the-loop чат-цикл, пока пользователь не выйдет.

    Возвращает код выхода процесса (0 при успехе, 1 при сбое).

    Почему halt_after вместо того, чтобы позволить графу крутиться вечно?
    Паттерн human-in-the-loop в Burr: граф *хочет* циклиться
    (call_llm -> read_prompt -> ...), но run() должен ставить паузу после
    каждого хода, чтобы CLI мог считать следующий промпт из stdin.
    ``halt_after`` останавливает выполнение сразу после завершения
    именованных actions, а следующий ``app.run()`` продолжает оттуда.
    Заметьте: ``inputs`` применяются только к ПЕРВОМУ action запуска,
    поэтому промпт передаётся каждый раз — read_prompt всегда первый
    action после паузы (halt).
    """
    prompt = _read_prompt("Prompt: ")

    while True:
        try:
            # app.run возвращает (последний_узел, result_container, state).
            node, _result, state = app.run(
                halt_after=["call_llm", "finish"],
                inputs={"prompt": prompt},
            )
        except LLMError as exc:
            # Сообщение уже залогировано с трейсбеком в llm.py; здесь мы
            # только показываем пользователю чистую однострочную ошибку и
            # выходим.
            logger.error("%s", exc)
            return 1

        if node is None:
            # Burr возвращает None, когда у графа нет подходящего перехода
            # из текущего узла — это баг сборки графа, а не ошибка
            # пользователя.
            logger.error("Graph has nowhere to go -- stopping.")
            return 1

        if node.name == "finish":
            # Пользователь набрал "exit": read_prompt установил exit=True
            # и граф маршрутизировал в finish. Нормальное завершение.
            break

        # Показать ответ, затем размер контекста (полезно видеть, как
        # история растёт / обрезается на max_context_turns).
        print(f"\n{state.get('last_response', '')}")
        print(f"[{len(state.get('history', []))} turns in context]")
        prompt = _read_prompt("Prompt [exit]: ")

    return 0
