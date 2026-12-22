# Разработка

Требуется Python 3.11 или новее. Основной код использует стандартную библиотеку.

Перед изменениями сверяй ближайшую задачу с [DEVELOPMENT_ROADMAP.md](../DEVELOPMENT_ROADMAP.md). После завершённого этапа обновляй [PROGRESS.md](../PROGRESS.md) фактическими результатами. Архитектура ведётся только в корневом [ARCHITECTURE.md](../ARCHITECTURE.md).

## Установка для разработки

```bash
python -m venv .venv
```

Активируй окружение в используемой оболочке.

**Windows PowerShell:**

```powershell
.\.venv\Scripts\Activate.ps1
```

**macOS или Linux:**

```bash
source .venv/bin/activate
```

Установи инструменты разработки и необязательный адаптер LangChain, тесты которого запускаются в CI:

```bash
python -m pip install -e ".[dev,langchain]"
```

## Проверки

```bash
ruff check .
ruff format --check src tests examples
mypy src
python -m pytest
```

CI устанавливает тестовые и необязательные зависимости LangChain и выполняет проверки на Python 3.11 и 3.12 в Ubuntu: Ruff, форматирование кода и примеров анализа, mypy и тесты. В необязательный набор входит `langchain` для теста настоящего `create_agent` без провайдера модели; используется только детерминированная локальная заглушка. Отдельная job запускает CLI-тесты и JSON-команды на Windows и macOS под Python 3.11. Затем основная job собирает wheel в отдельной среде, устанавливает его, проверяет команду `faultweft` и SPDX-метаданные лицензии. Для разработки только ядра достаточно `python -m pip install -e ".[dev]"`; тесты адаптера будут пропущены, если LangChain не установлен. Ruff проверяет стиль и форматирование; mypy проверяет аннотации типов.

Полезные ручные проверки примеров:

```bash
python -m faultweft validate examples/sample_trace.jsonl
python -m faultweft inspect examples/sample_trace.jsonl
python -m faultweft sanitize examples/sample_trace.jsonl --output sample_trace.clean.jsonl
python -m faultweft cleanup-traces ./traces --older-than-days 30
# После проверки списка кандидатов добавь --apply для удаления.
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
```

Тесты не должны требовать сети или реального ключа модели. JSON/JSONL-примеры должны быть синтетическими. Для трасс проверяй чтение старых версий, потоковую обработку JSONL, точность ошибок строк/байтов и поведение при превышении лимитов.

## Локальная политика хранения

FaultWeft не удаляет трассы автоматически и не задаёт скрытый срок хранения. API `cleanup_expired_trace_files(directory, policy=RetentionPolicy(max_age=...), dry_run=True)` и команда `cleanup-traces DIRECTORY --older-than-days N` работают только в одной выбранной папке без обхода вложенных каталогов. По умолчанию команда показывает просроченные `.json`, `.jsonl` и временные файлы FaultWeft; для удаления нужен явный `--apply`. Символические ссылки, junction и специальные файлы пропускаются. Удаление — обычное удаление записи каталога, а не криптографическое стирание; копии могут сохраниться в резервных системах или на носителе.

## Запись трасс из Python

`TraceRecorder(run_id)` собирает события в памяти. `record(kind, payload, ...)` принимает `correlation_id`, `source`, `parent_event_id`, `duration_ms` и `status`; `snapshot()` возвращает текущую непустую трассу, а `finish()` добавляет `run_finished` и возвращает завершённую трассу. Запись без `finish()` остаётся частичной.

`TraceSession(run_id, output_path)` объединяет запись и управление одним запуском в файл JSONL. При создании он добавляет `run_started`; `record()` сохраняет события с временными метками и связями; `finish()` добавляет `run_finished` и публикует файл. У `record()` те же дополнительные поля, что и у `TraceRecorder`. Можно использовать `with TraceSession(...) as session:`: обычный выход завершает запуск, выход из-за исключения сохраняет `run_finished` со статусом `failed` и передаёт исключение вызывающему коду. Для каждого запуска нужен отдельный путь `.jsonl`; существующий файл не перезаписывается, несколько запусков в один файл не добавляются.

