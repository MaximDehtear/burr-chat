# Документация Apache Burr (локальная, оффлайн)

Проверено на **`apache-burr==0.43.0`** в venv этого проекта (`c:\projects\burr\.venv`, Python 3.10.11).
Структура и перечень возможностей взяты из официальной документации; конкретные утверждения проверены запуском кода и чтением исходников установленного пакета. Отчёт о происхождении каждого утверждения — в [21-provenance.md](21-provenance.md).

Проверочный набор: `docs/verify.py` — **17 проверок**, все проходят. Примеры `examples/01..07` выполнены.

> ⚠️ Это не копия официальной документации. Здесь зафиксировано **фактическое поведение установленного пакета**.
> Различия с официальной документацией вынесены в [19-gotchas.md](19-gotchas.md) — там есть примеры из доков, которые в 0.43.0 **не работают**.

---

## Структура

| Файл | О чём |
|---|---|
| [00-setup.md](00-setup.md) | Установка, venv, extras, что реально доступно оффлайн |
| [01-mental-model.md](01-mental-model.md) | Ментальная модель: State / Action / Transition / Application |
| [02-actions.md](02-actions.md) | Действия: функциональные, классовые, inputs, bind, tags, специальные |
| [03-state.md](03-state.md) | Неизменяемый State, операции, StateDelta |
| [04-execution.md](04-execution.md) | step / iterate / run / stream_*, halt_before / halt_after |
| [05-transitions.md](05-transitions.md) | Условия: when, expr, safe_expr, default, lmda, операторы |
| [06-human-in-the-loop.md](06-human-in-the-loop.md) | Пауза на человеке, inputs, цикл |
| [07-persistence.md](07-persistence.md) | Персистенты, initialize_from, fork, resume |
| [08-serde.md](08-serde.md) | Сериализация/десериализация |
| [09-typing.md](09-typing.md) | Типизация состояния (pydantic) |
| [10-streaming.md](10-streaming.md) | Стриминговые действия |
| [11-hooks.md](11-hooks.md) | Lifecycle-адаптеры (хуки) |
| [12-visibility.md](12-visibility.md) | Spans, трассировка, OpenTelemetry |
| [13-parallelism.md](13-parallelism.md) | MapStates / MapActions / RunnableGraph / executor |
| [14-recursion.md](14-recursion.md) | Вложенные приложения |
| [15-sync-async.md](15-sync-async.md) | Sync vs async |
| [16-tracking-ui-cli.md](16-tracking-ui-cli.md) | Трекер, UI, CLI |
| [17-testing.md](17-testing.md) | Тест-кейсы, pytest |
| [18-integrations.md](18-integrations.md) | Экосистема |
| [19-gotchas.md](19-gotchas.md) | Подтверждённые отличия от официальной документации |
| [20-cheatsheet.md](20-cheatsheet.md) | Быстрая справка |
| [21-provenance.md](21-provenance.md) | Что откуда: проверено запуском / прочитано из исходников / взято из веба |

## Примеры (все запускались)

| Файл | Что демонстрирует |
|---|---|
| `examples/01_basic_app.py` | step/run, halt_before/halt_after, цикл с inputs |
| `examples/02_human_in_the_loop.py` | несколько точек handoff, tags |
| `examples/03_persistence.py` | SQLite, resume, fork |
| `examples/04_streaming_and_hooks.py` | стриминг + хуки |
| `examples/05_async_app.py` | abuild/arun/aiterate/astream_result |
| `examples/06_parallelism.py` | MapStates, MapActions, RunnableGraph, recursion |
| `examples/07_tracker.py` | структура файлов трекера |

Запуск:

```powershell
& c:\projects\burr\.venv\Scripts\Activate.ps1
python examples\01_basic_app.py
python docs\verify.py          # прогоняет все проверки
```

## Ссылки на официальную документацию

- Главная: <https://burr.apache.org/docs/>
- Concepts: <https://burr.apache.org/docs/concepts/>
- API reference: <https://burr.apache.org/docs/reference/>
- UI: <https://burr.apache.org/docs/ui/>
- Cookbook/примеры: <https://burr.apache.org/docs/examples/>
- Ecosystem: <https://burr.apache.org/docs/ecosystem/>
- GitHub: <https://github.com/apache/burr>
- Discord: <https://discord.gg/6Zy2DwP4f3>

Конкретные разделы:

| Тема | URL |
|---|---|
| Установка / extras | <https://burr.apache.org/docs/getting_started/install/> |
| Quickstart | <https://burr.apache.org/docs/getting_started/simple-example/> |
| Cheat sheet | <https://burr.apache.org/docs/concepts/overview/> |
| Actions | <https://burr.apache.org/docs/concepts/actions/> |
| State | <https://burr.apache.org/docs/concepts/state/> |
| Applications | <https://burr.apache.org/docs/concepts/state-machine/> |
| Human in the loop | <https://burr.apache.org/docs/concepts/human-in-the-loop/> |
| Transitions | <https://burr.apache.org/docs/concepts/transitions/> |
| Tracking | <https://burr.apache.org/docs/concepts/tracking/> |
| S3 tracking | <https://burr.apache.org/docs/concepts/s3-tracking-aws/> |
| Persistence | <https://burr.apache.org/docs/concepts/state-persistence/> |
| Serde | <https://burr.apache.org/docs/concepts/serde/> |
| Streaming | <https://burr.apache.org/docs/concepts/streaming-actions/> |
| Typing | <https://burr.apache.org/docs/concepts/state-typing/> |
| Hooks | <https://burr.apache.org/docs/concepts/hooks/> |
| Visibility | <https://burr.apache.org/docs/concepts/additional-visibility/> |
| Parallelism | <https://burr.apache.org/docs/concepts/parallelism/> |
| Recursion | <https://burr.apache.org/docs/concepts/recursion/> |
| Sync/Async | <https://burr.apache.org/docs/concepts/sync-vs-async/> |
| Planned capabilities | <https://burr.apache.org/docs/concepts/planned-capabilities/> |
| Test cases | <https://burr.apache.org/docs/examples/guardrails/creating_tests/> |
| Lifecycle reference | <https://burr.apache.org/docs/reference/lifecycle/> |
| Persister reference | <https://burr.apache.org/docs/reference/persister/> |
