# Руководство пользователя

FaultWeft записывает локальные трассы AI-агентов, проверяет их структуру и ищет ограниченный набор детерминированных сигналов ошибок. Он не определяет, правдив ли обычный текстовый ответ модели.

## Требования и установка

Нужен Python 3.11 или новее. Основной пакет не устанавливает дополнительных runtime-библиотек. Пакет пока не опубликован в PyPI: установите его из доступного вам клона репозитория. Доступ к исходникам и GitHub Releases зависит от видимости репозитория.

**Windows PowerShell:**

```powershell
git clone https://github.com/sulvare/FaultWeft.git
cd FaultWeft
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\faultweft.exe --help
```

**macOS или Linux:**

```bash
git clone https://github.com/sulvare/FaultWeft.git
cd FaultWeft
python3 -m venv .venv
./.venv/bin/python -m pip install .
./.venv/bin/faultweft --help
```

Если опубликован [GitHub Release](https://github.com/sulvare/FaultWeft/releases), можно установить приложенный wheel вместо исходного клона. Скачайте wheel, sdist и `SHA256SUMS` из одного релиза. Выполните проверку в папке со скачанными файлами: в macOS — `shasum -a 256 -c SHA256SUMS`, в Linux — `sha256sum -c SHA256SUMS`. В Windows выполните `Get-FileHash ./faultweft-0.1.0-py3-none-any.whl -Algorithm SHA256` и сравните SHA-256 с соответствующей строкой `SHA256SUMS`. Затем установите wheel в виртуальное окружение:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .\faultweft-0.1.0-py3-none-any.whl
```

```bash
python3 -m venv .venv
./.venv/bin/python -m pip install ./faultweft-0.1.0-py3-none-any.whl
```

Имя wheel содержит версию, поэтому замените `0.1.0` на версию скачанного файла. Проверяйте checksum перед установкой.

## Первый запуск

Из корня клона запустите синтетический пример полного цикла:

```powershell
.\.venv\Scripts\python.exe examples\end_to_end_synthetic.py
```

```bash
./.venv/bin/python examples/end_to_end_synthetic.py
```

Для просмотра трассы и детерминированного анализа используйте команды CLI:

Сначала активируйте виртуальное окружение в своём терминале:

```powershell
.\.venv\Scripts\Activate.ps1
```

```bash
source .venv/bin/activate
```

```bash
faultweft validate examples/sample_trace.jsonl
faultweft inspect examples/sample_trace.jsonl --format json
faultweft analyze examples/error_trace.jsonl --format json
faultweft report examples/error_trace.jsonl --format json
faultweft compare examples/sample_trace.jsonl examples/sample_trace.jsonl
```

Если команда `faultweft` ещё не доступна в текущем терминале, вызывайте её через Python виртуального окружения: `./.venv/bin/python -m faultweft ...` на macOS/Linux или `& ".venv/Scripts/python.exe" -m faultweft ...` в PowerShell.

Список параметров всегда можно посмотреть через `faultweft --help` и `faultweft COMMAND --help`.

## Запись и защита данных

- `TraceRecorder` хранит события только в памяти. `write_trace_file` и `TraceSession` сохраняют трассу только после явного вызова.
- Внешний вывод и файловая запись очищают известные имена чувствительных полей и применяют настраиваемое best-effort сканирование строк. Оно может пропустить секрет или скрыть обычный текст.
- Для первых запусков используйте синтетические данные. Не добавляйте реальные ключи, персональные данные или производственные трассы в примеры и публичные сообщения.
- `analyze` проверяет записанные события, статусы и явно настроенные структурные правила. Это не семантическая оценка ответа агента.

Подробности находятся в [описании анализа](ANALYSIS.md), [формате трассы](TRACE_FORMAT.md) и [правилах безопасности и данных](SECURITY.md).

## LangChain

Адаптер LangChain необязателен и не устанавливается вместе с базовым пакетом. Из корня клона установите дополнительную зависимость и запустите синтетический пример:

```bash
python -m pip install ".[langchain]"
python examples/langchain_integration.py
```

Пример не использует модель, API-ключ или сетевой сервис. Реальные функции модели и инструментов вашего приложения могут обращаться к сети.

## Регрессионные тесты

`preview-test` показывает черновик pytest, но не сохраняет и не запускает его автоматически. CLI может записать проверенный шаблон в новый файл после подтверждения. `run-test` запускает только явно одобренный доверенный локальный тест; он может читать доступные пользователю файлы и обращаться к сети. Это не песочница. Не запускайте недоверенный код.

## Удаление

Удалить установленный пакет можно из его виртуального окружения:

```bash
python -m pip uninstall faultweft
```

