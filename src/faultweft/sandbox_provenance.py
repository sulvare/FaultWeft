"""Offline verification for signed, exported sandbox image artifacts."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROVENANCE_TYPE = "faultweft.sandbox-image-provenance/v1"
PROVENANCE_REPOSITORY = "sulvare/FaultWeft"
PROVENANCE_WORKFLOW = ".github/workflows/ci.yml"
PROVENANCE_ARCHIVE_NAME = "faultweft-sandbox.oci"
MAX_PROVENANCE_STATEMENT_BYTES = 64 * 1024
MAX_PROVENANCE_PUBLIC_KEY_BYTES = 8 * 1024
MAX_PROVENANCE_ARCHIVE_BYTES = 2 * 1024 * 1024 * 1024
_SHA256 = re.compile(r"\A[0-9a-f]{64}\Z")
_IMAGE_ID = re.compile(r"\Asha256:[0-9a-f]{64}\Z")
_COMMIT = re.compile(r"\A[0-9a-f]{40}\Z")


@dataclass(frozen=True, slots=True)
class SandboxImageProvenance:
    """Paths to one signed OCI archive and its independently pinned public key."""

    archive_path: Path
    statement_path: Path
    signature_path: Path
    public_key_path: Path


def verify_sandbox_image_provenance(
    provenance: SandboxImageProvenance,
    *,
    expected_image_id: str,
    trusted_public_key_sha256: str | None,
) -> bool:
    """Verify canonical metadata, archive digest, key pin, and Ed25519 signature.

    The key fingerprint must be pinned out of band. Missing fingerprints fail
    closed, so a repository or workflow change cannot silently choose a key.
    """
    if sys.platform != "linux" or trusted_public_key_sha256 is None:
        return False
    if _SHA256.fullmatch(trusted_public_key_sha256) is None:
        return False
    if _IMAGE_ID.fullmatch(expected_image_id) is None:
        return False

    try:
        statement_bytes = _read_regular_file(
            provenance.statement_path, MAX_PROVENANCE_STATEMENT_BYTES
        )
        signature = _read_regular_file(provenance.signature_path, 64)
        public_key = _read_regular_file(provenance.public_key_path, MAX_PROVENANCE_PUBLIC_KEY_BYTES)
        if len(signature) != 64:
            return False
        if hashlib.sha256(public_key).hexdigest() != trusted_public_key_sha256:
            return False

        statement = json.loads(statement_bytes, object_pairs_hook=_unique_object)
        if not isinstance(statement, dict) or not _valid_statement(statement):
            return False
        canonical_statement = json.dumps(
            statement, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        if canonical_statement != statement_bytes:
            return False
        if statement["image_id"] != expected_image_id:
            return False
        if _hash_regular_file(provenance.archive_path) != statement["archive_sha256"]:
            return False

        openssl = shutil.which("openssl")
        if openssl is None:
            return False
        with tempfile.TemporaryDirectory(prefix="faultweft-provenance-") as temp_name:
            temp_root = Path(temp_name)
            statement_file = temp_root / "statement.json"
            signature_file = temp_root / "statement.sig"
            public_key_file = temp_root / "trusted-public-key.pem"
            for path, content in (
                (statement_file, statement_bytes),
                (signature_file, signature),
                (public_key_file, public_key),
            ):
                path.write_bytes(content)
                path.chmod(0o400)
            try:
                result = subprocess.run(
                    [
                        openssl,
                        "pkeyutl",
                        "-verify",
                        "-pubin",
                        "-inkey",
                        str(public_key_file),
                        "-rawin",
                        "-in",
                        str(statement_file),
                        "-sigfile",
                        str(signature_file),
                    ],
                    capture_output=True,
                    check=False,
                    close_fds=True,
                    env={"PATH": os.environ.get("PATH", "")},
                    shell=False,
                    timeout=10,
                )
            except (OSError, subprocess.SubprocessError):
                return False
        return result.returncode == 0
    except (OSError, TypeError, ValueError, UnicodeError, json.JSONDecodeError):
        return False


def _read_regular_file(path: Path, maximum_bytes: int) -> bytes:
    if not isinstance(path, Path):
        raise TypeError("provenance paths must be Path values")
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
    descriptor = os.open(path, flags)
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > maximum_bytes:
            raise ValueError("provenance file is not a bounded regular file")
        content = bytearray()
        while len(content) <= maximum_bytes:
            chunk = os.read(descriptor, min(64 * 1024, maximum_bytes + 1 - len(content)))
            if not chunk:
                break
            content.extend(chunk)
        if len(content) > maximum_bytes:
            raise ValueError("provenance file exceeded its size limit")
        return bytes(content)
    finally:
        os.close(descriptor)


def _hash_regular_file(path: Path) -> str:
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
    descriptor = os.open(path, flags)
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_PROVENANCE_ARCHIVE_BYTES:
            raise ValueError("OCI archive is not a bounded regular file")
        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_PROVENANCE_ARCHIVE_BYTES:
                raise ValueError("OCI archive exceeded its size limit")
            digest.update(chunk)
        after = os.fstat(descriptor)
        if (
            total != before.st_size
            or before.st_ino != after.st_ino
            or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
            or before.st_ctime_ns != after.st_ctime_ns
        ):
            raise ValueError("OCI archive changed while hashing")
        return digest.hexdigest()
    finally:
        os.close(descriptor)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate provenance field")
        result[key] = value
    return result


def _valid_statement(statement: dict[str, Any]) -> bool:
    required = {
        "type",
        "repository",
        "commit",
        "workflow_path",
        "workflow_ref",
        "run_id",
        "run_attempt",
        "archive_format",
        "archive_file",
        "archive_sha256",
        "image_id",
        "containerfile_sha256",
        "requirements_sha256",
        "workflow_sha256",
    }
    if set(statement) != required:
        return False
    if any(not isinstance(statement[key], str) for key in required):
        return False
    workflow_ref = statement["workflow_ref"]
    return (
        statement["type"] == PROVENANCE_TYPE
        and statement["repository"] == PROVENANCE_REPOSITORY
        and _COMMIT.fullmatch(statement["commit"]) is not None
        and statement["workflow_path"] == PROVENANCE_WORKFLOW
        and workflow_ref.startswith(f"{PROVENANCE_REPOSITORY}/{PROVENANCE_WORKFLOW}@refs/")
        and len(workflow_ref) <= 512
        and all(character.isprintable() for character in workflow_ref)
        and statement["run_id"].isdigit()
        and statement["run_attempt"].isdigit()
        and statement["archive_format"] == "oci-archive"
        and statement["archive_file"] == PROVENANCE_ARCHIVE_NAME
        and _SHA256.fullmatch(statement["archive_sha256"]) is not None
        and _IMAGE_ID.fullmatch(statement["image_id"]) is not None
        and _SHA256.fullmatch(statement["containerfile_sha256"]) is not None
        and _SHA256.fullmatch(statement["requirements_sha256"]) is not None
        and _SHA256.fullmatch(statement["workflow_sha256"]) is not None
    )
