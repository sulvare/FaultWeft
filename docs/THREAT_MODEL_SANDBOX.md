# Модель угроз: запуск недоверенных тестов

Статус: узкий backend реализован для Linux с rootless Podman; Linux attack suite прошёл в PR #17 на head `1fe6c18`. API пока заблокирован, потому что provenance-утверждение образа не проверяется и независимое security review не выполнено. Windows и macOS не поддерживаются. Контейнер разделяет ядро с хостом и не является отдельной виртуальной машиной.

## Объект защиты и граница доверия

Недоверенный Python-тест, его импорты, `conftest.py`, pytest-конфигурация и запускаемые им дочерние процессы считаются враждебным кодом. Одного выбора папки пользователем недостаточно, чтобы считать содержимое доверенным.

Защищаемые ресурсы хоста:

- файлы пользователя и проекта, включая SSH-, облачные и API-учётные данные;
- сетевые сервисы на хосте и в локальной сети;
- доступность компьютера, свободное место и прочие процессы;
- исходный тест и явно разрешённые фикстуры от незаметной подмены.

`run-test` остаётся отдельным путём только для кода, которому пользователь доверяет. `run_untrusted_test` не делегирует запуск доверенному runner. Допуск ограничен x86_64 Linux с rootless Podman, активным seccomp, cgroups v2 и Landlock ABI 3 или новее. AppArmor может быть дополнительным слоем, но не считается включённым только по ответу `podman info`. На Windows, macOS, неподдерживаемой архитектуре и при любой ошибке проверки запрос завершается до импорта теста.

## Угрозы, подтверждённые проверкой

Текущий `regression_runner.py` запускает pytest как обычный процесс того же пользователя. Сокращённое окружение и очистка вывода не ограничивают доступ к файлам и сети. Таймаут завершает основной процесс pytest, но не гарантирует остановку созданных им процессов. Между проверкой пути и фактическим открытием возможна подмена файла. Конфигурация pytest и импортируемые модули также исполняют Python-код.

Возможные атаки: чтение или изменение доступных файлов, выход через symlink/reparse point, подмена файла после проверки, сетевое подключение к внешнему или локальному адресу, создание потомков, зависание, чрезмерное потребление CPU/памяти/процессов/диска, неограниченный вывод и попытка эксплуатации ошибки ядра или самого изолятора.

## Требования к отдельному backend

Backend — это rootless Podman на Linux, а не обычный subprocess. Контейнер не устраняет риск уязвимостей ядра Linux или OCI runtime; для кода с высоким уровнем угроз нужна отдельная VM и отдельный backend.

1. API принимает один `.py`-файл под выбранным корнем; безопасное открытие через `openat`/`O_NOFOLLOW` фиксирует именно проверенные байты. Symlink и traversal отклоняются. Размер теста ограничен 256 KiB; в staging копируется только этот файл, Python-файлы FaultWeft и пустой resolver stub, без `conftest.py`, pytest-конфигурации, пользовательских env-файлов или остальных файлов проекта.
2. Staging создаётся в закрытой временной папке; файлы доступны контейнеру только для чтения. Домашняя папка, рабочая копия, Podman socket, host env и секреты не монтируются и не передаются.
3. `--network=none` создаёт отдельный сетевой namespace без сетевых интерфейсов кроме loopback и без маршрутов. Пустой `mounts.conf` отключает автоматические монтирования из системных и пользовательских файлов; `hooks_dir=[]` отключает OCI hooks. CDI-устройства не запрашиваются: фиксированная команда не передаёт `--device`, а конфигурация устройств пуста. `image_volume_mode=ignore` и `--image-volume=ignore` отключают тома, объявленные образом. Runner отклоняет неизвестные точки монтирования. `no_hosts` и `host_containers_internal_ip=none` отключают host mappings. `/etc/resolv.conf` перекрывается пустым read-only файлом из staging, а runner проверяет его содержимое и mount flags.
4. Root filesystem только для чтения; `/tmp`, `/var/tmp`, `/run` и `/dev/shm` — отдельные tmpfs с лимитами размера и числа inode. Заданы CPU, память, swap=0, pids, nofile и core limits. Backend требует rootless systemd cgroup v2 и наличие нужных controllers; встроенный runner проверяет, что лимиты реально действуют внутри контейнера до импорта теста.
5. Контейнер запускается с UID 65534 в rootless user namespace, без Linux capabilities, с `no-new-privileges` и seccomp. Python стартует с `-I -S`, чтобы не запускать пользовательские или образные `.pth`/`sitecustomize`; runner проверяет, что он единственный поток, и устанавливает Landlock с ABI 3+ до импорта pytest и теста: запись разрешена только в четыре ограниченных tmpfs и `/dev/null` как устройство для отбрасываемого вывода. Запись в другие device nodes, включая `/dev/zero`, запрещена атакующим тестом. Неподдерживаемое ядро отклоняется до импорта. AppArmor может добавлять защиту, но rootless Podman не всегда может установить его профиль.
6. После теста runner убивает дочерние процессы, а хостовая сторона независимо останавливает, удаляет и проверяет отсутствие контейнера. На timeout сначала посылается KILL контейнеру, затем завершается клиент.
7. CI сохраняет точный OCI archive и canonical build statement: digest архива, image ID, repository, source commit, workflow/run и hashes Containerfile/requirements/workflow. Тестовая job загружает этот архив обратно в Podman, сверяет image ID и запускает атаки на загруженном образе. После успешного suite архив и unsigned statement загружаются в Actions artifact; скачать его могут пользователи с правом чтения репозитория. Для запуска API требует отдельную Ed25519 подпись statement и pinned SHA-256 fingerprint PEM public key; production pin пока не задан и verifier отказывает. Сам API ничего не загружает и не выполняет `podman load`; образ заранее импортируется из подписанного артефакта, а перед запуском сверяется локальный image ID и используется `--pull=never`. Порядок ручной подписи и требования к ключу описаны в [provenance песочницы](SANDBOX_PROVENANCE.md). `SANDBOX_BACKEND_VERIFIED` остаётся `False` до owner pin и независимого review.
8. Windows и macOS пока всегда возвращают `sandbox_unavailable`; локальные pytest и trusted runner не являются fallback.

