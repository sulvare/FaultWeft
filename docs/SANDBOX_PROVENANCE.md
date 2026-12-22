# Provenance песочницы без платных GitHub attestations

## Статус

Linux CI собирает OCI-архив, загружает его обратно в Podman и проверяет именно загруженный образ. После успешных атакующих тестов workflow помещает в приватный Actions artifact архив `faultweft-sandbox.oci` и канонический `build-statement.json`. Statement связывает digest архива, image ID, репозиторий, исходный commit, workflow/run и SHA-256 Containerfile, requirements и workflow.

В CI используется временный Ed25519 ключ только для проверки verifier. Его публичный ключ и подпись не загружаются в artifact. Это не production trust key. `SANDBOX_PROVENANCE_TRUSTED_KEY_SHA256` пока равен `None`, поэтому production-проверка подписи всегда отказывает; `SANDBOX_BACKEND_VERIFIED` также остаётся `False`.

## Действия владельца

1. Скачать artifact только из полностью успешного CI run. Сверить commit, workflow и run ID со страницей GitHub, проверить изменения `sandbox/Containerfile`, `sandbox/requirements.txt` и `.github/workflows/ci.yml`. Не подписывать artifact из неуспешного или непроверенного запуска.
2. Использовать отдельный локальный Ed25519 ключ. Если ключа ещё нет, создать его OpenSSL; хранить private key вне репозитория и не добавлять в GitHub secrets. Не присылать private key в чат.
3. Подписать точные байты `build-statement.json`:

   ```sh
   openssl pkeyutl -sign -rawin -inkey /path/outside/repository/faultweft-private.pem -in build-statement.json -out build-statement.sig
   ```

4. Получить fingerprint ровно того PEM-файла, который будет передан verifier:

   ```sh
   python -c "import hashlib,pathlib; print(hashlib.sha256(pathlib.Path('faultweft-public.pem').read_bytes()).hexdigest())"
   ```

   Сверить fingerprint по отдельному каналу и только после этого закрепить его в коде как `SANDBOX_PROVENANCE_TRUSTED_KEY_SHA256`. Самостоятельное чтение fingerprint из того же artifact не устанавливает доверие к ключу.
5. Проверить подпись локально:

   ```sh
   openssl pkeyutl -verify -pubin -inkey faultweft-public.pem -rawin -in build-statement.json -sigfile build-statement.sig
   ```

После привязки публичного ключа и отдельного security review владелец может принять решение о gate. До этого API должен отказывать. Ни image ID, ни label, ни одноразовый CI ключ сами по себе не подтверждают доверенное происхождение.

## Что проверяет FaultWeft

Verifier требует точный канонический JSON, ожидаемые repository/workflow/schema, совпадение image ID и SHA-256 OCI-архива, валидную Ed25519 подпись и закреплённый fingerprint публичного ключа. Отсутствующий ключевой pin, подпись, поле, несовпадение или недоступный OpenSSL означает отказ до Podman. CI после сохранения архива удаляет исходную ссылку, загружает архив через Podman и сверяет загруженный image ID перед атакующими тестами.

API принимает `SandboxImageProvenance` с локальными путями к OCI archive, statement, detached signature и PEM public key. Private key API никогда не нужен. Сам факт успешного verifier не снимает `SANDBOX_BACKEND_VERIFIED`; сначала нужны owner-pinned fingerprint и независимое security review.
