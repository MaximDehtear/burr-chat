"""Связывание Burr-приложения: actions, transitions и построение графа.

Зачем нужен этот модуль
-----------------------
Это «слой композииции» (composition layer) чистой архитектуры: он знает о
Burr и о LLM-клиенте, но не содержит цикла ввода-вывода и не парсит
конфигурацию. Всё здесь декларативно — описывается, ЧТО такое граф, а не
КАК его крутить (это работа cli.py).

Концепции Burr, которые здесь демонстрируются
---------------------------------------------
- **action** — это функция вида ``state -> state``. Burr отслеживает каждое
  изменение состояния, что бесплатно даёт replay, персистентность и UI.
- **reads/writes** в ``@action(...)`` — это *контракт*: Burr использует их
  для валидации графа (action, читающий ключ, который никто не пишет, —
  это баг) и для вычисления того, что показывать в UI.
- **Переходы (transitions)** проверяются в порядке объявления; первое
  истинное условие побеждает. ``default`` — безусловный запасной вариант.
- ``expr("exit")`` компилирует небольшое выражение по состоянию. (Под
  капотом используется eval, поэтому никогда не стройте выражения из
  пользовательского ввода; ``safe_expr()`` — альтернатива с allowlist.)
- ``bind(action, **kwargs)`` выполняет инъекцию зависимостей: оборачивает
  action так, чтобы дополнительные параметры (здесь ``chat_client``)
  предоставлялись фреймворком, а не читались из globals. Заметьте:
  у ApplicationBuilder НЕТ метода ``with_bind`` — привязка происходит на
  уровне action.
"""

from __future__ import annotations

import logging
import random
import threading
import time
from collections.abc import Generator
from datetime import datetime, timezone
from typing import cast

from burr.core import Application, ApplicationBuilder, State, action, default, expr
from burr.core.action import bind, streaming_action
from burr.tracking.base import TrackingClient

from burr_chat.config import Settings
from burr_chat.llm import ChatClient, build_group_messages, build_messages
from burr_chat.personas import Persona
from burr_chat.search import SearchError, format_results_for_llm

logger = logging.getLogger(__name__)

# Общий константный ключ, чтобы CLI и action согласованно понимали
# команду выхода. (cli.py держит свою копию, чтобы не импортировать
# application.py ради одной строки — намеренное небольшое дублирование
# ради чистоты слоёв.)
EXIT_COMMAND = "exit"

# ---------------------------------------------------------------------------
# Прерывание групповой дискуссии («вмешательство» пользователя)
# ---------------------------------------------------------------------------
# Сессия идёт в worker-потоке (asyncio.to_thread); HTTP-роутер живёт в
# event loop. Единственный способ сказать «стоп» запущенному stream_group
# — общий флаг. threading.Event: set() из роутера, wait() в цикле паузы.
#
# Почему не отмена задачи asyncio? Worker — отдельный ОС-поток, task.cancel()
# его не прерывает (только помечает). Флаг — единственный надёжный способ.
#
# Почему один глобальный Event, а не словарь по сессиям?
# Сервер однопользовательский (один чат за раз), а «вмешаться» можно
# только в ТЕКУЩУЮ идущую дискуссию. Словарь добавил бы утечку (ключи
# сессий) и сложность без выгоды. Сброс — в начале каждого хода.
_interrupt_event = threading.Event()


def request_group_interrupt() -> None:
    """Просит запущенную групповую дискуссию остановиться.

    Вызывается HTTP-роутером (кнопка «Вмешаться» во фронтенде).
    Пауза между репликами проверяет флаг и завершает ход досрочно:
    история и счётчики коммитятся тем же финальным yield, что и обычно.
    """
    _interrupt_event.set()


def _reset_interrupt() -> None:
    """Сбрасывает флаг прерывания перед новым ходом (внутреннее)."""
    _interrupt_event.clear()


