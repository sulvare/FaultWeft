# Руководство пользователя FaultWeft

FaultWeft помогает проверять локальные трассы AI-агентов и находить повторяемые структурные сбои. Он не оценивает истинность свободного текста ответа модели.

## Установка

Нужен Python 3.11 или новее. Сейчас пакет не опубликован в PyPI. Установка из закрытого репозитория требует доступ к исходникам.

**Windows PowerShell:**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\faultweft.exe --help
```

**macOS или Linux:**

```bash
python3 -m venv .venv
./.venv/bin/python -m pip install .
./.venv/bin/faultweft --help
```

Чтобы добавить необязательный мост LangChain, установите `.[langchain]` вместо `.`. Без него основное ядро работает без сторонних runtime-зависимостей.

## Первый запуск

Из корневой папки проекта запустите синтетический сценарий:

```text
python examples/end_to_end_synthetic.py
```

В Windows используйте `\.venv\Scripts\python.exe` перед путём к примеру; в macOS/Linux — `./.venv/bin/python`. Сценарий записывает события в трассу, находит нарушение порядка инструментов, показывает шаблон теста и повторяет сохранённые ответы. Он использует только демонстрационные данные, модель и ключ API не нужны.

## Работа с трассой

Трасса — локальный JSON или JSONL файл с событиями одного запуска. Все команды ниже запускайте из корня проекта.

```bash
faultweft validate examples/sample_trace.jsonl
faultweft inspect examples/sample_trace.jsonl
faultweft analyze examples/error_trace.jsonl
faultweft report examples/error_trace.jsonl --format json
```

- `validate` проверяет формат и ограничения размера.
- `inspect` показывает безопасную сводку без содержимого payload.
- `analyze` ищет поддерживаемые детерминированные признаки и явно заданные правила.
- `report` формирует ограниченный текстовый или JSON-отчёт. `--known-tools search summarize` позволяет проверить вызовы по вашему списку инструментов.

Дополнительные команды:

```bash
faultweft compare baseline.jsonl candidate.jsonl
faultweft sanitize examples/sample_trace.jsonl --output trace.clean.jsonl
faultweft cleanup-traces ./traces --older-than-days 30
```

`compare` сопоставляет структуру и порядок вызовов; он не измеряет смысловую близость или правильность ответов. `sanitize` создаёт новую очищенную копию. `cleanup-traces` сначала показывает, какие старые файлы подходят под срок хранения; для удаления используйте `--apply` и просмотрите список перед подтверждением.

## Регрессионные тесты

`preview-test` только показывает шаблон. Он не сохраняет и не запускает код без отдельного действия:

```bash
faultweft preview-test examples/sample_trace.jsonl --expected-tools search summarize
```

Чтобы сохранить шаблон, добавьте `--write tests/test_agent_trace.py` и подтвердите запись в интерактивном запросе. Проверьте сгенерированный код и подключите fixture к трассе своего тестового запуска.

`run-test` запускает один явно выбранный **доверенный локальный** pytest-файл:

```bash
faultweft run-test examples/regression_cycle/before_fix/test_regression.py --trusted-root examples/regression_cycle/before_fix
```

Путь и доверенная папка показываются до подтверждения. Этот runner не изолирует файл: тест может читать доступные процессу файлы и сеть. Не запускайте так чужой или непроверенный код.

## Приватность и ограничения

- FaultWeft не отправляет трассы в сеть автоматически. Файлы сохраняются локально только по явной команде/API.
- Перед внешним выводом и записью очищаются известные чувствительные поля, настраиваемые текстовые шаблоны и структурные ID. Обнаружение произвольных секретов — best-effort: оно может пропустить секрет или скрыть обычное значение.
- Очищенная трасса не зашифрована. Удаление файла не является криптографическим стиранием; срок и очистку хранения настройте под свои правила.
- Анализатор проверяет только известные структурные условия. Он не решает, верна ли фраза, которую сгенерировала модель.
- Linux sandbox API экспериментален и закрыт флагом. Он не является поддерживаемым способом запуска тестов; используйте только доверенный локальный runner.

Подробности: [область MVP](MVP.md), [формат трассы](TRACE_FORMAT.md), [безопасность](SECURITY.md), [модель угроз sandbox](THREAT_MODEL_SANDBOX.md).

## Проверка release-файлов

Если GitHub Release доступен для вашего аккаунта, скачайте wheel, исходный архив и `SHA256SUMS` на страницу релиза. Пока репозиторий private, файлы доступны только тем, кому выдан доступ к репозиторию.

На macOS/Linux проверьте контрольные суммы в папке скачивания:

```bash
sha256sum -c SHA256SUMS
```

В Windows PowerShell проверьте wheel (имя можно уточнить по скачанному файлу):

```powershell
$wheel = Get-ChildItem faultweft-*.whl | Select-Object -First 1
$line = Select-String -Path SHA256SUMS -Pattern ([regex]::Escape($wheel.Name) + '$')
$expected = ($line.Line -split '\s+')[0].ToLowerInvariant()
$actual = (Get-FileHash -Algorithm SHA256 $wheel.FullName).Hash.ToLowerInvariant()
if ($actual -ne $expected) { throw 'SHA-256 не совпадает; не устанавливайте этот файл.' }
```

Создайте чистую среду и установите wheel без загрузки дополнительных зависимостей:

**Windows PowerShell:**

```powershell
python -m venv .venv-release
.\.venv-release\Scripts\python.exe -m pip install --no-deps .\faultweft-0.1.0-py3-none-any.whl
.\.venv-release\Scripts\faultweft.exe --help
```

**macOS или Linux:**

```bash
python3 -m venv .venv-release
./.venv-release/bin/python -m pip install --no-deps ./faultweft-0.1.0-py3-none-any.whl
./.venv-release/bin/faultweft --help
```

Release workflow повторяет проверку на GitHub Actions для скачанных артефактов. До появления опубликованного релиза эти шаги — описание процедуры, а не утверждение, что артефакты уже доступны.
