# Модель угроз: запуск недоверенных тестов

Статус: экспериментальный fail-closed backend и атакующие тесты подготовлены для Linux с rootless Podman. Последний полный run до добавления provenance-кода — [#50174186821](https://github.com/sulvare/FaultWeft/actions/runs/50174186821) для sandbox-ветки; он прошёл Linux attack suite, Python 3.11/3.12 и Windows/macOS CLI. Текущий diff добавляет проверку происхождения и требует нового CI run. Атакующий набор проверяет ограничения сети, файловой системы, процессов, времени и памяти. `Landlock` разрешает запись только во временные каталоги и `/dev/shm`, а также в проверенный `/dev/null` как безопасный вывод для дочерних процессов; тест подтверждает, что запись в `/dev/urandom` остаётся запрещена. `/dev/null` (1:3), `/dev/random` (1:8), `/dev/urandom` (1:9), `/dev/zero` (1:5), маскированные `/dev/full` и `/dev/tty` проверяются по ожидаемому типу и номеру устройства. `/dev/hugepages` проверяется как пустой read-only tmpfs с `notmpcopyup`; неизвестные mounts запрещены. SHA-256-манифест связывает содержимое staging-дерева. Проверка production provenance и итоговое независимое security review ещё не закрыты; backend остаётся выключенным (`SANDBOX_BACKEND_VERIFIED = False`). Контейнер разделяет ядро с хостом и не является отдельной виртуальной машиной.

## Объект защиты и граница доверия

Недоверенный Python-тест, его импорты, `conftest.py`, pytest-конфигурация и запускаемые им дочерние процессы считаются враждебным кодом. Одного выбора папки пользователем недостаточно, чтобы считать содержимое доверенным.

Модель защищает от кода теста внутри контейнера, но не от другого процесса с тем же host UID или от подменённого runtime: такой процесс может управлять staging-файлами и запуском на хосте. Закрытый каталог staging и read-only mount уменьшают риск для обычного запуска, но не являются защитой от атакующего с теми же правами пользователя.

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
2. Staging создаётся в закрытой временной папке; файлы доступны контейнеру только для чтения. Перед запуском хост и runner сравнивают SHA-256-манифест дерева `/work`: относительные пути, типы и права, размеры и SHA-256 каждого файла. Лишние файлы, symlink, hardlink и специальные файлы отклоняются до импорта; проверка типа каталога, устройства и read-only mount остаётся обязательной. Домашняя папка, рабочая копия, Podman socket, host env и секреты не монтируются и не передаются.
3. `--network=none` создаёт отдельный сетевой namespace без сетевых интерфейсов кроме loopback и без маршрутов. Пустой `mounts.conf` отключает автоматические монтирования из системных и пользовательских файлов. Для OCI hooks используется отдельный пустой каталог в закрытой временной папке; путь передаётся через явный `--hooks-dir` ([Podman 4.9.3](https://docs.podman.io/en/v4.9.3/markdown/podman.1.html)). Run #113 подтвердил, что установленный CI precreate hook при таком вызове не выполнялся. CDI-устройства не запрашиваются: фиксированная команда не передаёт `--device`, а конфигурация устройств пуста. `image_volume_mode=ignore` и `--image-volume=ignore` отключают тома, объявленные образом. Runner отклоняет неизвестные точки монтирования. `no_hosts` и `host_containers_internal_ip=none` отключают host mappings. `/etc/resolv.conf` перекрывается пустым read-only файлом из staging, а runner проверяет его содержимое и mount flags.
4. Root filesystem только для чтения; `/tmp`, `/var/tmp`, `/run` и `/dev/shm` — отдельные tmpfs с фиксированными лимитами размера. `/dev/hugepages` перекрывается пустым read-only tmpfs с лимитом 64 KiB и `notmpcopyup`, чтобы содержимое исходного каталога не копировалось в маску; runner проверяет его тип, флаги и пустоту. Podman 4.9.3 не поддерживает настройку `nr_inodes`, поэтому отдельный предел числа inode не заявляется. Общий лимит памяти 256 MiB (без swap) ограничивает ресурсы, учитываемые memory cgroup; атакующий тест проверяет массовое создание пустых файлов и сверяет пик памяти с лимитом. Заданы также CPU, pids, nofile и core limits. Backend требует rootless systemd cgroup v2 и наличие нужных controllers; встроенный runner проверяет, что лимиты реально действуют внутри контейнера до импорта теста.
5. Контейнер запускается с UID 65534 в rootless user namespace, без Linux capabilities, с `no-new-privileges` и seccomp. Host stdin закрыт. Python стартует с `-I -S`, чтобы не запускать пользовательские или образные `.pth`/`sitecustomize`; runner проверяет, что он единственный поток, и устанавливает Landlock с ABI 3+ до импорта pytest и теста: чтение разрешено в контейнерном rootfs, запись — только в четыре ограниченных tmpfs. Неподдерживаемое ядро отклоняется до импорта. AppArmor может добавлять защиту, но rootless Podman не всегда может установить его профиль.
6. После теста runner убивает дочерние процессы, а хостовая сторона независимо останавливает, удаляет и проверяет отсутствие контейнера. На timeout сначала посылается KILL контейнеру, затем завершается клиент.
7. API принимает локальный `sha256:<64 hex>` image ID, сверяет переданное подтверждение и метку профиля, запускает с `--pull=never`. Совпадение ID, метка и закреплённые зависимости **не доказывают источник сборки**. Для допуска обязательна подпись, связывающая образ с проверенным исходным commit.

### Бесплатный путь provenance без Enterprise Cloud

Платный план для этого не нужен. Реализованы сбор OCI-архива и statement в Linux CI, офлайн-подписант Ed25519, verifier и негативные тесты. CI для проверки подписывает точный архив временным тестовым ключом; этот ключ не закрепляется и не является production trust root. В production ключ пока не закреплён, поэтому backend остаётся выключенным.

1. После успешного Linux attack suite CI загружает в private Actions artifact точный OCI archive и канонический statement на 30 дней. Statement связывает repo, commit, Actions run ID, workflow ref, локальный image ID и SHA-256 архива, Containerfile и `sandbox/requirements.txt`. Запуск атакующих тестов использует этот же archive, подписанный временным ключом только для проверки verifier.
2. Владелец скачивает оба файла из успешного CI run и вручную проверяет commit, workflow и хеши файлов сборки. Если проверка не пройдена, он не подписывает артефакт. Успешный run сам по себе не является доверенной подписью.
3. Владелец сверяет run ID и commit, а подписант сверяет их ещё раз и проверяет локальные копии OCI archive, Containerfile и requirements перед подписью: `python scripts/sign_sandbox_provenance.py sign --statement faultweft-sandbox-provenance.json --archive faultweft-sandbox.oci --containerfile sandbox/Containerfile --requirements sandbox/requirements.txt --expected-commit COMMIT_SHA --expected-run-id RUN_ID --private-key PRIVATE.pem --signature faultweft-sandbox-provenance.sig`. Закрытый ключ хранится вне репозитория и не передаётся Codex, GitHub Actions или недоверенному тесту.
4. Публичный ключ fingerprint-командой `python scripts/sign_sandbox_provenance.py fingerprint --public-key PUBLIC.pem` проверяется через отдельный канал; только затем публичный ключ можно закрепить в коде. Пока `TRUSTED_SANDBOX_PUBLIC_KEY_PEM` равно `None`, production verifier всегда отказывает.
5. Перед Podman verifier проверяет canonical JSON, подпись, repo/workflow, digest архива, image ID и хеши Containerfile/requirements. Недостающая, неверная или несовпадающая подпись означает отказ. При необходимости образ импортируется из уже проверенного локального archive; `podman run` использует `--pull=never`.
6. Только после полного Linux attack suite на артефакте, подписанном владельцем, и финального независимого security review допустимо обсуждать включение backend. Успешная подпись удостоверяет решение владельца; она не делает неподписанные сборки доверенными автоматически.

Этот путь использует текущие private GitHub Actions artifacts в пределах действующих лимитов хранения и CI, без покупки Enterprise. Встроенные GitHub Artifact Attestations для private repositories требуют Enterprise Cloud; публичная Sigstore подпись также не подходит, потому что раскрывает идентичность репозитория в публичном журнале. См. [GitHub Artifact Attestations](https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/use-artifact-attestations) и [Sigstore OIDC identity](https://github.com/sigstore/docs/blob/main/content/en/certificate_authority/oidc-in-fulcio.md).

Containerfile использует базовый образ по digest и Python-зависимости с SHA256-хешами; загрузка образа никогда не выполняется во время запуска теста.
7. Windows и macOS пока всегда возвращают `sandbox_unavailable`; локальные pytest и trusted runner не являются fallback.

## Обязательные проверки допуска

Linux attack suite в `tests/test_sandbox_attacks.py` проверяет следующие попытки; job `sandbox-linux` обязана пройти, прежде чем Linux будет считаться поддерживаемой:

- читать и менять синтетический файл хоста, переданный только родительскому тесту, в том числе через внедрённый пользовательский `mounts.conf`;
- читать переданные Podman host `/etc/hosts` или `/etc/resolv.conf`;
- получить хостовое монтирование через системный OCI hook либо через том, объявленный образом; Linux CI устанавливает precreate hook, который пытается подключить синтетический хостовый секрет;
- через отдельный тестовый runtime-wrapper заменить mount source `/work` на другой read-only каталог с синтетическим соседним секретом; runner до импорта сверяет ограниченный манифест путей, типов, прав, размеров и SHA-256 файлов и отклоняет лишние файлы, ссылки и специальные файлы;
- исполнить `conftest.py` из исходной папки либо прочитать host environment;
- подключиться к host loopback или внешнему TEST-NET адресу;
- породить процессы сверх pids limit и оставить detached child при timeout;
- превысить лимиты CPU, памяти, файловых дескрипторов, заполнить tmpfs байтами и создавать пустые файлы до отказа либо остановки дочернего процесса;
- передать symlink или `..`-путь вместо теста и обойти выбранный корень;
- заменить файл после предварительного просмотра и выполнить байты, чей SHA-256 не совпадает с подтверждённым.

Перед импортом теста встроенный runner сверяет действующие CPU/memory/pids/no-swap/nofile, seccomp, no-new-privileges, uid, сетевые интерфейсы, mount flags, размер tmpfs, readonly staging, ожидаемое устройство и SHA-256-манифест полного staging-дерева. Манифест ограничен по числу файлов/записей, глубине и суммарному размеру; сверяются относительные пути, типы, права, размеры и содержимое. Он подтверждает состав данных, доступных тесту, а не физическую идентичность каталога или защиту от другого процесса с тем же UID. Отдельный лимит числа inode не заявляется. На Windows/macOS и при отсутствующем runtime, неверной конфигурации, image digest или нехватке ресурсов API должен отказать без перехода к `run_trusted_test` или локальному запуску теста.

Если команды Podman для остановки или удаления завершаются ошибкой/таймаутом, результат становится `runner_error` с неизвестным статусом. Это не доказывает, что процесс контейнера остановлен; вызывающее приложение должно показать оператору предупреждение и проверить `podman ps --all`. При сбое самого runtime API не может гарантировать очистку, поэтому этот случай остаётся частью review и не допускает включение по умолчанию.

В разработческой Windows-среде `docker`, `podman` и Linux-дистрибутива WSL отсутствуют. Локальные boundary/provenance-тесты проверяют отказ по умолчанию и корректность verifier; Linux attack suite в Windows пропускается. Последний полный результат до provenance-кода — run [#50174186821](https://github.com/sulvare/FaultWeft/actions/runs/50174186821), все job прошли. Новый diff ещё не прогнан в GitHub Actions, production key не закреплён и security review не выполнен; `SANDBOX_BACKEND_VERIFIED = False`, Windows/macOS backend не включён.
## Справочные материалы по платформам

- [Безопасность Docker Engine](https://docs.docker.com/engine/security/) — права daemon, capabilities и rootless/user namespaces.
- [Podman `run`](https://docs.podman.io/en/stable/markdown/podman-run.1.html) и [Podman `info`](https://docs.podman.io/en/stable/markdown/podman-info.1.html) — параметры сетей, readonly mounts, resource limits, rootless и seccomp. [Документация Podman 4.9.3](https://docs.podman.io/en/v4.9.3/markdown/podman-run.1.html) перечисляет пути, скрываемые или переводимые в read-only по умолчанию.
- [Windows Sandbox](https://learn.microsoft.com/en-us/windows/security/threat-protection/windows-sandbox/windows-sandbox-overview) и [настройка сети и папок](https://learn.microsoft.com/en-us/windows/security/application-security/application-isolation/windows-sandbox/windows-sandbox-configure-using-wsb-file) — отдельная среда, сеть и отображаемые папки требуют явной настройки.
- [Apple Virtualization framework](https://developer.apple.com/documentation/virtualization) — платформенный механизм виртуальных машин macOS; применимость и entitlement нужно проверять отдельно.
- [Linux seccomp](https://docs.kernel.org/userspace-api/seccomp_filter.html), [Landlock](https://docs.kernel.org/userspace-api/landlock.html) и [cgroups v2](https://docs.kernel.org/admin-guide/cgroup-v2.html) — системные механизмы, которые требуют корректной совместной настройки и атакующих проверок.
