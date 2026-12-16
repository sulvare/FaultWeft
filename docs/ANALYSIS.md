# Анализ трасс: текущие возможности

## Реализованные правила

Анализатор проверяет только события трассы и явно заданные вызывающей стороной структурные правила. Он не определяет, правдив ли ответ агента, правильно ли инструмент выполнил реальную операцию или достигнута ли цель запуска. Текст в `agent_message` и текстовые поля `run_finished` не оцениваются по смыслу. Для проверки фактической истинности нужен проверяемый эталон; текущий API такого входа не принимает.

Правило `explicit-error-event` версии 1 создаёт отдельный вывод для каждого события, записанного с типом `error`. Оно не читает `payload` и ссылается на событие через его ID и номер шага. Вывод подтверждает наличие такого маркера в трассе, но сам по себе не проверяет причину или последствия ошибки.

Правило `failed-tool-result` версии 1 проверяет только поле верхнего уровня `payload.status` у события `tool_result`. Значения `error`, `failed` и `failure` (без учёта регистра и внешних пробелов) создают вывод о записанной метке статуса. Анализатор не проверяет, действительно ли операция завершилась неудачей. Поле `success`, вложенные статусы и произвольный текст не интерпретируются.

Правило `missing-tool-result` версии 1 работает только после `run_finished`. Оно проверяет `tool_call`, у которого есть уникальный `correlation_id`; соответствующий `tool_result` должен иметь то же значение и идти после вызова, но до `run_finished`. Вывод имеет уровень `warning` и ссылается на вызов и завершение запуска. Вызовы без correlation ID и вызовы с повторяющимся ID пропускаются, чтобы не делать вывод по неполным связям.

Правило `tool-result-without-call` версии 1 отмечает `tool_result`, если у него нет `correlation_id`, нет соответствующего вызова, ID соответствует нескольким вызовам или результат записан раньше единственного связанного вызова. Оно не сравнивает имена инструментов и не оценивает содержимое результата.

Правила `event-after-run-finished` и `duplicate-run-finished` версии 1 отмечают события, расположенные после первого `run_finished`, включая повторный terminal event. Они не требуют `run_finished` в частичной трассе и не проверяют наличие `run_started`.

Правило `repeated-failed-tool-call` версии 1 сравнивает верхнеуровневые `name` и объект `arguments` у вызовов. Оно учитывает попытку только при уникальном `correlation_id` и следующем за вызовом `tool_result` с записанной меткой `error`, `failed` или `failure`. Две или больше одинаковые попытки с такими метками создают один вывод `warning`; в качестве доказательства приводятся первые две пары вызов/результат. Аргументы сравниваются в памяти в канонической JSON-форме и не попадают в вывод. Это правило сообщает о совпадении событий и меток в трассе, а не устанавливает фактическую неудачу инструмента.

Правило `declared-tool-sequence` версии 1 работает только с переданным пользователем `ToolSequenceInvariant`. Оно сравнивает точный порядок верхнеуровневых `payload.name` у всех `tool_call` с ожидаемым списком в завершённом запуске. Неожиданный вызов указывается как доказательство; если ожидаемого вызова не хватает, доказательством служит событие `run_finished`. Без объявленного правила этот анализ не запускается.

Правило `unknown-tool` версии 1 работает только с явно заданным `KnownToolsInvariant` или параметром CLI `--known-tools TOOL ...`. Оно проверяет каждый `tool_call` и сравнивает строковое верхнеуровневое `payload.name` с allowlist точным регистрозависимым сравнением; `run_finished` не требуется. Для каждого имени вне списка создаётся finding уровня `warning`. Имя инструмента не попадает в finding. Пустой allowlist недопустим. Без allowlist анализатор не предполагает, что знает все инструменты; отсутствующие, пустые и нестроковые имена, а также `tool_result` пропускаются.

Для `ToolSequenceInvariant` пустой `expected_tools` означает, что завершённый запуск не должен содержать вызовов инструментов; любой такой вызов создаёт finding. Это правило по-прежнему проверяет полный порядок только после `run_finished`.