@action(
    reads=[],
    writes=[
        "prompt",
        "exit",
        "attachments",
        "use_search",
        "continue_discussion",
        "start_discussion",
    ],
)
def read_prompt(
    state: State,
    prompt: str,
    attachments: list[dict[str, str]] | None = None,
    use_search: bool = False,
    mode: str | None = None,
    continue_discussion: bool = False,
    start_discussion: bool = False,
) -> State:
    """Узел human-in-the-loop: промпт (и вложения) приходят как вход запуска.

    Почему reads=[] но writes=["prompt", "exit", "attachments", "use_search"]?
    ``prompt``, ``exit``, ``attachments`` и ``use_search`` — это *входы*,
    подаваемые через ``app.run(inputs=...)`` у первого action запуска —
    они не читаются из предыдущего состояния. Объявление их в ``writes``
    документирует, что именно этот action — место, куда они попадают в
    состояние.

    ВАЖНО: Burr передаёт ``inputs`` только ПЕРВОМУ действию запуска.
    Если attachments не записать здесь в state, stream_llm (который
    читает их из state) никогда их не увидит. Параметр ``attachments``
    имеет default=None, чтобы CLI-граф (где inputs={"prompt": ...} без
    вложений) работал без изменений.

    Почему ``prompt.strip().lower() == EXIT_COMMAND``?
    Нормализация пользовательского ввода: " Exit ", "EXIT" и "exit" — всё
    означает выход. Сравнение с константой избегает магических строк,
    раскиданных по коду.

    Burr actions должны ВОЗВРАЩАТЬ новое состояние (state.update это
    делает); мутация на месте сломала бы отслеживание изменений и replay
    в Burr.

    Параметр ``mode`` (групповой чат): сессия создаётся «пустой» — запись в
    БД появляется только после первого хода. Поэтому тип сессии
    (classic/group) передаётся как input ПЕРВОГО хода и записывается в
    state здесь. Дальше mode читается из state и никуда не передаётся.

    Параметр ``continue_discussion`` (групповой чат): флаг «продолжить
    дискуссию БЕЗ сообщения пользователя» — ставится, когда пользователь
    добавил счётчик реплик в настройках и закрыл окно. Ход без prompt:
    stream_group не добавляет сообщение пользователя в историю, а
    продолжает дискусию с того Speaking, чья очередь по ротации после
    последнего говорившего.

    Параметр ``start_discussion`` (групповой чат): флаг «СТАРТ дискуссии
    без сообщения» — пользователь нажал «Отправить» с пустым полем.
    Ход без prompt: stream_group не добавляет сообщение в историю и
    запускает фазу 1 ОБЫЧНЫМ порядком (по кругу — первый в списке;
    диспетчер — модель выбирает; случайно — случайная).
    """
    updates: dict[str, object] = {
        "prompt": prompt,
        "exit": prompt.strip().lower() == EXIT_COMMAND,
        "attachments": attachments or [],
        "use_search": use_search,
        "continue_discussion": continue_discussion,
        "start_discussion": start_discussion,
    }
    if mode is not None and state.get("mode") in (None, ""):
        # Записываем mode только если он ещё не задан (первый ход сессии);
        # иначе повторный input не должен «переключить» существующий чат.
        updates["mode"] = mode
    return state.update(**updates)


@action(reads=["prompt", "history"], writes=["history", "last_response"])
def call_llm(state: State, chat_client: ChatClient) -> State:
    """Отправляет диалог в LLM и записывает обмен.

    ``chat_client`` НЕ является частью состояния — он инжектится через
    ``bind(call_llm, chat_client=...)`` в build_application. Держать
    коллабораторы вне состояния важно: состояние должно оставаться
    сериализуемым (оно персистится/трекается), а объект клиента — нет.

    ``state.get("history", [])`` вместо ``state["history"]``: защитное
    значение по умолчанию. Хотя with_state(history=[]) сеет этот ключ,
    .get() делает action устойчивым, если граф когда-нибудь переиспользуется
    с другим начальным состоянием.
    """
    history: list[dict[str, object]] = list(state.get("history", []))
    messages = build_messages(chat_client.settings, history, state["prompt"])

    # Единственный I/O во всём графе. Если он бросит исключение, LLMError
    # поднимется до CLI, которое решит, как его показать — сам action не
    # печатает и не вызывает sys.exit (разделение ответственности).
    answer = chat_client.complete(messages)
    logger.info("LLM responded (%d chars)", len(answer))

    # history + [new_turn] создаёт НОВЫЙ список вместо history.append():
    # функциональный стиль оставляет прежнее состояние нетронутым, и
    # именно это делает возможным time-travel/replay в Burr.
    return state.update(
        history=history + [{"prompt": state["prompt"], "response": answer}],
        last_response=answer,
    )


# Системный промпт классификатора: короткая инструкция «да/нет».
# Почему не «модель сама решит через tools»? Функции (function calling)
# требуют поддержки сервером инференса; этот промпт работает с любой
# моделью и стоит один дешёвый вызов.
_SEARCH_DECISION_PROMPT = (
    "Ты — классификатор. Реши, нужен ли для ответа на вопрос пользователя "
    "ПОИСК В ИНТЕРНЕТЕ. Ищи, если вопрос про: актуальные новости, текущие "
    "события, версии программ, погоду, цены, или если данные могли измениться "
    "после даты обучения модели. НЕ нужен поиск, если вопрос про общие знания, "
    "математику, код, анализ прикреплённых файлов или рассуждения. "
    'Ответь ровно одним словом: "да" или "нет".'
)


def _needs_web_search(
    chat_client: ChatClient, prompt: str, history: list[dict[str, object]]
) -> bool:
    """Классифицирует: нужен ли для этого промпта веб-поиск.

    Дешёвый вызов (max_tokens=5, без стриминга): модель отвечает одним
    словом. При любой ошибке возвращаем False (graceful: лучше ответить
    без поиска, чем уронить ход из-за классификатора).

    Почему передаём историю? В живом тесте на ходу «точно нет?» (после
    «что с погодой в Бельцах») классификатор БЕЗ контекста видит только
    «точно нет?» и отвечает «нет» — а нужен был «да» (вопрос о погоде
    продолжается). Последние 4 хода дают классификатору контекст
    разговора; обрезка до 4 ходов ограничивает стоимость вызова.
    """
    # Контекст: последние 4 хода как «user:/assistant:» строки.
    context_lines: list[str] = []
    for turn in history[-4:]:
        context_lines.append(f"Пользователь: {turn.get('prompt', '')}")
        context_lines.append(f"Ассистент: {str(turn.get('response', ''))[:200]}")
    context = "\n".join(context_lines)

    user_content = prompt
    if context:
        user_content = f"Контекст диалога:\n{context}\n\nТекущий вопрос: {prompt}"

    try:
        answer = (
            chat_client.complete(
                [
                    {"role": "system", "content": _SEARCH_DECISION_PROMPT},
                    {"role": "user", "content": user_content},
                ]
            )
            .strip()
            .lower()
        )
    except Exception:  # noqa: BLE001 - классификатор не должен ронять ход
        logger.warning("Search classifier failed; assuming no search needed", exc_info=True)
        return False
    return answer.startswith("да") or answer.startswith("yes")


