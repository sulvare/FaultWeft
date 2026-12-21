from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
except ImportError:
    _CRYPTOGRAPHY_AVAILABLE = False
else:
    _CRYPTOGRAPHY_AVAILABLE = True

from faultweft.sandbox_provenance import (
    EXPECTED_REPOSITORY,
    EXPECTED_WORKFLOW,
    canonical_statement_bytes,
    public_key_fingerprint,
    sign_statement_file,
    verify_image_provenance,
)

IMAGE_ID = "sha256:" + "a" * 64


@unittest.skipUnless(_CRYPTOGRAPHY_AVAILABLE, "install the optional sandbox extra")
class SandboxProvenanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.archive = self.root / "image.oci"
        self.archive.write_bytes(b"synthetic OCI archive")
        self.containerfile = self.root / "Containerfile"
        self.containerfile.write_bytes(b"FROM synthetic\n")
        self.requirements = self.root / "requirements.txt"
        self.requirements.write_bytes(b"package==1.0 --hash=sha256:example\n")
        self.statement_path = self.root / "statement.json"
        self.signature_path = self.root / "statement.sig"
        self.private_key = Ed25519PrivateKey.generate()
        self.public_key_pem = self.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        self.statement = {
            "version": 1,
            "repository": EXPECTED_REPOSITORY,
            "commit": "b" * 40,
            "run_id": "1234567890",
            "workflow": EXPECTED_WORKFLOW,
            "workflow_ref": f"{EXPECTED_REPOSITORY}/{EXPECTED_WORKFLOW}@refs/heads/main",
            "image_id": IMAGE_ID,
            "image_archive_sha256": hashlib.sha256(self.archive.read_bytes()).hexdigest(),
            "containerfile_sha256": hashlib.sha256(self.containerfile.read_bytes()).hexdigest(),
            "requirements_sha256": hashlib.sha256(self.requirements.read_bytes()).hexdigest(),
        }
        self._write_signed_statement(self.statement)

    def _write_signed_statement(self, statement: dict[str, object]) -> None:
        encoded = canonical_statement_bytes(statement)
        self.statement_path.write_bytes(encoded)
        self.signature_path.write_bytes(self.private_key.sign(encoded))

    def _verify(self, image_id: str = IMAGE_ID) -> bool:
        with patch(
            "faultweft.sandbox_provenance.TRUSTED_SANDBOX_PUBLIC_KEY_PEM",
            self.public_key_pem,
        ):
            return verify_image_provenance(
                self.archive,
                self.statement_path,
                self.signature_path,
                image_id=image_id,
            )

    def test_valid_signature_binds_exact_archive_and_image_id(self) -> None:
        self.assertTrue(self._verify())
        self.assertFalse(self._verify("sha256:" + "e" * 64))

    def test_missing_pinned_public_key_fails_closed(self) -> None:
        with patch("faultweft.sandbox_provenance.TRUSTED_SANDBOX_PUBLIC_KEY_PEM", None):
            self.assertFalse(
                verify_image_provenance(
                    self.archive,
                    self.statement_path,
                    self.signature_path,
                    image_id=IMAGE_ID,
                )
            )

    def test_tampered_archive_fails_digest_check(self) -> None:
        self.archive.write_bytes(b"changed OCI archive")
        self.assertFalse(self._verify())

    def test_tampered_signature_fails_verification(self) -> None:
        self.signature_path.write_bytes(b"x" * 64)
        self.assertFalse(self._verify())

    def test_signed_statement_for_wrong_repository_is_rejected(self) -> None:
        changed = dict(self.statement, repository="attacker/FaultWeft")
        self._write_signed_statement(changed)
        self.assertFalse(self._verify())

    def test_signed_statement_for_wrong_workflow_is_rejected(self) -> None:
        changed = dict(self.statement, workflow=".github/workflows/release.yml")
        self._write_signed_statement(changed)
        self.assertFalse(self._verify())

    def test_noncanonical_statement_is_rejected(self) -> None:
        encoded = json.dumps(self.statement, indent=2).encode("ascii")
        self.statement_path.write_bytes(encoded)
        self.signature_path.write_bytes(self.private_key.sign(encoded))
        self.assertFalse(self._verify())

    @unittest.skipUnless(hasattr(os, "O_NOFOLLOW"), "O_NOFOLLOW is required")
    def test_symlink_inputs_are_rejected(self) -> None:
        linked_archive = self.root / "linked.oci"
        try:
            linked_archive.symlink_to(self.archive)
        except OSError:
            self.skipTest("symlink creation is unavailable")

        with patch(
            "faultweft.sandbox_provenance.TRUSTED_SANDBOX_PUBLIC_KEY_PEM",
            self.public_key_pem,
        ):
            self.assertFalse(
                verify_image_provenance(
                    linked_archive,
                    self.statement_path,
                    self.signature_path,
                    image_id=IMAGE_ID,
                )
            )

    def test_offline_signer_does_not_overwrite_signature(self) -> None:
        key_path = self.root / "offline-private.pem"
        key_path.write_bytes(
            self.private_key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
        self.signature_path.unlink()
        sign_statement_file(
            self.statement_path,
            key_path,
            self.signature_path,
            archive_path=self.archive,
            containerfile_path=self.containerfile,
            requirements_path=self.requirements,
            expected_commit="b" * 40,
            expected_run_id="1234567890",
        )
        self.assertTrue(self._verify())
        with self.assertRaises(FileExistsError):
            sign_statement_file(
                self.statement_path,
                key_path,
                self.signature_path,
                archive_path=self.archive,
                containerfile_path=self.containerfile,
                requirements_path=self.requirements,
                expected_commit="b" * 40,
                expected_run_id="1234567890",
            )

    def test_offline_signer_rejects_unreviewed_commit_or_changed_sources(self) -> None:
        key_path = self.root / "offline-private.pem"
        key_path.write_bytes(
            self.private_key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
        output_path = self.root / "new.sig"
        signer_args = {
            "archive_path": self.archive,
            "containerfile_path": self.containerfile,
            "requirements_path": self.requirements,
            "expected_commit": "b" * 40,
            "expected_run_id": "1234567890",
        }
        with self.assertRaises(ValueError):
            sign_statement_file(
                self.statement_path,
                key_path,
                output_path,
                **{**signer_args, "expected_commit": "e" * 40},
            )

        self.containerfile.write_bytes(b"changed build instructions\n")
        with self.assertRaises(ValueError):
            sign_statement_file(self.statement_path, key_path, output_path, **signer_args)

    def test_public_fingerprint_is_stable(self) -> None:
        fingerprint = public_key_fingerprint(self.public_key_pem)
        self.assertRegex(fingerprint, r"\A[0-9a-f]{64}\Z")
        self.assertEqual(fingerprint, public_key_fingerprint(self.public_key_pem))


if __name__ == "__main__":
    unittest.main()