Правило `declared-tool-precedence` версии 1 работает с `ToolPrecedenceInvariant` или параметром CLI `--tool-before TOOL_A:TOOL_B`. Только для завершённого запуска оно проверяет, что перед каждым вызовом `TOOL_B` был более ранний вызов `TOOL_A`. Для каждого нарушения приводится само событие `TOOL_B`; отсутствие вызовов `TOOL_B` не создаёт вывод. Правило сравнивает имена инструментов, но не проверяет результат или успешность вызова `TOOL_A`.

Правило `tool-result-before-tool` версии 1 работает с `ToolResultBeforeToolInvariant` или параметром CLI `--tool-result-before TOOL_A:TOOL_B`. Только в завершённом запуске каждый вызов `TOOL_B` должен иметь перед собой вызов `TOOL_A` и связанное с ним через `correlation_id` событие `tool_result`, которое строго предшествует `TOOL_B`. Если несколько вызовов `TOOL_A` используют один `correlation_id`, связь неоднозначна и не засчитывается. Для уникального вызова достаточно хотя бы одного результата с тем же ID между вызовом `TOOL_A` и `TOOL_B`; результат с `status=failed` тоже подтверждает лишь факт записи, а не успешность `TOOL_A`. Нарушение создаёт `warning` с доказательством только на событие `TOOL_B`; содержимое `payload` не выводится.

Правило `tool-result-status-before-tool` версии 1 работает с `ToolResultStatusBeforeToolInvariant` или параметром CLI `--tool-result-status-before TOOL_A:STATUS:TOOL_B`. В завершённом запуске каждый вызов `TOOL_B` должен иметь перед собой уникальный вызов `TOOL_A` и связанный с ним `tool_result` между этими вызовами. У результата сравнивается только верхнеуровневая строка `payload.status`: пробелы по краям убираются, регистр игнорируется. Это проверяет записанную метку, но не доказывает, что она означает успешное действие. Нарушение создаёт вывод уровня `warning`; значения payload в отчёт не копируются.

Правило `required-tool-arguments` версии 1 работает с `ToolArgumentsInvariant` или параметром CLI `--require-argument TOOL:ARG`. Оно проверяет наличие перечисленных имён только среди верхнеуровневых ключей `payload.arguments` у вызова указанного инструмента. Значения, типы и вложенные поля не проверяются; ни имена отсутствующих ключей, ни значения не включаются в вывод.

Правило `tool-argument-types` версии 1 работает с `ToolArgumentTypesInvariant` или параметром CLI `--argument-type TOOL:ARG:TYPE`. Поддерживаются JSON-типы `string`, `number`, `integer`, `boolean`, `object`, `array` и `null`. Отсутствующий аргумент тоже считается нарушением. Тип `integer` не принимает логическое значение, хотя в Python `bool` является разновидностью `int`. Правило проверяет только верхний уровень: диапазоны чисел и вложенные поля не проверяются; значения и имена аргументов не попадают в вывод.

Правило `tool-argument-values` версии 1 работает с `ToolArgumentValuesInvariant` или повторяемым параметром CLI `--argument-value TOOL:ARG:VALUE`. Оно сравнивает строки точно, с учётом регистра и пробелов, только среди верхнеуровневых `payload.arguments` у вызовов указанного инструмента. Каждое настроенное поле должно содержать одну из разрешённых строк; для одного аргумента можно перечислить несколько значений, повторив параметр. Отсутствующий аргумент, значение другого типа или строка вне списка создаёт вывод уровня `error`. В полях `summary` и `evidence` не указываются имя аргумента и его значение.

Правило `tool-argument-ranges` версии 1 работает с `ToolArgumentRangesInvariant` или параметром CLI `--argument-range TOOL:ARG:MIN:MAX`. Оно проверяет только верхнеуровневые числовые значения аргументов указанного инструмента. Нижняя и верхняя границы включаются; пустой `MIN` или `MAX` означает открытую границу: `search:page::5` задаёт только максимум, а `search:page:1:` — только минимум. Отсутствующее или нечисловое значение, `bool` либо число за пределами диапазона создаёт вывод уровня `error`. Результат анализа не показывает имя аргумента, фактическое значение или границы.

Проверки аргументов действуют только на найденные вызовы указанного инструмента и не требуют, чтобы такой вызов присутствовал в трассе. Отсутствующий, `null` или не объектный `payload.arguments` обрабатывается как пустой объект: заданные требования создают finding, а фактическое значение не выводится.