@action(reads=["prompt"], writes=[])
def finish(state: State) -> State:
    """Терминальный узел, достигаемый когда пользователь просит выход.

    Зачем этот узел вообще существует, если он ничего не делает?
    Он даёт графу явное, *видимое* конечное состояние в трекере/UI
    («пользователь решил выйти» vs «запуск просто остановился»), и делает
    таблицу переходов честной: у read_prompt ровно два исхода.
    """
    logger.info("Session ended.")
    return state


@streaming_action(reads=["prompt", "history"], writes=["history", "last_response"])
def stream_llm(state: State, chat_client: ChatClient, search_provider=None) -> Generator:
    """Стриминг-версия call_llm: отдаёт токены по одному.

    Почему это streaming_action, а не обычный action?
    Обычный action исполняется целиком и возвращает один результат —
    пользователь ждал бы молча всю генерацию. streaming_action — это
    generator: каждый ``yield (result, state_update)`` мгновенно уходит
    потребителю (в вебе — в SSE-поток).

    Формат yield в Burr 0.43.0: кортеж ``(result, Optional[State])``.
    - Промежуточные: state_update=None (состояние ещё не меняется).
    - ФИНАЛЬНЫЙ yield обязан содержать state_update — именно он
      коммитит шаг в трекер/персистор. Забыть его = потерять историю.

    Почему attachments читаются из state, а не инжектятся?
    Они приходят из HTTP-запроса (загруженные файлы) и должны быть
    сериализуемы — это просто пути к файлам (строки). Клиент LLM
    остаётся вне state (bind), потому что объект клиента не сериализуется.

    Почему поиск (search_provider) тоже вне state?
    Тот же принцип: провайдер — коллаборатор (сетевой клиент), а не
    данные. Флаг «искать ли» (use_search) приходит из state как input —
    это сериализуемое булево значение, appropriate для state.

    Почему поиск НЕ роняет ход при ошибке?
    Недоступный SearXNG — не причина прерывать диалог: модель просто
    ответит без свежих данных. Ошибка логируется и показывается
    пользователю как предупреждение (event "search_error"), ход
    продолжается. Это принцип graceful degradation из AnythingLLM.
    """
    history: list[dict[str, object]] = state.get("history", [])
    attachments: list[dict[str, str]] = state.get("attachments", [])
    use_search: bool = bool(state.get("use_search", False))

    # --- Веб-поиск (если разрешён для этого хода) ---
    # use_search=True означает «разреши поиск», но НЕ «ищи всегда»:
    # решает модель по смыслу промпта. Механизм — дешёвый
    # классифицирующий вызов (да/нет) перед основным:
    #
    # Почему отдельный вызов, а не function calling?
    # Function calling (tools) требует поддержки со стороны сервера
    # инференса и модели; классификация «да/нет» одним коротким вызовом
    # работает с ЛЮБОЙ OpenAI-совместимой моделью и стоит ~50-100 токенов.
    # Это паттерн «router/classifier»: дёшево решает, стоит ли тратить
    # полный запрос на поиск.
    #
    # Результаты подмешиваются в промпт как текстовый блок: модель
    # видит сниппеты со ссылками и может цитировать источники.
    search_context = ""
    if use_search and search_provider is not None and search_provider.enabled:
        try:
            # Классификатор получает историю (последние 4 хода): без
            # контекста follow-up'ы вроде «точно нет?» не распознаются
            # как продолжающие тему поиска.
            needs_search = _needs_web_search(chat_client, state["prompt"], history)
            yield {"search_decision": {"needed": needs_search}}, None
            if needs_search:
                # search_with_content: ищем + догружаем контент топ-страниц.
                # Сниппеты SearXNG — meta-описания; реальные данные (цифры
                # погоды, цены) рендерятся НА странице. Без догрузки модель
                # жаловалась «нашлись только ссылки, а цифр нет».
                results, page_content = search_provider.search_with_content(state["prompt"])
                search_context = format_results_for_llm(results)
                if page_content:
                    search_context = f"{search_context}\n\n{page_content}"
                if results:
                    # Событие для UI: показать «найдено N результатов».
                    yield {"search": {"query": state["prompt"], "count": len(results)}}, None
        except SearchError as exc:
            # Graceful degradation: поиск упал — продолжаем без него.
            logger.warning("Search failed, continuing without results: %s", exc)
            yield {"search_error": str(exc)}, None

    # Промпт для модели: исходный текст + блок результатов поиска.
    prompt_for_llm = state["prompt"]
    if search_context:
        prompt_for_llm = f"{state['prompt']}\n\n---\n{search_context}"

    messages = build_messages(chat_client.settings, history, prompt_for_llm, attachments)

    buffer: list[str] = []
    reasoning_buffer: list[str] = []
    for kind, text in chat_client.stream_complete(messages):
        if kind == "reasoning":
            # «Размышления» модели уходят клиенту отдельно (UI показывает
            # их свёрнутым блоком), в историю НЕ сохраняются — это
            # служебный вывод, а не часть диалога.
            reasoning_buffer.append(text)
            yield {"reasoning": text}, None
        else:
            buffer.append(text)
            # Промежуточный результат: токен уходит клиенту, state не трогаем.
            yield {"token": text}, None

    full = "".join(buffer)
    logger.info(
        "LLM responded (%d chars, %d reasoning chars)", len(full), len("".join(reasoning_buffer))
    )
    # Финальный yield: полный ответ + обновление состояния.
    # ВАЖНО: вложения сохраняются ВНУТРИ хода истории (не только в
    # state["attachments"]), иначе после перезагрузки страницы /
    # восстановления сессии они исчезли бы из чата. state["attachments"]
    # при этом обнуляется — это «очередь на следующий ход».
    #
    # search_context тоже сохраняется в историю хода: на следующем ходу
    # модель «вспомнит», что уже находила в интернете по этой теме, и не
    # предложит искать заново (проблема из живого теста: «могу поискать
    # ещё раз» после уже сделанного поиска).
    history_entry: dict[str, object] = {
        "prompt": state["prompt"],
        "response": full,
        "attachments": attachments,
    }
    if search_context:
        history_entry["search_context"] = search_context
    yield (
        {"response": full},
        state.update(
            history=history + [history_entry],
            last_response=full,
            attachments=[],  # вложения «съедены» этим ходом
        ),
    )


