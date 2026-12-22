from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from faultweft.sandbox_provenance import (
    PROVENANCE_ARCHIVE_NAME,
    PROVENANCE_REPOSITORY,
    PROVENANCE_TYPE,
    PROVENANCE_WORKFLOW,
    SandboxImageProvenance,
    verify_sandbox_image_provenance,
)

IMAGE_ID = "sha256:" + "a" * 64


@unittest.skipUnless(
    sys.platform == "linux" and shutil.which("openssl"),
    "requires Linux and OpenSSL for Ed25519 provenance tests",
)
class SandboxProvenanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temp = tempfile.TemporaryDirectory(prefix="faultweft-provenance-test-")
        cls.root = Path(cls.temp.name)
        cls.private_key = cls.root / "test-private-key.pem"
        cls.public_key = cls.root / "test-public-key.pem"
        subprocess.run(
            [
                shutil.which("openssl") or "openssl",
                "genpkey",
                "-algorithm",
                "Ed25519",
                "-out",
                str(cls.private_key),
            ],
            check=True,
            capture_output=True,
            timeout=10,
        )
        subprocess.run(
            [
                shutil.which("openssl") or "openssl",
                "pkey",
                "-in",
                str(cls.private_key),
                "-pubout",
                "-out",
                str(cls.public_key),
            ],
            check=True,
            capture_output=True,
            timeout=10,
        )
        cls.public_key_sha256 = hashlib.sha256(cls.public_key.read_bytes()).hexdigest()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temp.cleanup()

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="faultweft-provenance-case-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def create_bundle(self, *, change: dict[str, str] | None = None):
        archive = self.root / PROVENANCE_ARCHIVE_NAME
        archive.write_bytes(b"synthetic OCI archive bytes")
        statement: dict[str, str] = {
            "type": PROVENANCE_TYPE,
            "repository": PROVENANCE_REPOSITORY,
            "commit": "b" * 40,
            "workflow_path": PROVENANCE_WORKFLOW,
            "workflow_ref": f"{PROVENANCE_REPOSITORY}/{PROVENANCE_WORKFLOW}@refs/heads/main",
            "run_id": "123456789",
            "run_attempt": "1",
            "archive_format": "oci-archive",
            "archive_file": PROVENANCE_ARCHIVE_NAME,
            "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
            "image_id": IMAGE_ID,
            "containerfile_sha256": "c" * 64,
            "requirements_sha256": "d" * 64,
            "workflow_sha256": "e" * 64,
        }
        if change:
            statement.update(change)
        statement_path = self.root / "build-statement.json"
        statement_path.write_bytes(
            json.dumps(statement, sort_keys=True, separators=(",", ":")).encode("utf-8")
        )
        signature_path = self.root / "build-statement.sig"
        subprocess.run(
            [
                shutil.which("openssl") or "openssl",
                "pkeyutl",
                "-sign",
                "-inkey",
                str(self.private_key),
                "-rawin",
                "-in",
                str(statement_path),
                "-out",
                str(signature_path),
            ],
            check=True,
            capture_output=True,
            timeout=10,
        )
        provenance = SandboxImageProvenance(
            archive_path=archive,
            statement_path=statement_path,
            signature_path=signature_path,
            public_key_path=self.public_key,
        )
        return provenance, statement_path, signature_path, archive

    def verify(self, provenance: SandboxImageProvenance, image_id: str = IMAGE_ID) -> bool:
        return verify_sandbox_image_provenance(
            provenance,
            expected_image_id=image_id,
            trusted_public_key_sha256=self.public_key_sha256,
        )

    def test_accepts_canonical_signed_statement_and_exact_archive(self) -> None:
        provenance, _, _, _ = self.create_bundle()

        self.assertTrue(self.verify(provenance))

    def test_missing_or_wrong_public_key_pin_fails_closed(self) -> None:
        provenance, _, _, _ = self.create_bundle()

        self.assertFalse(
            verify_sandbox_image_provenance(
                provenance,
                expected_image_id=IMAGE_ID,
                trusted_public_key_sha256=None,
            )
        )
        self.assertFalse(
            verify_sandbox_image_provenance(
                provenance,
                expected_image_id=IMAGE_ID,
                trusted_public_key_sha256="f" * 64,
            )
        )

    def test_rejects_archive_digest_or_image_id_mismatch(self) -> None:
        provenance, _, _, archive = self.create_bundle()
        archive.write_bytes(b"tampered archive")
        self.assertFalse(self.verify(provenance))

        provenance, _, _, _ = self.create_bundle()
        self.assertFalse(self.verify(provenance, "sha256:" + "f" * 64))

    def test_rejects_tampered_signature_and_noncanonical_statement(self) -> None:
        provenance, statement_path, signature_path, _ = self.create_bundle()
        signature_path.write_bytes(b"x" * 64)
        self.assertFalse(self.verify(provenance))

        provenance, statement_path, _, _ = self.create_bundle()
        statement_path.write_text(
            json.dumps(json.loads(statement_path.read_text(encoding="utf-8")), indent=2),
            encoding="utf-8",
        )
        self.assertFalse(self.verify(provenance))

    def test_rejects_wrong_repository_even_with_valid_signature(self) -> None:
        provenance, _, _, _ = self.create_bundle(change={"repository": "attacker/FaultWeft"})

        self.assertFalse(self.verify(provenance))

    def test_rejects_symlinked_archive(self) -> None:
        provenance, _, _, archive = self.create_bundle()
        link = self.root / "linked.oci"
        link.symlink_to(archive)
        linked_provenance = SandboxImageProvenance(
            archive_path=link,
            statement_path=provenance.statement_path,
            signature_path=provenance.signature_path,
            public_key_path=provenance.public_key_path,
        )

        self.assertFalse(self.verify(linked_provenance))
