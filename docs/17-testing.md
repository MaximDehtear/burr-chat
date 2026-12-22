# 17. Testing

Официальная документация: <https://burr.apache.org/docs/examples/guardrails/creating_tests/>

## `burr.testing`

Экспортируется: `load_test_cases(file_name)`, `pytest_generate_tests(metafunc)`.

```python
import pytest
from burr.core import state
from burr.testing import pytest_generate_tests  # noqa: F401

@pytest.mark.file_name("test-case.json")
def test_my_action(input_state, expected_state):
    input_state = state.State.deserialize(input_state)
    expected_state = state.State.deserialize(expected_state)
    _, output_state = my_action(input_state)
    assert output_state == expected_state
```

Как работает: для каждой тест-функции с аргументами `input_state` и `expected_state` pytest параметризует её содержимым JSON-файла, указанного маркером `file_name`.

Формат JSON-файла (список тест-кейсов):

```json
[
  {
    "action": "my_action",
    "name": "case-1",
    "input_state": {...},
    "expected_state": {...}
  }
]
```

`load_test_cases` возвращает `(test_cases, test_ids)`, где `test_ids = f"{action}-{name}"`. Служебные `__`-ключи из state вырезаются.

## Генерация тест-кейсов из реального прогона

1. Включи tracker или persister.
2. Найди в UI project / partition key / app id / sequence id интересующего шага.
3. Запусти:

```powershell
burr-test-case create --project-name NAME --partition-key KEY --app-id ID --sequence-id N --target-file-name /tmp/test-case.json
```

Опции: `--serde-module` (модуль с кастомной сериализацией — импортируется, чтобы регистрации сработали), `--action-name` (переопределить имя действия — полезно, когда результат одного действия используется как input другого).

⚠️ Если действие завершилось с ошибкой, state для sequence_id — это state **до** действия.

## pytest

В этом venv pytest **не установлен**:

```powershell
pip install "apache-burr[tests]"
```

## Замечание про GenAI

Точное равенство для LLM-вывода обычно не работает. Используй fuzzy-проверки (наличие слов/фраз) или LLM-as-judge. Burr не навязывает способ оценки — он даёт state snapshots, на которых строится тест.

## Ссылки

- <https://burr.apache.org/docs/examples/guardrails/creating_tests/>
- pytest-пример: <https://github.com/apache/burr/tree/main/examples/pytest>
- пример тест-кейсов: <https://github.com/apache/burr/tree/main/examples/test-case-creation>
