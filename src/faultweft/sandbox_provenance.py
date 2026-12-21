"""Offline Ed25519 provenance checks for the experimental sandbox image."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any

STATEMENT_VERSION = 1
EXPECTED_REPOSITORY = "sulvare/FaultWeft"
EXPECTED_WORKFLOW = ".github/workflows/ci.yml"
MAX_STATEMENT_BYTES = 16 * 1024
MAX_SIGNATURE_BYTES = 128
MAX_IMAGE_ARCHIVE_BYTES = 8 * 1024 * 1024 * 1024
_SHA256 = re.compile(r"\A[0-9a-f]{64}\Z")
_COMMIT = re.compile(r"\A[0-9a-f]{40,64}\Z")
_RUN_ID = re.compile(r"\A[1-9][0-9]{0,19}\Z")
_IMAGE_ID = re.compile(r"\Asha256:[0-9a-f]{64}\Z")

# Set only after the project owner verifies this key's fingerprint out of band.
# A caller cannot provide or override the production trust root.
TRUSTED_SANDBOX_PUBLIC_KEY_PEM: bytes | None = None

_STATEMENT_FIELDS = frozenset(
    {
        "version",
        "repository",
        "commit",
        "run_id",
        "workflow",
        "workflow_ref",
        "image_id",
        "image_archive_sha256",
        "containerfile_sha256",
        "requirements_sha256",
    }
)


def canonical_statement_bytes(statement: dict[str, Any]) -> bytes:
    """Return the one byte representation that is signed and verified."""
    return json.dumps(
        statement,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("ascii")


def verify_image_provenance(
    archive_path: str | Path | None,
    statement_path: str | Path | None,
    signature_path: str | Path | None,
    *,
    image_id: str,
) -> bool:
    """Verify the signed build statement and exact OCI archive before Podman."""
    public_key_pem = TRUSTED_SANDBOX_PUBLIC_KEY_PEM
    if public_key_pem is None or not isinstance(image_id, str) or not _IMAGE_ID.fullmatch(image_id):
        return False
    if archive_path is None or statement_path is None or signature_path is None:
        return False

    try:
        statement_bytes = _read_regular_file(statement_path, MAX_STATEMENT_BYTES)
        signature = _read_regular_file(signature_path, MAX_SIGNATURE_BYTES)
        if len(signature) != 64:
            return False
        statement = json.loads(statement_bytes)
        if not isinstance(statement, dict) or set(statement) != _STATEMENT_FIELDS:
            return False
        if canonical_statement_bytes(statement) != statement_bytes:
            return False
        if not _valid_statement(statement, image_id):
            return False
        if _hash_regular_file(archive_path) != statement["image_archive_sha256"]:
            return False

        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        public_key = serialization.load_pem_public_key(public_key_pem)
        if not isinstance(public_key, Ed25519PublicKey):
            return False
        try:
            public_key.verify(signature, statement_bytes)
        except InvalidSignature:
            return False
        return True
    except (ImportError, OSError, ValueError, TypeError, UnicodeError, json.JSONDecodeError):
        return False


def sign_statement_file(
    statement_path: str | Path,
    private_key_path: str | Path,
    signature_path: str | Path,
    *,
    archive_path: str | Path,
    containerfile_path: str | Path,
    requirements_path: str | Path,
    expected_commit: str,
    expected_run_id: str,
) -> None:
    """Sign a canonical CI statement with an offline Ed25519 PEM key."""
    statement_bytes = _read_regular_file(statement_path, MAX_STATEMENT_BYTES)
    statement = json.loads(statement_bytes)
    if (
        not isinstance(statement, dict)
        or set(statement) != _STATEMENT_FIELDS
        or canonical_statement_bytes(statement) != statement_bytes
        or not _valid_statement(statement, statement["image_id"])
        or statement["commit"] != expected_commit
        or statement["run_id"] != expected_run_id
        or _hash_regular_file(archive_path) != statement["image_archive_sha256"]
        or _hash_regular_file(containerfile_path) != statement["containerfile_sha256"]
        or _hash_regular_file(requirements_path) != statement["requirements_sha256"]
    ):
        raise ValueError("Build statement or reviewed artifact hashes do not match.")

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    private_key_bytes = _read_regular_file(private_key_path, 16 * 1024)
    private_key = serialization.load_pem_private_key(private_key_bytes, password=None)
    if not isinstance(private_key, Ed25519PrivateKey):
        raise ValueError("The offline key must be an unencrypted Ed25519 PEM key.")

    output_path = Path(signature_path)
    descriptor = os.open(
        output_path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    with os.fdopen(descriptor, "wb") as output:
        output.write(private_key.sign(statement_bytes))


def public_key_fingerprint(public_key_pem: bytes) -> str:
    """Return a SHA-256 fingerprint suitable for out-of-band comparison."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    public_key = serialization.load_pem_public_key(public_key_pem)
    if not isinstance(public_key, Ed25519PublicKey):
        raise ValueError("The public key must use Ed25519.")
    der = public_key.public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return hashlib.sha256(der).hexdigest()


