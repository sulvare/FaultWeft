# Модель угроз: запуск недоверенных тестов

Статус: экспериментальный fail-closed backend и атакующие тесты подготовлены для Linux с rootless Podman. Read-only security review подтвердил узкие проверки `/dev/null` (1:3), `/dev/random` (1:8), и замаскированного `/dev/full` (1:3). Linux run [#50136203064](https://github.com/sulvare/FaultWeft/actions/runs/50136203064) не прошёл: обычные атаки остановлены на mount `/dev/tty`; Python 3.11/3.12 и Windows/macOS CLI прошли. Текущий патч добавляет `--security-opt=mask=/dev/tty` и допускает эту mount-точку только если `lstat` подтверждает символьное устройство 1:3 (то есть `/dev/null`); Linux CI ещё должен подтвердить результат. Официальные major/minor сверены с [Linux device registry](https://www.kernel.org/doc/html/latest/admin-guide/devices.html); маскирование файлов через bind mount `/dev/null` описано в [реализации runc](https://github.com/opencontainers/runc/blob/main/libcontainer/rootfs_linux.go). Неизвестные mounts остаются запрещены. Если `/dev/hugepages` отсутствует, runner допускает это только потому, что к нему нет файлового доступа; само отсутствие не доказывает применение маски или происхождение образа. Preflight делает только безопасную no-op команду. Backend остаётся выключенным (`SANDBOX_BACKEND_VERIFIED = False`); Linux-поддержка не подтверждена. Windows и macOS backend не поддерживает. Контейнер разделяет ядро с хостом и не является отдельной виртуальной машиной.

## Объект защиты и граница доверия

Недоверенный Python-тест, его импорты, `conftest.py`, pytest-конфигурация и запускаемые им дочерние процессы считаются враждебным кодом. Одного выбора папки пользователем недостаточно, чтобы считать содержимое доверенным.

Защищаемые ресурсы хоста:

- файлы пользователя и проекта, включая SSH-, облачные и API-учётные данные;
- сетевые сервисы на хосте и в локальной сети;
- доступность компьютера, свободное место и прочие процессы;
- исходный тест и явно разрешённые фикстуры от незаметной подмены.

`run-test` остаётся отдельным путём только для кода, которому пользователь доверяет. `run_untrusted_test` не делегирует запуск доверенному runner. API требует, чтобы вызывающее приложение отдельно подтвердило точный SHA-256 теста и точный image ID, полученный из доверенной сборки; значения `approved=True` и `approved_image_id` сами по себе не создают интерфейс подтверждения и не проверяют пользователя. До включения API приложение должно показывать файл, его хеш, источник сборки/образ и фиксированную политику. Допуск ограничен x86_64 Linux с rootless Podman, активным seccomp, cgroups v2 и Landlock ABI 3 или новее. AppArmor может быть дополнительным слоем, но не считается включённым только по ответу `podman info`. На Windows, macOS, неподдерживаемой архитектуре и при любой ошибке проверки запрос завершается до импорта теста.

## Угрозы, подтверждённые проверкой

Текущий `regression_runner.py` запускает pytest как обычный процесс того же пользователя. Сокращённое окружение и очистка вывода не ограничивают доступ к файлам и сети. Таймаут завершает основной процесс pytest, но не гарантирует остановку созданных им процессов. Между проверкой пути и фактическим открытием возможна подмена файла. Конфигурация pytest и импортируемые модули также исполняют Python-код.

Возможные атаки: чтение или изменение доступных файлов, выход через symlink/reparse point, подмена файла после проверки, сетевое подключение к внешнему или локальному адресу, создание потомков, зависание, чрезмерное потребление CPU/памяти/процессов/диска, неограниченный вывод и попытка эксплуатации ошибки ядра или самого изолятора.

## Требования к отдельному backend

Backend — это rootless Podman на Linux, а не обычный subprocess. Контейнер не устраняет риск уязвимостей ядра Linux или OCI runtime; для кода с высоким уровнем угроз нужна отдельная VM и отдельный backend.

1. API принимает один `.py`-файл под выбранным корнем; безопасное открытие через `openat`/`O_NOFOLLOW` фиксирует исполняемые байты, затем сравнивает их SHA-256 с хешем, который подтвердило вызывающее приложение. Symlink и traversal отклоняются. Размер теста ограничен 256 KiB; в staging копируется только этот файл, Python-файлы FaultWeft и пустой resolver stub, без `conftest.py`, pytest-конфигурации, пользовательских env-файлов или остальных файлов проекта.
2. Staging создаётся в закрытой временной папке; файлы доступны контейнеру только для чтения. До старта хост передаёт identity каталога (`device/inode`), а runner сверяет его с `/work` и отказывает при подмене mount source. Домашняя папка, рабочая копия, Podman socket, host env и секреты не монтируются и не передаются.
3. `--network=none` создаёт отдельный сетевой namespace без сетевых интерфейсов кроме loopback и без маршрутов. Пустой `mounts.conf` отключает автоматические монтирования из системных и пользовательских файлов. Для OCI hooks используется отдельный пустой каталог в закрытой временной папке; путь передаётся через явный `--hooks-dir` ([Podman 4.9.3](https://docs.podman.io/en/v4.9.3/markdown/podman.1.html)). Run #113 подтвердил, что установленный CI precreate hook при таком вызове не выполнялся. CDI-устройства не запрашиваются: фиксированная команда не передаёт `--device`, а конфигурация устройств пуста. `image_volume_mode=ignore` и `--image-volume=ignore` отключают тома, объявленные образом. Runner отклоняет неизвестные точки монтирования. `no_hosts` и `host_containers_internal_ip=none` отключают host mappings. `/etc/resolv.conf` перекрывается пустым read-only файлом из staging, а runner проверяет его содержимое и mount flags.
4. Root filesystem только для чтения; `/tmp`, `/var/tmp`, `/run` и `/dev/shm` — отдельные tmpfs с фиксированными лимитами размера. `/dev/hugepages` перекрывается пустым read-only tmpfs с лимитом 64 KiB; runner проверяет его тип, флаги и пустоту. Podman 4.9.3 не поддерживает настройку `nr_inodes`, поэтому отдельный предел числа inode не заявляется. Общий лимит памяти 256 MiB (без swap) ограничивает ресурсы, учитываемые memory cgroup; атакующий тест проверяет массовое создание пустых файлов и сверяет пик памяти с лимитом. Заданы также CPU, pids, nofile и core limits. Backend требует rootless systemd cgroup v2 и наличие нужных controllers; встроенный runner проверяет, что лимиты реально действуют внутри контейнера до импорта теста.
5. Контейнер запускается с UID 65534 в rootless user namespace, без Linux capabilities, с `no-new-privileges` и seccomp. Host stdin закрыт. Python стартует с `-I -S`, чтобы не запускать пользовательские или образные `.pth`/`sitecustomize`; runner проверяет, что он единственный поток, и устанавливает Landlock с ABI 3+ до импорта pytest и теста: чтение разрешено в контейнерном rootfs, запись — только в четыре ограниченных tmpfs. Неподдерживаемое ядро отклоняется до импорта. AppArmor может добавлять защиту, но rootless Podman не всегда может установить его профиль.
6. После теста runner убивает дочерние процессы, а хостовая сторона независимо останавливает, удаляет и проверяет отсутствие контейнера. На timeout сначала посылается KILL контейнеру, затем завершается клиент.
7. API принимает локальный `sha256:<64 hex>` image ID, сверяет переданное подтверждение и метку профиля, запускает с `--pull=never`. Совпадение ID, метка и закреплённые зависимости **не доказывают источник сборки**. Для допуска нужна проверяемая подпись/attestation, привязанная к этому репозиторию и доверенному workflow. GitHub Artifact Attestations для private repositories доступны только на Enterprise Cloud; публичная Sigstore подпись раскрыла бы идентичность закрытого репозитория в публичном журнале. Поэтому provenance пока не подтверждён и не считается закрытым. Containerfile использует базовый образ по digest и Python-зависимости с SHA256-хешами; загрузка образа никогда не выполняется во время запуска теста. См. [GitHub Artifact Attestations](https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/use-artifact-attestations) и [Sigstore OIDC identity](https://github.com/sigstore/docs/blob/main/content/en/certificate_authority/oidc-in-fulcio.md).
8. Windows и macOS пока всегда возвращают `sandbox_unavailable`; локальные pytest и trusted runner не являются fallback.

## Обязательные проверки допуска

Linux attack suite в `tests/test_sandbox_attacks.py` проверяет следующие попытки; job `sandbox-linux` обязана пройти, прежде чем Linux будет считаться поддерживаемой:

- читать и менять синтетический файл хоста, переданный только родительскому тесту, в том числе через внедрённый пользовательский `mounts.conf`;
- читать переданные Podman host `/etc/hosts` или `/etc/resolv.conf`;
- получить хостовое монтирование через системный OCI hook либо через том, объявленный образом; Linux CI устанавливает precreate hook, который пытается подключить синтетический хостовый секрет;
- через отдельный тестовый runtime-wrapper заменить только mount source `/work` на другой read-only каталог с синтетическим соседним секретом; runner должен отказать до импорта теста;
- исполнить `conftest.py` из исходной папки либо прочитать host environment;
- подключиться к host loopback или внешнему TEST-NET адресу;
- породить процессы сверх pids limit и оставить detached child при timeout;
- превысить лимиты CPU, памяти, файловых дескрипторов, заполнить tmpfs байтами и создавать пустые файлы до отказа либо остановки дочернего процесса;
- передать symlink или `..`-путь вместо теста и обойти выбранный корень;
- заменить файл после предварительного просмотра и выполнить байты, чей SHA-256 не совпадает с подтверждённым.

Перед импортом теста встроенный runner сверяет действующие CPU/memory/pids/no-swap/nofile, seccomp, no-new-privileges, uid, сетевые интерфейсы, mount flags, размер tmpfs и readonly staging. Он не заявляет отдельный лимит количества inode. На Windows/macOS и при отсутствующем runtime, неверной конфигурации, image digest или нехватке ресурсов API должен отказать без перехода к `run_trusted_test` или локальному запуску теста.

Если команды Podman для остановки или удаления завершаются ошибкой/таймаутом, результат становится `runner_error` с неизвестным статусом. Это не доказывает, что процесс контейнера остановлен; вызывающее приложение должно показать оператору предупреждение и проверить `podman ps --all`. При сбое самого runtime API не может гарантировать очистку, поэтому этот случай остаётся частью review и не допускает включение по умолчанию.

## Текущий результат проверки

В разработческой Windows-среде `docker`, `podman` и Linux-дистрибутива WSL отсутствуют. Локальные boundary-тесты проверяют отказ по умолчанию и ограничения пути; Linux attack suite в Windows пропускается. Run #121 указал на неподдерживаемый `nr_inodes`; Linux jobs #122–#127 после его удаления всё ещё завершаются общей ошибкой настройки mount. Run #128 выдал `phase=complete;category=none`; runs #129–#135 выявили непредусмотренные mount-точки, и run #135 отнёс их к `sysfs_dev_block`. Runner теперь уточняет корневую или вложенную точку без вывода пути; Linux suite пока не прошёл. Windows и Python jobs прошли; macOS CLI job остаётся в очереди. Успешная проверка attack suite пока не подтверждена. Windows CLI job прошёл; macOS job остаётся в очереди, поэтому её проверка не подтверждена. Runtime и WSL-дистрибутив локально не устанавливались.

## Справочные материалы по платформам

- [Безопасность Docker Engine](https://docs.docker.com/engine/security/) — права daemon, capabilities и rootless/user namespaces.
- [Podman `run`](https://docs.podman.io/en/stable/markdown/podman-run.1.html) и [Podman `info`](https://docs.podman.io/en/stable/markdown/podman-info.1.html) — параметры сетей, readonly mounts, resource limits, rootless и seccomp. [Документация Podman 4.9.3](https://docs.podman.io/en/v4.9.3/markdown/podman-run.1.html) перечисляет пути, скрываемые или переводимые в read-only по умолчанию.
- [Windows Sandbox](https://learn.microsoft.com/en-us/windows/security/threat-protection/windows-sandbox/windows-sandbox-overview) и [настройка сети и папок](https://learn.microsoft.com/en-us/windows/security/application-security/application-isolation/windows-sandbox/windows-sandbox-configure-using-wsb-file) — отдельная среда, сеть и отображаемые папки требуют явной настройки.
- [Apple Virtualization framework](https://developer.apple.com/documentation/virtualization) — платформенный механизм виртуальных машин macOS; применимость и entitlement нужно проверять отдельно.
- [Linux seccomp](https://docs.kernel.org/userspace-api/seccomp_filter.html), [Landlock](https://docs.kernel.org/userspace-api/landlock.html) и [cgroups v2](https://docs.kernel.org/admin-guide/cgroup-v2.html) — системные механизмы, которые требуют корректной совместной настройки и атакующих проверок.