# ---------------------------------------------------------------------------
# Групповой чат: несколько AI-собеседников (персон) ведут дискуссию.
# ---------------------------------------------------------------------------

# Системный промпт «диспетчера»: дешёвый вызов, выбирающий следующего
# говорящего. Работает только в режиме speaker_mode="dispatcher"; в
# round_robin/random диспетчер не вызывается вовсе.
_SPEAKER_DECISION_PROMPT = (
    "Ты — диспетчер группового чата. Тебе показываются последние реплики "
    "участников и список участников с их остатком сообщений. Реши, КТО "
    "должен сказать следующую реплику. Правила: 1) участники, к которым "
    "непосредственно обратились, имеют приоритет; 2) чередуй темы и "
    "говорящих, не давай одному говорить дважды подряд без причины; "
    "3) если дискуссия исчерпана (нет новых тем, никто не ждёт ответа), "
    'ответь словом "стоп". Ответь ТОЛЬКО именем участника или "стоп".'
)


def _now_iso() -> str:
    """Метка времени сообщения в ISO-формате (UTC). UI форматирует локально."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class _SafeLocalTrackingClient:
    """Фабрика трекера с обходом бага Burr 0.43.0 (parent_pointer.app_id=None).

    БАГ: ``ApplicationBuilder._init_state_from_persister`` ставит
    ``loaded_from_fork = True`` при загрузке ЛЮБОЙ сохранённой записи —
    даже когда мы не форкаем, а просто продолжаем сессию. Но
    ``fork_from_app_id`` при этом None. В ``_build_common`` из этого
    собирается ``ParentPointer(app_id=None)``, а ``LocalTrackingClient``
    валидирует его через pydantic (``PointerModel.app_id: str``) →
    ValidationError при создании НОВОЙ tracker-директории (для старых
    app_id graph.json уже существует и хук выходит раньше — поэтому
    классические сессии не страдали).

    Проявление в групповом чате: ``add_persona`` пишет запись в БД до
    первого хода → при первом ходе Burr находит её → loaded_from_fork=True
    → падение на валидации метаданных трекера.

    Почему subclass, а не патч Burr?
    Мы не форкаем — parent_pointer для нас всегда мусорный. Подмена
    только «сломанного» указателя (app_id=None → None целиком) не
    меняет поведение Burr, а чинит метаданные трекера. Альтернативы
    (fork_from_app_id=app_id) падают с «Cannot fork and save to the
    same app_id», а отказ от initialize_from сломал бы resume сессий.
    """

    @staticmethod
    def create(project: str):
        from burr.tracking.client import LocalTrackingClient

        class _Tracker(LocalTrackingClient):
            def post_application_create(self, *, parent_pointer=None, **kwargs):
                # Сломанный указатель (app_id=None) заменяем на None:
                # для нас он не несёт информации (мы не форкаем).
                if parent_pointer is not None and parent_pointer.app_id is None:
                    parent_pointer = None
                return super().post_application_create(parent_pointer=parent_pointer, **kwargs)

        return _Tracker(project=project)


def _pick_next_speaker(
    chat_client: ChatClient,
    personas: list[Persona],
    group_history: list[dict[str, object]],
    speaker_mode: str,
    already_spoken: set[str],
) -> Persona | None:
    """Выбирает следующего говорящего по режиму. None = некого выбрать.

    Три режима (переключатель в настройках группового чата):
    - ``dispatcher``: дешёвый LLM-вызов смотрит на последние реплики и
      решает, кто говорит дальше. При ошибке или непонятном ответе —
      graceful fallback на round-robin: диспетчер не должен ронять
      дискуссию. ВАЖНО: диспетчер НЕ может завершить дискуссию досрочно
      (требование пользователя: генерация идёт, пока у хотя бы одного
      собеседника счётчик > 0) — его ответ «стоп» игнорируется.
    - ``round_robin``: по кругу, пропуская тех, кто уже говорил в этом
      заходе и тех, у кого кончился счётчик.
    - ``random``: случайный выбор из активных, не говоривших подряд.

    ``already_spoken`` — имена тех, кто говорил в ТЕКУЩЕМ заходе (после
    сообщения пользователя). В фазе «каждый минимум 1 реплику» диспетчер
    и round-robin не должны выбрать уже говорившего; в фазе свободной
    дискуссии между собой это множество сбрасывается.
    """
    active = [p for p in personas if p.counter > 0 and p.name not in already_spoken]
    if not active:
        return None

    if speaker_mode == "random":
        return random.choice(active)  # noqa: S311 — не криптография

    if speaker_mode == "round_robin":
        # Простейший round-robin: первый активный в исходном порядке.
        # «Круг» обеспечивается тем, что after each реплики говорящий
        # попадает в already_spoken и исключается до следующего захода.
        return active[0]

    # speaker_mode == "dispatcher": LLM выбирает говорящего.
    names = [p.name for p in active]
    counters = {p.name: p.counter for p in active}
    recent_lines: list[str] = []
    for entry in group_history[-8:]:
        author = "Пользователь" if entry.get("author") != "persona" else str(entry.get("name"))
        recent_lines.append(f"{author}: {str(entry.get('content', ''))[:200]}")
    context = "\n".join(recent_lines)
    roster = ", ".join(f"{name} (осталось {counters[name]} реплик)" for name in names)
    try:
        answer = (
            chat_client.complete(
                [
                    {"role": "system", "content": _SPEAKER_DECISION_PROMPT},
                    {
                        "role": "user",
                        "content": (
                            f"Последние реплики:\n{context}\n\nУчастники (могут говорить): {roster}"
                        ),
                    },
                ]
            )
            .strip()
            .lower()
        )
    except Exception:  # noqa: BLE001 — диспетчер не должен ронять дискуссию
        logger.warning("Speaker dispatcher failed; falling back to round-robin", exc_info=True)
        return active[0]
    # Ответ «стоп» диспетчера БОЛЬШЕ не завершает дискуссию: генерация
    # продолжается, пока у любого собеседника счётчик > 0 (требование
    # пользователя). Имя не распознано / «стоп» — round-robin fallback.
    for persona in active:
        if persona.name.lower() in answer:
            return persona
    # Модель ответила чем-то непонятным — не теряем ход: round-robin.
    return active[0]


@streaming_action(
    reads=[
        "prompt",
        "history",
        "personas",
        "speaker_mode",
        "continue_discussion",
        "start_discussion",
        "use_search",
        "group_pause_ms",
    ],
    writes=["history", "personas"],
)
def stream_group(state: State, chat_client: ChatClient, search_provider=None) -> Generator:
    """Групповой режим: несколько персон отвечают на сообщение пользователя.

    Отличия от ``stream_llm``:
    - История — не пары «промпт/ответ», а поток сообщений с авторами
      (``{"author", "name", "content", "ts", ...}``).
    - Каждая реплика генерируется ОТДЕЛЬНЫМ вызовом с системным промптом
      конкретной персоны (``build_group_messages``), поэтому модель
      отвечает «как человек со своим характером», а не как безликий
      ассистент.
    - Счётчик каждой персоны убывает с её репликой; на нуле персона
      молчит. Дискуссия останавливается, когда все счётчики на нуле или
      достигнут кап ``group_max_messages_per_turn`` за один ход.

    Логика хода (подтверждённая пользователем):
    1. Сообщение пользователя добавляется в историю — НО только если
       ``continue_discussion`` не задан. При ``continue_discussion``
       (ход из настроек группы после «Добавить» счётчик) сообщение
       пользователя НЕ добавляется: дискуссия продолжается с того
       Speaking, чья очередь по ротации после последнего говорившего.
    2. ФАЗА 1: КАЖДЫЙ активный собеседник (counter > 0) даёт минимум 1
       реплику — порядок определяется speaker_mode. При
       ``continue_discussion`` фаза 1 пропускается (все уже говорили),
       начинается сразу фаза 2.
    3. ФАЗА 2: собеседники могут продолжать дискуссию между собой
       (диспетчер/круг/случайно), пока есть активные и не достигнут кап.
    4. Если собеседников нет — ход тихо завершается («никто не реагирует»).

    Отдельный сценарий — «старт дискуссии без сообщения»
    (``start_discussion``): пользователь нажал «Отправить» с ПУСТЫМ
    полем в групповом чате. Сообщение пользователя не добавляется.
    Два подслучая:
    - В истории ЕСТЬ реплики персон (стартовые сообщения): дискуссия
      продолжается от последнего говорившего по ротации (как
      continue_discussion) — следующий по очереди говорит, остальные
      подключаются в фазе 2.
    - В истории НЕТ реплик персон: фаза 1 запускается ОБЫЧНЫМ
      порядком — по кругу первый в списке; диспетчер выбирает
      моделью; случайно — случайная.

    Веб-поиск (``use_search`` + ``search_provider``): если кнопка 🔍
    включена, поиск выполняется ОДИН раз за ход по сообщению
    пользователя (классификатор «нужен ли поиск» как в классическом
    режиме), результаты подмешиваются каждой персоне через
    ``search_context`` в ``build_group_messages``. При continue/
    start_discussion (сообщения пользователя нет) поиск не
    выполняется — дискуссия идёт по контексту. Ошибка поиска не
    роняет ход (graceful degradation, как в stream_llm).
    """
    personas: list[Persona] = [Persona.from_dict(p) for p in state.get("personas", [])]
    speaker_mode: str = str(state.get("speaker_mode", "dispatcher"))
    max_messages: int = int(chat_client.settings.group_max_messages_per_turn)
    history: list[dict[str, object]] = list(state.get("history", []))
    attachments: list[dict[str, str]] = state.get("attachments", [])
    continue_discussion: bool = bool(state.get("continue_discussion", False))
    start_discussion: bool = bool(state.get("start_discussion", False))
    use_search: bool = bool(state.get("use_search", False))
    # Пауза между репликами (мс): «окно», чтобы встрять в разговор.
    # state.get с дефолтом — старые сессии могут не иметь ключа.
    pause_ms: int = int(state.get("group_pause_ms", chat_client.settings.group_pause_ms))
    # Флаг прерывания сбрасываем в начале каждого хода: «вмешаться»
    # можно только в текущую дискуссию, старый флаг не должен срабатывать.
    _reset_interrupt()

    # --- Веб-поиск (один раз за ход, по сообщению пользователя) ---
    # Выполняется только при ОБЫЧНОМ ходе (есть текст): при
    # continue/start_discussion сообщения пользователя нет, искать
    # не по чему. Результаты даются ВСЕМ персонам через search_context.
    search_context = ""
    if (
        use_search
        and not continue_discussion
        and not start_discussion
        and search_provider is not None
        and search_provider.enabled
    ):
        try:
            needs_search = _needs_web_search(chat_client, state["prompt"], history)
            yield {"search_decision": {"needed": needs_search}}, None
            if needs_search:
                results, page_content = search_provider.search_with_content(state["prompt"])
                search_context = format_results_for_llm(results)
                if page_content:
                    search_context = f"{search_context}\n\n{page_content}"
                if results:
                    yield {"search": {"query": state["prompt"], "count": len(results)}}, None
        except SearchError as exc:
            # Graceful degradation: поиск упал — продолжаем без него.
            logger.warning("Group search failed, continuing without results: %s", exc)
            yield {"search_error": str(exc)}, None

    # Сообщение пользователя в историю добавляется только при ОБЫЧНОМ
    # ходе (есть текст). При continue_discussion и start_discussion
    # сообщения нет — дискуссия идёт без личного хода пользователя.
    if not continue_discussion and not start_discussion:
        # Всегда — даже если персон нет: требование «сообщение
        # сохраняется, но никто не реагирует».
        user_entry: dict[str, object] = {
            "author": "user",
            "name": "Вы",
            "content": state["prompt"],
            "ts": _now_iso(),
            "attachments": attachments,
        }
        history = history + [user_entry]

    if not personas:
        # Нет собеседников — тихо завершаем ход без единой реплики.
        yield (
            {"response": ""},
            state.update(history=history, personas=[], attachments=[]),
        )
        return

    # Кого «догнал» последний: имя последнего говорившего в истории —
    # нужно для ротации при continue_discussion и start_discussion
    # (чья очередь дальше).
    last_speaker_name = _last_speaker_name(history)

    # start_discussion при наличии реплик персон в истории (стартовые
    # сообщения) ведёт себя как continue_discussion: дискуссия
    # продолжается от последнего говорившего по ротации. Без реплик
    # персон (история пуста или только сообщения пользователя) —
    # обычный порядок фазы 1.
    start_from_history = start_discussion and last_speaker_name is not None

    # 2. ФАЗА 1: каждый активный — минимум одна реплика.
    # Порядок: dispatcher выбирает, кто говорит первым; затем по кругу.
    # При continue_discussion фаза 1 ПРОПУСКАЕТСЯ: все уже говорили в
    # предыдущем ходе, продолжаем сразу со свободной дискуссии.
    # При start_discussion с историей персон — фаза 1 тоже пропускается
    # (ротация после последнего говорившего).
    spoken_this_phase: set[str] = set()
    messages_generated = 0
    phase1_order: list[Persona] = []
    if not continue_discussion and not start_from_history:
        first = _pick_next_speaker(chat_client, personas, history, speaker_mode, spoken_this_phase)
        if first is not None:
            phase1_order.append(first)
            spoken_this_phase.add(first.name)
        for persona in personas:
            if persona.counter > 0 and persona.name not in spoken_this_phase:
                phase1_order.append(persona)
                spoken_this_phase.add(persona.name)

    # Рабочая копия персон: счётчики уменьшаются по ходу дискуссии.
    working = {p.id: p for p in personas}

    # Очередь реплик: сначала фазовый порядок, затем фаза свободной
    # дискуссии (пока есть активные персоны и не достигнут кап).
    queue: list[str] = [p.id for p in phase1_order]
    # При continue_discussion (и start_discussion с историей персон)
    # фаза 1 пуста: сразу фаза 2, и ПЕРВЫМ говорит тот, чья очередь по
    # ротации после последнего говорившего.
    if continue_discussion or start_from_history:
        phase2 = False
        first_after_rotation = _next_after_last_speaker(personas, last_speaker_name)
        if first_after_rotation is not None:
            queue = [first_after_rotation.id]
    else:
        phase2 = True  # пока True — идёт фаза «каждый минимум 1 реплику»

    while messages_generated < max_messages:
        if queue:
            persona_id = queue.pop(0)
        else:
            if phase2:
                # Переход к фазе 2: все уже говорили минимум раз —
                # сбрасываем «уже говорили», чтобы персоны могли
                # отвечать друг другу.
                phase2 = False
                spoken_this_phase.clear()
            active = [p for p in working.values() if p.counter > 0]
            if not active:
                break  # все счётчики на нуле — дискуссия исчерпана
            chosen = _pick_next_speaker(
                chat_client, active, history, speaker_mode, spoken_this_phase
            )
            if chosen is None:
                # Некого выбрать при непустом active возможно только если
                # все активные уже говорили в этом заходе (spoken_this_phase
                # не сбрасывается в фазе 2). Сбрасываем и выбираем заново.
                spoken_this_phase.clear()
                chosen = _pick_next_speaker(
                    chat_client, active, history, speaker_mode, spoken_this_phase
                )
                if chosen is None:
                    break
            queue = [chosen.id]
            continue

        persona = working[persona_id]
        # Генерируем реплику персоны: системный промпт = её характер,
        # история = поток сообщений с авторами.
        # ВАЖНО: current_prompt передаётся ПУСТЫМ — сообщение пользователя
        # уже добавлено в history выше (user_entry). Повторная передача
        # state["prompt"] дублировала его в запросе модели: персона видела
        # «привет» дважды и считала их («четвёртый привет») — подтверждено
        # в живой сессии. build_group_messages при пустом current_prompt
        # не добавляет финальное сообщение.
        persona_dict = persona.to_dict()
        messages = build_group_messages(
            chat_client.settings, history, persona_dict, "", [], search_context
        )
        yield {"persona_start": {"persona_id": persona.id, "name": persona.name}}, None
        buffer: list[str] = []
        for kind, text in chat_client.stream_complete(messages):
            if kind == "reasoning":
                yield {"reasoning": text}, None
            else:
                buffer.append(text)
                yield {"persona_token": {"persona_id": persona.id, "text": text}}, None
        full = "".join(buffer)
        if not full.strip():
            # Пустой ответ — не пишем в историю, но счётчик не тратим.
            yield {"persona_done": {"persona_id": persona.id}}, None
            continue
        history = history + [
            {
                "author": "persona",
                "persona_id": persona.id,
                "name": persona.name,
                "content": full,
                "ts": _now_iso(),
            }
        ]
        # Реплика сказана: счётчик минус 1. В фазе 2 говорящий
        # исключается из «уже говоривших», пока не скажут другие.
        working[persona.id] = persona.speak()
        if not phase2:
            spoken_this_phase.add(persona.name)
        messages_generated += 1
        yield {"persona_done": {"persona_id": persona.id}}, None

        # --- Пауза между репликами («окно» для вмешательства) ---
        # Пользователь просил настраиваемую паузу между карточками:
        # пока идёт пауза, он может нажать «Вмешаться» (POST
        # /api/sessions/{id}/interrupt → request_group_interrupt) и
        # вставить своё сообщение. Пауза проверяет флаг ЕЖЕСЕКУНДНО:
        # вмешательство прерывает дискуссию почти мгновенно, а не
        # ждёт конца паузы.
        if pause_ms > 0 and messages_generated < max_messages:
            deadline = time.monotonic() + pause_ms / 1000.0
            while time.monotonic() < deadline:
                if _interrupt_event.is_set():
                    break
                time.sleep(0.1)
            if _interrupt_event.is_set():
                # Пользователь вмешался: завершаем дискуссию досрочно.
                # Финальный yield ниже закоммитит историю и счётчики —
                # всё сказанное до вмешательства сохранено.
                logger.info("Group turn interrupted by user after %d messages", messages_generated)
                break

    logger.info(
        "Group turn done: %d persona messages, %d in history",
        messages_generated,
        len(history),
    )
    # Финальный yield: коммитим историю и НОВЫЕ счётчики персон.
    # Флаги continue_discussion/start_discussion сбрасываем: живут ровно
    # один ход.
    yield (
        {"response": ""},
        state.update(
            history=history,
            personas=[p.to_dict() for p in working.values()],
            attachments=[],
            continue_discussion=False,
            start_discussion=False,
        ),
    )


def _last_speaker_name(history: list[dict[str, object]]) -> str | None:
    """Имя последнего говорившего в истории (для ротации при продолжении).

    Ищем с конца: первое сообщение с author="persona" — его имя и есть
    «чей ход был последним». Если в истории нет реплик персон (например,
    сессия только создана) — None.
    """
    for entry in reversed(history):
        if entry.get("author") == "persona":
            return str(entry.get("name", ""))
    return None


def _next_after_last_speaker(
    personas: list[Persona], last_speaker_name: str | None
) -> Persona | None:
    """Следующий по ротации после ``last_speaker_name`` (счётчик > 0).

    Порядок — исходный порядок списка персон (порядок добавления).
    Если последний говоривший не найден в списке (например, его удалили)
    или это первая персона — берём первую активную. Если все на нуле —
    None (дискуссию Продолжать нечего).
    """
    active = [p for p in personas if p.counter > 0]
    if not active:
        return None
    if last_speaker_name is None:
        return active[0]
    for index, persona in enumerate(personas):
        if persona.name == last_speaker_name:
            # Ищем следующую активную ПОСЛЕ индекса последнего.
            for candidate in personas[index + 1 :]:
                if candidate.counter > 0:
                    return candidate
            # После последнего никто активен — по кругу к первым.
            for candidate in personas:
                if candidate.counter > 0:
                    return candidate
            return None
    # Последний говоривший не найден в списке — первая активная.
    return active[0]


def build_application(
    settings: Settings,
    chat_client: ChatClient,
) -> Application:
    """Строит граф Burr-приложения (CLI-режим: без персистора).

    Почему фабрика-функция, принимающая зависимости?
    - Тестируемость: передайте поддельный ChatClient и проверяйте изменения
      состояния без какой-либо сети.
    - Единственное место построения: форма графа определена ровно в одном
      месте, поэтому она не может «разъехаться» между точками входа.

    Граф:

        read_prompt --(exit)--------> finish
             |
             +--(default)--> call_llm --+--> read_prompt  (цикл)
    """
    return (
        ApplicationBuilder()
        # bind() инжектит chat_client в call_llm на этапе построения графа.
        .with_actions(read_prompt, bind(call_llm, chat_client=chat_client), finish)
        .with_transitions(
            # Порядок имеет значение: условия проверяются сверху вниз,
            # первое истинное побеждает. "exit" должен проверяться ДО
            # default, иначе default всегда побеждал бы.
            ("read_prompt", "finish", expr("exit")),
            # default = безусловный запасной вариант: берётся, когда ни
            # одно предыдущее условие не сработало.
            ("read_prompt", "call_llm", default),
            # Безусловный возврат к началу цикла. Без этого перехода
            # граф остановился бы после call_llm (Burr предупреждает,
            # когда ни один переход не подошёл).
            ("call_llm", "read_prompt"),
        )
        # Начальное состояние. history=[] потому что диалог начинается
        # пустым.
        .with_state(history=[])
        # Куда запускается каждый run.
        .with_entrypoint("read_prompt")
        # Трекер "local" пишет в ~/.burr/<project>; запускать просмотр
        # командой `burr ui`. Имя проекта настраивается через env.
        .with_tracker("local", project=settings.tracker_project)
        .build()
    )


def build_streaming_application(
    settings: Settings,
    chat_client: ChatClient,
    persister,
    app_id: str,
    search_provider=None,
) -> Application:
    """Строит граф для веб-режима: стриминг + персистентная сессия.

    Отличия от CLI-версии:
    1. Вместо call_llm — stream_llm (streaming_action): токены уходят
       клиенту по мере генерации.
    2. Вместо with_state(history=[]) — initialize_from(persister, ...):
       состояние подгружается из SQLite по app_id. Это ВАЖНО:
       initialize_from и with_state/with_entrypoint взаимно
       исключают (ValueError), поэтому entrypoint задаётся через
       default_entrypoint.
    3. with_state_persister(persister, on_every="step") — после каждого
       шага состояние сохраняется в БД. Персистор обязан быть уже
       инициализирован (initialize()), иначе RuntimeError.
    4. search_provider инжектится в stream_llm через bind — тот же
       паттерн DI, что и у chat_client (коллаборатор вне state).

    Почему app_id = идентификатор сессии?
    В Burr app_id — это идентификатор прогона. Мы один-к-одному
    сопоставляем «прогон» и «чат-сессию»: история сессии = состояние
    прогона, resume = продолжение диалога.
    """
    return (
        ApplicationBuilder()
        .with_actions(
            read_prompt,
            bind(stream_llm, chat_client=chat_client, search_provider=search_provider),
            bind(stream_group, chat_client=chat_client, search_provider=search_provider),
            finish,
        )
        .with_transitions(
            ("read_prompt", "finish", expr("exit")),
            # Групповой режим: если в state mode == "group" — идём в
            # stream_group (несколько персон). Условие проверяется ДО
            # default, иначе классический stream_llm побеждал бы всегда.
            ("read_prompt", "stream_group", expr("mode == 'group'")),
            ("read_prompt", "stream_llm", default),
            ("stream_llm", "read_prompt"),
            ("stream_group", "read_prompt"),
        )
        .initialize_from(
            persister,
            # resume_at_next_action=True: если сессия была прервана на
            # середине шага (status="failed"), шаг повторится; если
            # завершён — продолжим со следующего действия.
            resume_at_next_action=True,
            # Если сессии в БД ещё нет (новая) — стартуем с этого
            # состояния и точки входа. mode/personas/speaker_mode —
            # ключи группового режима; classic-сессия их просто не использует.
            default_state={
                "history": [],
                "attachments": [],
                "mode": "classic",
                "personas": [],
                "speaker_mode": "dispatcher",
            },
            default_entrypoint="read_prompt",
        )
        .with_state_persister(persister, on_every="step")
        .with_identifiers(app_id=app_id, partition_key=settings.tracker_project)
        # Трекер создаём через безопасную фабрику: обход бага Burr 0.43.0
        # (loaded_from_fork=True при resume → ParentPointer(app_id=None)
        # → ValidationError в LocalTrackingClient). См. докстринг класса.
        # cast: _Tracker — подкласс LocalTrackingClient; type checker не
        # видит совместимости из-за Optional-параметров хука, но runtime
        # вызов полностью совместим (сигнатура post_application_create
        # сохранена, меняем только значение сломанного аргумента).
        .with_tracker(
            cast("TrackingClient", _SafeLocalTrackingClient.create(settings.tracker_project))
        )
        .build()
    )