def _valid_statement(statement: dict[str, Any], image_id: str) -> bool:
    if type(statement.get("version")) is not int or statement.get("version") != STATEMENT_VERSION:
        return False
    repository = statement.get("repository")
    workflow_ref = statement.get("workflow_ref")
    commit = statement.get("commit")
    run_id = statement.get("run_id")
    return (
        repository == EXPECTED_REPOSITORY
        and statement.get("workflow") == EXPECTED_WORKFLOW
        and isinstance(workflow_ref, str)
        and workflow_ref.startswith(f"{EXPECTED_REPOSITORY}/{EXPECTED_WORKFLOW}@")
        and isinstance(commit, str)
        and _COMMIT.fullmatch(commit) is not None
        and isinstance(run_id, str)
        and _RUN_ID.fullmatch(run_id) is not None
        and statement.get("image_id") == image_id
        and all(
            isinstance(statement.get(field), str) and _SHA256.fullmatch(statement[field])
            for field in ("image_archive_sha256", "containerfile_sha256", "requirements_sha256")
        )
    )


def _open_regular_file(path: str | Path) -> tuple[int, os.stat_result]:
    descriptor = os.open(
        path,
        os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
    )
    details = os.fstat(descriptor)
    if not stat.S_ISREG(details.st_mode):
        os.close(descriptor)
        raise ValueError("provenance inputs must be regular files")
    return descriptor, details


def _read_regular_file(path: str | Path, limit: int) -> bytes:
    descriptor, details = _open_regular_file(path)
    if details.st_size > limit:
        os.close(descriptor)
        raise ValueError("provenance input exceeds its size limit")
    with os.fdopen(descriptor, "rb") as source:
        content = source.read(limit + 1)
        after = os.fstat(source.fileno())
    if _file_version(details) != _file_version(after) or len(content) != details.st_size:
        raise ValueError("provenance input changed while it was read")
    if len(content) > limit:
        raise ValueError("provenance input exceeds its size limit")
    return content


def _hash_regular_file(path: str | Path) -> str:
    descriptor, details = _open_regular_file(path)
    if details.st_size > MAX_IMAGE_ARCHIVE_BYTES:
        os.close(descriptor)
        raise ValueError("sandbox image archive exceeds its size limit")
    digest = hashlib.sha256()
    total = 0
    with os.fdopen(descriptor, "rb") as source:
        while chunk := source.read(1024 * 1024):
            total += len(chunk)
            if total > MAX_IMAGE_ARCHIVE_BYTES:
                raise ValueError("sandbox image archive exceeds its size limit")
            digest.update(chunk)
        after = os.fstat(source.fileno())
    if total != details.st_size or _file_version(details) != _file_version(after):
        raise ValueError("sandbox image archive changed while it was hashed")
    return digest.hexdigest()


def _file_version(details: os.stat_result) -> tuple[int, int, int, int, int]:
    return (
        details.st_dev,
        details.st_ino,
        details.st_size,
        details.st_mtime_ns,
        details.st_ctime_ns,
    )