События записываются в соседний файл `.partial` после очистки известных чувствительных имён и best-effort сканирования строковых значений в `payload`, `metadata`, `source` и `status`. Timestamps не меняются; неизвестные или обфусцированные секреты могут остаться, а обычные примеры могут быть скрыты. Исходные события `TraceSession` остаются в памяти без изменений. Текущий staging-путь доступен через `session.partial_path`. Целевой `.jsonl` появляется только после успешного завершения записи; затем `.partial` удаляется. Если процесс аварийно остановится, `.partial` может остаться и его последняя строка может быть неполной; такой файл не считается готовой трассой. Пример запуска: `python examples/sdk_jsonl_session.py ./synthetic-session.jsonl`.

Запусти синтетический пример SDK без сохранения файла: `python examples/sdk_recording.py`. Полный пример «запись → finding → preview-тест → replay» запускается командой `python examples/end_to_end_synthetic.py`. В выводе проверь строку `Finding rule: declared-tool-sequence` и завершение `Replay complete: 0 calls remaining`. Он использует только синтетические данные, выводит шаблон в терминал и не сохраняет и не запускает его; имя сгенерированного теста может меняться.

Сериализаторы `trace_to_dict`, `trace_to_json` и `trace_to_jsonl` очищают чувствительные поля, сканируют строковые значения и заменяют структурные ID перед возвратом данных. JSONL можно выдавать по одной строке через `iter_trace_jsonl_lines` или записывать прямо в текстовый поток через `write_trace_jsonl`; `trace_from_jsonl_lines` принимает поток строк/байтов. `TraceReplay` использует исходные аргументы только для сопоставления внутри процесса, затем возвращает очищенный результат. Сырые данные `Trace`, `TraceRecorder` и `TraceSession` остаются в памяти без изменений; не печатай их напрямую.