## Обязательные проверки допуска

Linux attack suite в `tests/test_sandbox_attacks.py` проверяет следующие попытки; job `sandbox-linux` обязана пройти, прежде чем Linux будет считаться поддерживаемой:

- читать и менять синтетический файл хоста, переданный только родительскому тесту, в том числе через внедрённый пользовательский `mounts.conf`;
- читать переданные Podman host `/etc/hosts` или `/etc/resolv.conf`;
- получить хостовое монтирование через системный OCI hook либо через том, объявленный образом; Linux CI устанавливает precreate hook, который пытается подключить синтетический хостовый секрет;
- исполнить `conftest.py` из исходной папки либо прочитать host environment;
- подключиться к host loopback или внешнему TEST-NET адресу;
- породить процессы сверх pids limit и оставить detached child при timeout;
- превысить лимиты CPU, памяти, файловых дескрипторов и заполнить ограниченный tmpfs;
- передать symlink вместо теста и обойти выбранный корень.

Перед импортом теста встроенный runner сверяет действующие CPU/memory/pids/no-swap/nofile, seccomp, no-new-privileges, uid, сетевые интерфейсы, mount flags, размер tmpfs и readonly staging. На Windows/macOS и при отсутствующем runtime, неверной конфигурации, image digest или нехватке ресурсов API должен отказать без перехода к `run_trusted_test` или локальному запуску теста.

## Текущий результат проверки

В разработческой Windows-среде `docker`, `podman`, `nerdctl` и Windows Sandbox CLI отсутствуют; WSL-дистрибутив не установлен. Локально Linux-контейнерные атаки не запускались: suite содержит враждебные тесты, ставит системный OCI hook и использует `sudo`, поэтому self-hosted runner на компьютере владельца не выбран. GitHub-hosted Ubuntu job на публичном репозитории бесплатен и запускается на отдельной VM. Runs #223–#225 не стартовали до изменения видимости из-за ограничения Actions billing, поэтому OCI export/reload/upload не подтверждены; новый run ожидается после последнего push. Production trust key пока не закреплён, verifier и публичный API отказывают. Требуются успешный run и проверка artifact, ручная проверка владельцем workflow/ref, отдельная проверка fingerprint, повторный suite на подписанном артефакте и независимое security review. `SANDBOX_BACKEND_VERIFIED` остаётся `False`.

## Справочные материалы по платформам

- [Безопасность Docker Engine](https://docs.docker.com/engine/security/) — права daemon, capabilities и rootless/user namespaces.
- [Podman `run`](https://docs.podman.io/en/stable/markdown/podman-run.1.html) и [Podman `info`](https://docs.podman.io/en/stable/markdown/podman-info.1.html) — параметры сетей, readonly mounts, resource limits, rootless и seccomp.
- [Windows Sandbox](https://learn.microsoft.com/en-us/windows/security/threat-protection/windows-sandbox/windows-sandbox-overview) и [настройка сети и папок](https://learn.microsoft.com/en-us/windows/security/application-security/application-isolation/windows-sandbox/windows-sandbox-configure-using-wsb-file) — отдельная среда, сеть и отображаемые папки требуют явной настройки.
- [Apple Virtualization framework](https://developer.apple.com/documentation/virtualization) — платформенный механизм виртуальных машин macOS; применимость и entitlement нужно проверять отдельно.
- [Linux seccomp](https://docs.kernel.org/userspace-api/seccomp_filter.html), [Landlock](https://docs.kernel.org/userspace-api/landlock.html) и [cgroups v2](https://docs.kernel.org/admin-guide/cgroup-v2.html) — системные механизмы, которые требуют корректной совместной настройки и атакующих проверок.