Каждый результат анализа содержит стабильный ID, категорию, уровень `severity` (`error` или `warning`), краткое объяснение, название правила, отметку о детерминированности и ограничение вывода. Уровень `severity=error` обозначает уровень конкретного правила или настроенного ограничения, а не вердикт о фактической истинности ответа агента. Значение `confidence=high` означает, что поля трассы явно удовлетворяют условиям срабатывания правила; `confidence=medium` используется, если остаётся ограничение в связях или интерпретации событий. Уверенность описывает срабатывание правила по данным трассы, но не доказывает первопричину, реальную успешность операции или провал всей задачи.

## Команды CLI

Перед запуском CLI установи пакет по [Quick Start](../README.md#quick-start) и выполняй команды из корня проекта. Команды используют только синтетические файлы в `examples/`.

```bash
python -m faultweft analyze examples/error_trace.jsonl
python -m faultweft analyze examples/tool_failure_trace.json
python -m faultweft analyze examples/missing_tool_result_trace.json
python -m faultweft analyze examples/retry_loop_trace.json
python -m faultweft analyze examples/sample_trace.jsonl --expected-tools search
python -m faultweft analyze examples/sample_trace.jsonl --known-tools search summarize
python -m faultweft analyze examples/sample_trace.jsonl --tool-before fetch:search
python -m faultweft analyze examples/sample_trace.jsonl --tool-result-before fetch:search
python -m faultweft analyze examples/sample_trace.jsonl --tool-result-status-before fetch:ok:search
python -m faultweft analyze examples/sample_trace.jsonl --argument-value "search:query:FaultWeft demo" --argument-value search:query:FaultWeft-demo
python -m faultweft analyze examples/missing_argument_trace.json --argument-range search:page:1:5
python -m faultweft analyze examples/missing_argument_trace.json --require-argument search:query
python -m faultweft analyze examples/missing_argument_trace.json --argument-type search:query:string
python -m faultweft report examples/error_trace.jsonl
python -m faultweft report examples/error_trace.jsonl --format json
python -m faultweft inspect examples/sample_trace.jsonl --format json
python -m faultweft validate examples/sample_trace.jsonl --format json
```

`inspect` включает ID трассы и запуска, версию схемы, число событий, временной диапазон, частоты видов событий, число вызовов и результатов инструментов, итог валидации и безопасный список структурных полей событий. Payload не выводится. `report` собирает сводку трассы и findings с категорией, severity, доказательствами, версией правила, ограничениями и советом по воспроизведению. Отчёт ограничен 1 MiB; если лимит достигнут, JSON содержит `truncated: true` и полное `finding_count`.

Передавай `--format json`, чтобы получить JSON. Ошибки и findings имеют стабильные поля `code`, `path`, `line`, `severity` и `message`; например, пропущенный связанный результат инструмента использует `SEQUENCE.MISSING_TOOL_RESULT`. Для JSONL `line` указывает исходную физическую строку; у JSON-трассы её номер не сохраняется и остаётся `null`, а `path` всё равно указывает на событие. Ошибки не включают исходный текст исключения или путь к файлу. Коды завершения: `0` — успех, `2` — некорректная трасса, `3` — файл или ошибка ввода-вывода, `4` — неподдерживаемая версия схемы, `64` — неверные аргументы CLI. Найденные findings сами по себе не дают ненулевой код: команда успешно завершает анализ, если смогла обработать трассу.

Флаг `--known-tools` доступен для `analyze` и `report`; для `preview-test` он создаёт шаблон проверки `unknown-tool`. Список задаётся вызывающей стороной и применяется только к текущему вызову CLI.

`run-test TEST.py --trusted-root DIR` — отдельный цикл исполнения доверенного теста: CLI заранее проверяет и показывает канонический путь, затем требует интерактивное подтверждение `run`. Команда возвращает structured status; коды завершения: `0` — прошёл, `1` — тест упал или превысил timeout, `3` — недоступен runner или путь некорректен, `64` — неверный параметр или отсутствует TTY. Вывод ограничивается при потоковом чтении и очищается по известным шаблонам секретов, но очистка не гарантирует обнаружение всех секретов. Runner не является песочницей.

## Примеры Python API

Установи пакет и запускай код из корня проекта, как описано в [Quick Start](../README.md#quick-start). Перед примерами один раз загрузи синтетическую трассу:

```python
from faultweft import read_trace_file

trace = read_trace_file("examples/sample_trace.jsonl")
```

Примеры ниже используют эту переменную `trace`.

В Python API последовательность задаётся явно:

```python
from faultweft import ToolSequenceInvariant, analyze_trace

findings = analyze_trace(
    trace,
    invariants=(ToolSequenceInvariant("search-flow", ("search", "summarize")),),
)
```

Чтобы явно проверить имена инструментов по allowlist:

```python
from faultweft import KnownToolsInvariant, analyze_trace

findings = analyze_trace(
    trace,
    invariants=(KnownToolsInvariant("project-tools", frozenset({"search", "summarize"})),),
)
```

Чтобы потребовать результат предшествующего вызова с заданной меткой статуса:

```python
from faultweft import ToolResultStatusBeforeToolInvariant, analyze_trace

findings = analyze_trace(
    trace,
    invariants=(
        ToolResultStatusBeforeToolInvariant("fetch-ok-before-search", "fetch", "search", "ok"),
    ),
)
```

Порядок двух вызовов можно задать отдельно:

```python
from faultweft import ToolPrecedenceInvariant, analyze_trace

findings = analyze_trace(
    trace,
    invariants=(ToolPrecedenceInvariant("fetch-before-search", "fetch", "search"),),
)
```

Чтобы требовать результат предшествующего вызова, укажи отдельный инвариант:

```python
from faultweft import ToolResultBeforeToolInvariant, analyze_trace

findings = analyze_trace(
    trace,
    invariants=(ToolResultBeforeToolInvariant("fetch-result-before-search", "fetch", "search"),),
)
```

Обязательные имена аргументов задаются отдельно:

```python
from faultweft import ToolArgumentsInvariant, analyze_trace

findings = analyze_trace(
    trace,
    invariants=(ToolArgumentsInvariant("search-query", "search", frozenset({"query"})),),
)
```

Типы верхнеуровневых аргументов можно проверить отдельно:

```python
from faultweft import ToolArgumentTypesInvariant, analyze_trace

findings = analyze_trace(
    trace,
    invariants=(ToolArgumentTypesInvariant("search-query-text", "search", {"query": "string"}),),
)
```

Разрешённые строковые значения задаются как множество для каждого аргумента:

```python
from faultweft import ToolArgumentValuesInvariant, analyze_trace

findings = analyze_trace(
    trace,
    invariants=(
        ToolArgumentValuesInvariant(
            "search-query-options",
            "search",
            {"query": frozenset({"FaultWeft demo", "FaultWeft-demo"})},
        ),
    ),
)
```

Включительный диапазон числового аргумента задаётся парой `(MIN, MAX)`; `None` означает открытую границу:

```python
from faultweft import ToolArgumentRangesInvariant, analyze_trace

findings = analyze_trace(
    trace,
    invariants=(
        ToolArgumentRangesInvariant("page-range", "search", argument_ranges={"page": (1, 5)}),
    ),
)
```

При корректных параметрах команда завершает анализ с кодом `0`, если трасса имеет допустимый формат, независимо от числа найденных выводов. Ошибки формата трассы возвращают код `2`, ошибки чтения — `3`, а неверные параметры CLI — `64`.

## Пока не поддерживается

- Проверка последовательности сравнивает только имена инструментов.
- `declared-tool-precedence` подтверждает только наличие более раннего вызова инструмента-предшественника в завершённом запуске; результат и успешность не проверяются.
- `tool-result-before-tool` требует связь `tool_call`/`tool_result` по `correlation_id`, но считает и неуспешный результат фактом записи.
- `tool-result-status-before-tool` сравнивает только настроенную строковую метку статуса и не доказывает успешность операции.
- Типы, разрешённые строковые значения и числовые диапазоны аргументов проверяются только при явно заданных правилах и только на верхнем уровне.
- Не проверяются другие условия между шагами, смысловая близость вызовов, изменение аргументов и бесконечность цикла повторов. Правило повторов само по себе не доказывает бесконечный цикл.
- В трассах версии 1 нет `correlation_id`, поэтому правила, которым нужна связь событий, не срабатывают.
- Отсутствие вывода не означает, что запуск успешен. Правила не проверяют фактическую правильность ответа агента и не определяют первопричину.