Сохранение выполняется только по явному вызову `write_trace_file(trace, path)`. Функция создаёт новый локальный JSON/JSONL-файл и до записи очищает известные чувствительные поля и совпадения текстовых правил; существующий файл не перезаписывается. Стандартный сканер можно настроить через `RedactionPolicy` и `TextSecretPattern`; собственные правила заменяют встроенный набор, если к нему явно не добавить `DEFAULT_TEXT_SECRET_PATTERNS`. Regex-конфигурация считается доверенной и не должна загружаться из трассы. Результат может содержать пропуски или ложные срабатывания, поэтому его надо проверить. JSONL файл обрабатывается построчно через временный файл и публикуется целиком после успешной записи. Если не удаётся удалить скрытый временный файл `.faultweft-*.tmp`, запись сообщает об ошибке: целевой файл уже мог появиться, а временный файл может остаться в папке output; после сбоя записи он может быть неполным. Удаление временного файла не гарантируется. Запись и анализ ядра не обращаются к сети. Синтетический пример с вызовом и результатом `search` есть в [README](../README.md#current-scope).

## Предварительный просмотр регрессионного теста

`preview_regression_test(trace, finding, invariant)` создаёт объект `RegressionTestPreview` в памяти. Поддержаны `KnownToolsInvariant`, `ToolSequenceInvariant`, `ToolPrecedenceInvariant`, `ToolResultBeforeToolInvariant`, `ToolResultStatusBeforeToolInvariant`, `ToolArgumentsInvariant`, `ToolArgumentTypesInvariant`, `ToolArgumentValuesInvariant` и `ToolArgumentRangesInvariant`. Встроенные findings детекторов не поддерживаются.

Пример для finding, полученного по поддерживаемому инварианту:

```python
from faultweft import ToolSequenceInvariant, preview_regression_test

invariant = ToolSequenceInvariant("search-flow", ("search", "summarize"))
preview = preview_regression_test(trace, finding, invariant)

assert preview.requires_review is True
print(preview.test_name)
print(preview.finding_id, preview.rule_id, preview.explanation)
print(preview.source)
```

`preview.source` — шаблон pytest с fixture `trace_under_test`. Эта fixture должна передать `Trace`, полученную или записанную при выполнении конкретного агента. Сам сгенерированный тест лишь вызывает `analyze_trace(trace_under_test, ...)` и не запускает агента. Настроенные имена, allowlist-значения и числовые границы могут быть в шаблоне; payload трассы и фактические значения аргументов туда не включаются. Не передавай секреты в настройки инвариантов. Перед использованием вручную проверь шаблон и подключи его к существующему harness, который запускает агента и передаёт записанную трассу. `preview_regression_test` только возвращает объект в памяти; он ничего не сохраняет и не запускает.

CLI-preview поддерживает девять взаимоисключающих вариантов: allowlist имён инструментов, ожидаемую последовательность, требование более раннего вызова, требование связанного результата, требование статуса связанного результата, обязательное имя аргумента, тип аргумента, allowlist строковых значений и числовой диапазон. Параметры значений и диапазонов можно повторять для нескольких аргументов одного инструмента.

```bash
faultweft preview-test examples/sample_trace.jsonl --expected-tools search summarize
faultweft preview-test examples/sample_trace.jsonl --known-tools search summarize
faultweft preview-test examples/sample_trace.jsonl --tool-before fetch:search
faultweft preview-test examples/sample_trace.jsonl --tool-result-before fetch:search
faultweft preview-test TRACE --tool-result-status-before fetch:ok:search
faultweft preview-test examples/missing_argument_trace.json --require-argument search:query
faultweft preview-test examples/missing_argument_trace.json --argument-type search:page:string
faultweft preview-test TRACE --argument-value search:mode:compact --argument-value search:mode:extended
faultweft preview-test TRACE --argument-range search:page:1:5
```

Укажи ровно один вариант: `--expected-tools TOOL...`, `--tool-before TOOL_A:TOOL_B`, `--tool-result-before TOOL_A:TOOL_B`, `--tool-result-status-before TOOL_A:STATUS:TOOL_B`, `--require-argument TOOL:ARG`, `--argument-type TOOL:ARG:TYPE`, `--argument-value TOOL:ARG:VALUE` или `--argument-range TOOL:ARG:MIN:MAX`. Для значений и диапазонов можно повторять один параметр; все повторения должны относиться к одному инструменту. У `--argument-value` первые два двоеточия отделяют имя инструмента и аргумента, а остальная часть — значение, включая пустое значение. У `--argument-range` нужно ровно четыре части; пустая граница означает открытый конец. Настроенные строки allowlist и границы могут попасть в исходник шаблона, значения из payload трассы не попадают. Добавь `--write PATH.py`, только если нужно сохранить шаблон. Последовательность, предшествование, связанный результат и статус результата требуют matching finding в трассе с `run_finished`. Правило `--tool-result-status-before` требует уникальный вызов `TOOL_A` и коррелированный результат между ним и каждым вызовом `TOOL_B`; сравнивается только верхнеуровневая строка `payload.status` после удаления пробелов по краям и без учёта регистра. Оно не доказывает, что настроенный статус означает успех. Синтаксис состоит ровно из трёх частей `TOOL_A:STATUS:TOOL_B`; двоеточия в этих значениях не поддерживаются. `--require-argument` обнаруживает вызов указанного инструмента, где отсутствует заданное верхнеуровневое имя аргумента; для него `run_finished` не требуется. `--argument-type` проверяет только объявленный JSON-тип верхнеуровневого аргумента; отсутствие аргумента или другой тип создают finding. `--argument-value` проверяет точные строки, `--argument-range` — включительные числовые границы; оба правила могут сообщить finding без `run_finished`. Правило `--tool-before` проверяет только наличие более раннего вызова `TOOL_A`; результат и успех оно не проверяет. Правило `--tool-result-before` требует уникальный вызов `TOOL_A` и хотя бы один результат с тем же `correlation_id` после этого вызова и строго до вызова `TOOL_B`. Если у ID несколько вызовов, он неоднозначен и не служит доказательством. Даже `status=failed` подтверждает только факт записи, не успех инструмента. CLI печатает шаблон в stdout и никогда его не запускает. При `--write` шаблон выводится до запроса подтверждения `yes`; отказ или EOF ничего не сохраняют, а запуск без интерактивного терминала сообщает ошибку. Fixture `trace_under_test` нужно отдельно подключить к трассе, полученной при выполнении агента. Встроенные findings детекторов автоматом в preview не преобразуются.

CLI `preview-test --write` записывает только в `--test-root` (по умолчанию `tests`); путь проверяется после разрешения symlink. Записанный шаблон можно запустить отдельной командой `run-test` — только под явно выбранной доверенной папкой и после интерактивного подтверждения `run`.

### Запуск доверенного регрессионного теста

`run-test` запускает один `.py`-файл под доверенным корнем. Команда фиксирована на `python -m pytest`, не принимает дополнительные pytest-флаги и имеет таймаут от 1 до 300 секунд. Окружение сокращено; stdout и stderr ограничены 16 KiB на поток, очищаются по известным шаблонам секретов и обрезаются. Очистка best effort.

```text
faultweft run-test examples/regression_cycle/before_fix/test_regression.py --trusted-root examples/regression_cycle/before_fix
faultweft run-test examples/regression_cycle/after_fix/test_regression.py --trusted-root examples/regression_cycle/after_fix
```

Оба примера используют синтетические данные: первый ожидаемо завершается с ошибкой, второй проходит. Нужен установленный pytest. Runner не является песочницей: доверенный код может читать локальные файлы и обращаться к сети. Не запускай неизвестные тесты.

### Недоверенные тесты

`faultweft.run_untrusted_test` рассчитан только на x86_64 Linux с rootless Podman, systemd cgroup v2, seccomp и Landlock ABI 3 или новее. AppArmor может работать как дополнительный слой, но не считается доступным в rootless Podman без проверки. Windows/macOS и неподдерживаемые ядра получают `sandbox_unavailable`. Linux attack CI прошёл для PR #17; новый CI загружает обратно именно экспортированный OCI archive и публикует archive вместе с unsigned build statement в Actions artifact. Публичный API пока заблокирован: `SANDBOX_PROVENANCE_TRUSTED_KEY_SHA256` не закреплён, и независимое security review ещё не выполнено. Любое несоответствие останавливает запуск до импорта теста; перехода к доверенному `run-test` нет. Процедура описана в [provenance песочницы](SANDBOX_PROVENANCE.md).

```python
from pathlib import Path
from faultweft import SandboxImageProvenance, run_untrusted_test

provenance = SandboxImageProvenance(
    archive_path=Path("faultweft-sandbox.oci"),
    statement_path=Path("build-statement.json"),
    signature_path=Path("build-statement.sig"),
    public_key_path=Path("faultweft-public.pem"),
)

result = run_untrusted_test(
    "test_generated.py",
    untrusted_root="tests/untrusted",
    image_id="sha256:<точный-id-образа>",
    approved=True,
    timeout_seconds=30,
    provenance=provenance,
)
```

Сейчас даже корректный объект provenance не позволит выполнить тест: production fingerprint не закреплён и backend gate закрыт. После допуска verifier проверит подпись, fingerprint, canonical statement и digest; локальный image ID должен совпасть с подписанным statement. Backend копирует только выбранный тест и пакет FaultWeft в закрытый readonly staging; конфигурация pytest, `conftest.py`, остальные файлы и окружение хоста не передаются. Настройки контейнера ограничивают сеть, файловую систему, ресурсы и вывод; встроенный runner проверяет, что ключевые ограничения действуют. Файл должен быть standalone либо импортировать только FaultWeft и стандартную библиотеку. Атакующие проверки выполняются в Linux CI; локально Windows этот backend не поддерживается. Учитывай остаточный риск контейнерного/ядерного escape из [модели угроз](THREAT_MODEL_SANDBOX.md).

### Результат предшественника перед зависимым вызовом

```text
faultweft preview-test TRACE --tool-result-before TOOL_A:TOOL_B
```

Правило требует завершённую трассу, уникальный `tool_call` для `TOOL_A` и хотя бы один `tool_result` с тем же `correlation_id`, записанный после этого вызова и строго до вызова `TOOL_B`. Неуспешный результат тоже считается записанным результатом и не подтверждает успех инструмента. По умолчанию шаблон печатается в stdout и не сохраняется; с `--write PATH.py` CLI запрашивает подтверждение `yes`. Шаблон никогда не запускается; fixture отдельно связывается с реальным запуском агента.

### Статус результата предшественника

```text
faultweft preview-test TRACE --tool-result-status-before TOOL_A:STATUS:TOOL_B
```

Для каждого `TOOL_B` в трассе с `run_finished` правило требует единственный коррелированный вызов `TOOL_A` раньше и связанный `tool_result` между вызовами с верхнеуровневой строкой `payload.status`, равной настроенному `STATUS` после обрезки пробелов по краям и сравнения без учёта регистра. Это проверяет только записанную метку: она не доказывает, что операция успешна. Finding не показывает status или payload. В шаблон может попасть настроенное значение `STATUS`, но не фактическое содержимое результата. Для использования через Python API передай `ToolResultStatusBeforeToolInvariant(invariant_id, prerequisite_tool, dependent_tool, expected_status)` в `analyze_trace` или `preview_regression_test`.

### Обязательное имя аргумента

```text
faultweft preview-test examples/missing_argument_trace.json --require-argument search:query
```

Этот вариант находит вызов `search`, в котором отсутствует верхнеуровневый аргумент `query`. Он проверяет наличие имени, а не значение аргумента. Первое двоеточие разделяет `TOOL` и `ARG`; последующие считаются частью имени аргумента, поэтому имя инструмента с `:` в таком формате задать нельзя. Preview печатается в stdout и требует ручной проверки; без `--write` шаблон не сохраняется. При `--write PATH.py` CLI запросит интерактивное подтверждение. Шаблон не запускается; fixture подключается отдельно к трассе реального запуска агента.

### Проверка JSON-типа аргумента

```text
faultweft preview-test examples/missing_argument_trace.json --argument-type search:page:string
```

Этот вариант сверяет верхнеуровневый аргумент `page` у вызова `search` с заданным JSON-типом. Он не проверяет содержимое значения, диапазон или смысл для приложения и не требует `run_finished`. Для CLI синтаксис состоит ровно из трёх частей `TOOL:ARG:TYPE`, поэтому двоеточия внутри этих имён и обозначений не поддерживаются. Без `--write` шаблон только выводится в stdout. С `--write PATH.py` команда печатает шаблон и ждёт интерактивного подтверждения `yes`; отказ или EOF не сохраняют его, а non-TTY запуск завершится ошибкой. Fixture подключается отдельно к реальному запуску агента.

### Разрешённые строковые значения аргумента

```text
faultweft preview-test TRACE --argument-value search:mode:compact --argument-value search:mode:extended
```

Правило сравнивает точную строку аргумента без изменений регистра и пробелов. Повтори параметр, чтобы добавить варианты или другой аргумент того же инструмента. Finding не требует `run_finished`. Настроенные строки могут появиться в шаблоне; фактические значения из трассы не включаются.

### Диапазон числового аргумента

```text
faultweft preview-test TRACE --argument-range search:page:1:5
faultweft preview-test TRACE --argument-range search:page::5
```

Границы включаются; оставь `MIN` или `MAX` пустым, чтобы задать открытый конец. Повтори параметр для другого аргумента того же инструмента. Границы должны быть конечными числами, а две пустые границы недопустимы. Finding не требует `run_finished`; настроенные границы могут появиться в шаблоне, фактические значения из трассы не включаются.

Для записи через Python API после проверки вызови `write_regression_test_preview(preview, path, allowed_root=...)`. Writer принимает только reviewable preview, разрешает путь только под выбранным корнем (по умолчанию `tests`), требует расширение `.py`, создаёт новый файл атомарно, отказывается перезаписывать существующий и не запускает шаблон. API не спрашивает подтверждение: явным действием является сам вызов writer. При сбое очистки временного файла сообщается ошибка; целевой файл уже мог появиться, а скрытая временная копия может остаться.

Сохранённый тест запускается только отдельной командой `run-test` после проверки канонического пути и интерактивного подтверждения; перед вводом `run` CLI показывает проверенный файл и trusted root. Это runner для доверенного кода, а не песочница.
