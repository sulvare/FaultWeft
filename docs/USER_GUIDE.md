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

Перед командами `faultweft` ниже активируйте окружение: в Windows PowerShell — `.\.venv\Scripts\Activate.ps1`, в macOS/Linux — `source .venv/bin/activate`.

## Первый запуск

Из корневой папки проекта запустите синтетический сценарий:

**Windows PowerShell:**

```powershell
.\.venv\Scripts\python.exe examples\end_to_end_synthetic.py
```

**macOS или Linux:**

```bash
./.venv/bin/python examples/end_to_end_synthetic.py
```

Сценарий записывает события в трассу, находит нарушение порядка инструментов, показывает шаблон теста и повторяет сохранённые ответы. Он использует только демонстрационные данные, модель и ключ API не нужны.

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
- Запуск недоверенных тестов в MVP не поддерживается. Используйте `run-test` только для кода, которому доверяете; это обычный локальный процесс, а не песочница.

Подробности: [область MVP](MVP.md), [формат трассы](TRACE_FORMAT.md), [безопасность](SECURITY.md).

## Проверка release-файлов

Если GitHub Release доступен для вашего аккаунта, скачайте wheel, исходный архив и `SHA256SUMS` на страницу релиза. Пока репозиторий private, файлы доступны только тем, кому выдан доступ к репозиторию.

На macOS/Linux проверьте контрольные суммы в папке скачивания:

```bash
sha256sum -c SHA256SUMS
```

В Windows PowerShell проверьте каждый скачанный файл по манифесту:

```powershell
foreach ($line in Get-Content SHA256SUMS) {
    if (-not $line.Trim()) { continue }
    $parts = $line -split '\s{2}', 2
    if ($parts.Count -ne 2) { throw 'Некорректная строка в SHA256SUMS.' }
    if ($parts[0] -notmatch '^[0-9a-fA-F]{64}$') { throw 'Некорректная SHA-256 в SHA256SUMS.' }
    if ([IO.Path]::GetFileName($parts[1]) -ne $parts[1]) { throw 'Недопустимый путь в SHA256SUMS.' }
    $path = Join-Path (Get-Location) $parts[1]
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Файл из SHA256SUMS не найден: $($parts[1])" }
    $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash.ToLowerInvariant()
    if ($actual -ne $parts[0].ToLowerInvariant()) { throw "SHA-256 не совпадает: $($parts[1])" }
}
Write-Output 'Все SHA-256 совпали.'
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

Release workflow повторяет проверку SHA-256 и чистой установки на GitHub Actions, затем оставляет релиз черновиком. Владелец должен вручную проверить тег и артефакты и опубликовать черновик. Пока релиз не опубликован, эти шаги — описание процедуры, а не утверждение, что артефакты уже доступны.

## Публикация через PyPI

GitHub Release и PyPI — разные каналы. GitHub Release этого приватного репозитория виден только его участникам. После загрузки на PyPI пакет станет публичным, даже если исходный GitHub-репозиторий останется закрытым.

В `.github/workflows/publish-pypi.yml` подготовлен ручной workflow для публикации уже выпущенных и проверенных GitHub Release assets. Он использует PyPI Trusted Publishing через OIDC: долговременный PyPI-токен в GitHub secrets не нужен.

Перед запуском владелец должен один раз войти в PyPI и создать pending publisher со значениями:

- PyPI project name: `faultweft`;
- owner: `sulvare`;
- repository: `FaultWeft`;
- workflow filename: `publish-pypi.yml`;
- GitHub environment: `pypi`.

Pending publisher не резервирует имя до первой успешной загрузки, поэтому имя могут занять раньше. После настройки workflow запускается вручную из Actions → Publish to PyPI; для первого выпуска указывается `v0.1.0`. Успешная загрузка делает версию публичной и её нельзя заменить тем же номером.
