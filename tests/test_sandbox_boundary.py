from __future__ import annotations

import json
import tempfile
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from faultweft import run_untrusted_test
from faultweft.sandbox import (
    SANDBOX_PROFILE_VALUE,
    SandboxImageProvenance,
    _classify_runtime_error,
    _prepare_runtime_config,
    _runtime_environment,
    _verify_runtime,
)


IMAGE_ID = "sha256:" + "a" * 64


class UntrustedSandboxBoundaryTests(unittest.TestCase):
    def test_runtime_failure_is_reduced_to_a_fixed_safe_category(self) -> None:
        category = _classify_runtime_error(
            "FaultWeft sandbox policy check failed: unexpected container mounts: "
            "['/dev/null', '/proc/acpi', '/sys/firmware', '/synthetic-secret-path']"
        )

        self.assertEqual(
            category,
            "runtime_policy_unexpected_device_null_and_other_and_procfs_acpi_and_sysfs_firmware_mounts",
        )
        self.assertNotIn("synthetic-secret-path", category)

    def test_unknown_runtime_failure_does_not_expose_raw_output(self) -> None:
        category = _classify_runtime_error("opaque synthetic-secret runtime output")

        self.assertEqual(category, "runtime_error_unclassified")
        self.assertNotIn("synthetic-secret", category)

    def test_device_policy_failure_is_normalized_to_a_fixed_category(self) -> None:
        category = _classify_runtime_error(
            "FaultWeft sandbox policy check failed: "
            "unexpected device_customer-token mounts are present"
        )

        self.assertEqual(category, "runtime_policy_unexpected_device_other_mounts")
        self.assertNotIn("customer-token", category)

    def test_mask_validation_failures_are_normalized_to_fixed_categories(self) -> None:
        category = _classify_runtime_error(
            "FaultWeft sandbox policy check failed: "
            "masked kernel paths failed validation: procfs_keys,sysfs_firmware"
        )

        self.assertEqual(
            category,
            "runtime_policy_masked_procfs_keys_and_sysfs_firmware_invalid",
        )

    def test_podman_uses_private_empty_default_mount_configuration(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            config_file, config_home = _prepare_runtime_config(Path(temp_name))
            with patch.dict(
                "os.environ",
                {
                    "XDG_CONFIG_HOME": "/host/user/config",
                    "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
                    "FAULTWEFT_TEST_SECRET": "must-not-be-passed",
                },
            ):
                environment = _runtime_environment(config_file, config_home)
            mounts_config = (config_home / "containers" / "mounts.conf").read_text()
            locked_defaults = config_file.read_text(encoding="utf-8")
            parsed_config = tomllib.loads(locked_defaults)

        self.assertEqual(environment["XDG_CONFIG_HOME"], str(config_home))
        self.assertEqual(environment["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/run/user/1000/bus")
        self.assertNotIn("FAULTWEFT_TEST_SECRET", environment)
        self.assertEqual(mounts_config, "")
        self.assertNotIn("CONTAINERS_CONF_OVERRIDE", environment)
        self.assertNotIn("dns_servers", locked_defaults)
        self.assertIn('host_containers_internal_ip = "none"', locked_defaults)
        self.assertIn("no_hosts = true", locked_defaults)
        self.assertIn("[engine]", locked_defaults)
        self.assertIn("hooks_dir = []", locked_defaults)
        self.assertIn('image_volume_mode = "ignore"', locked_defaults)
        self.assertEqual(parsed_config["engine"]["hooks_dir"], [])
        self.assertEqual(parsed_config["engine"]["image_volume_mode"], "ignore")

    def test_requires_explicit_approval_before_probe_or_file_access(self) -> None:
        with (
            patch("faultweft.sandbox.shutil.which") as find_runtime,
            patch("faultweft.sandbox.subprocess.run") as run_command,
            patch("faultweft.sandbox._read_selected_test") as read_test,
        ):
            result = run_untrusted_test(
                "missing-test.py",
                untrusted_root="missing-root",
                image_id=IMAGE_ID,
            )

        self.assertEqual(result.status, "approval_required")
        self.assertFalse(result.started)
        find_runtime.assert_not_called()
        run_command.assert_not_called()
        read_test.assert_not_called()

    def test_rejects_unpinned_image_id_without_opening_test(self) -> None:
        with (
            patch("faultweft.sandbox.subprocess.run") as run_command,
            patch("faultweft.sandbox._read_selected_test") as read_test,
        ):
            result = run_untrusted_test(
                "missing-test.py",
                untrusted_root="missing-root",
                image_id="python:latest",
                approved=True,
            )

        self.assertEqual(result.status, "invalid_image")
        self.assertFalse(result.started)
        run_command.assert_not_called()
        read_test.assert_not_called()

    def test_rejects_invalid_timeout_before_runtime_or_file_access(self) -> None:
        for timeout in (0, 301, float("inf"), True):
            with self.subTest(timeout=timeout):
                with (
                    patch("faultweft.sandbox.shutil.which") as find_runtime,
                    patch("faultweft.sandbox._read_selected_test") as read_test,
                ):
                    result = run_untrusted_test(
                        "missing-test.py",
                        untrusted_root="missing-root",
                        image_id=IMAGE_ID,
                        approved=True,
                        timeout_seconds=timeout,
                    )

                self.assertEqual(result.status, "invalid_timeout")
                find_runtime.assert_not_called()
                read_test.assert_not_called()

    def test_unverified_backend_stays_blocked_without_probe_or_file_access(self) -> None:
        with (
            patch("faultweft.sandbox.SANDBOX_BACKEND_VERIFIED", False),
            patch("faultweft.sandbox.shutil.which") as find_runtime,
            patch("faultweft.sandbox.subprocess.run") as run_command,
            patch("faultweft.sandbox._read_selected_test") as read_test,
        ):
            result = run_untrusted_test(
                "missing-test.py",
                untrusted_root="missing-root",
                image_id=IMAGE_ID,
                approved=True,
            )

        self.assertEqual(result.status, "sandbox_unavailable")
        self.assertFalse(result.started)
        find_runtime.assert_not_called()
        run_command.assert_not_called()
        read_test.assert_not_called()

    def test_rootless_cgroupfs_manager_is_rejected(self) -> None:
        info = {
            "host": {
                "security": {"rootless": True, "seccompEnabled": True},
                "cgroupManager": "cgroupfs",
                "cgroupVersion": "2",
                "cgroupControllers": ["cpu", "memory", "pids"],
            }
        }
        with patch(
            "faultweft.sandbox.subprocess.run",
            return_value=SimpleNamespace(returncode=0, stdout=json.dumps(info)),
        ) as run_command:
            verified = _verify_runtime("podman", {"PATH": ""}, IMAGE_ID)

        self.assertFalse(verified)
        run_command.assert_called_once()

    def test_cgroup_v2_and_podman_image_id_variants_are_accepted(self) -> None:
        for version in ("2", "v2"):
            for observed_id in (IMAGE_ID, IMAGE_ID.removeprefix("sha256:")):
                with self.subTest(version=version, observed_id=observed_id):
                    info = {
                        "host": {
                            "security": {"rootless": True, "seccompEnabled": True},
                            "cgroupManager": "systemd",
                            "cgroupVersion": version,
                            "cgroupControllers": ["cpu", "memory", "pids"],
                        }
                    }
                    with patch(
                        "faultweft.sandbox.subprocess.run",
                        side_effect=[
                            SimpleNamespace(returncode=0, stdout=json.dumps(info)),
                            SimpleNamespace(
                                returncode=0,
                                stdout=f"{observed_id}|{SANDBOX_PROFILE_VALUE}\n",
                            ),
                        ],
                    ) as run_command:
                        verified = _verify_runtime("podman", {"PATH": ""}, IMAGE_ID)

                    self.assertTrue(verified)
                    inspect_command = run_command.call_args_list[1].args[0]
                    self.assertEqual(inspect_command[-1], IMAGE_ID.removeprefix("sha256:"))

    def test_invalid_runtime_image_id_is_rejected_before_probe(self) -> None:
        with patch("faultweft.sandbox.subprocess.run") as run_command:
            verified = _verify_runtime("podman", {"PATH": ""}, "python:latest")

        self.assertFalse(verified)
        run_command.assert_not_called()

    def test_unsupported_platform_fails_closed_without_read_or_process(self) -> None:
        with (
            patch("faultweft.sandbox.sys.platform", "win32"),
            patch("faultweft.sandbox.SANDBOX_BACKEND_VERIFIED", True),
            patch("faultweft.sandbox.shutil.which") as find_runtime,
            patch("faultweft.sandbox.subprocess.Popen") as process_start,
            patch("faultweft.sandbox.subprocess.run") as run_command,
            patch("faultweft.sandbox._read_selected_test") as read_test,
        ):
            result = run_untrusted_test(
                "missing-test.py",
                untrusted_root="missing-root",
                image_id=IMAGE_ID,
                approved=True,
            )

        self.assertEqual(result.status, "sandbox_unavailable")
        self.assertFalse(result.started)
        find_runtime.assert_not_called()
        process_start.assert_not_called()
        run_command.assert_not_called()
        read_test.assert_not_called()

    def test_missing_podman_fails_closed_without_open_or_fallback(self) -> None:
        provenance = SandboxImageProvenance(
            archive_path=Path("archive.oci"),
            statement_path=Path("statement.json"),
            signature_path=Path("statement.sig"),
            public_key_path=Path("public-key.pem"),
        )
        with (
            patch("faultweft.sandbox.sys.platform", "linux"),
            patch("faultweft.sandbox.SANDBOX_BACKEND_VERIFIED", True),
            patch("faultweft.sandbox.verify_sandbox_image_provenance", return_value=True),
            patch("faultweft.sandbox.os.getuid", return_value=1000, create=True),
            patch("faultweft.sandbox.shutil.which", return_value=None),
            patch("faultweft.sandbox.subprocess.Popen") as process_start,
            patch("faultweft.sandbox.subprocess.run") as run_command,
            patch("faultweft.sandbox._read_selected_test") as read_test,
            patch("faultweft.regression_runner.run_trusted_test") as trusted_runner,
        ):
            result = run_untrusted_test(
                "missing-test.py",
                untrusted_root="missing-root",
                image_id=IMAGE_ID,
                approved=True,
                provenance=provenance,
            )

        self.assertEqual(result.status, "sandbox_unavailable")
        self.assertFalse(result.started)
        process_start.assert_not_called()
        run_command.assert_not_called()
        read_test.assert_not_called()
        trusted_runner.assert_not_called()

    def test_missing_owner_key_pin_fails_before_podman_or_file_access(self) -> None:
        provenance = SandboxImageProvenance(
            archive_path=Path("missing.oci"),
            statement_path=Path("missing.json"),
            signature_path=Path("missing.sig"),
            public_key_path=Path("missing.pem"),
        )
        with (
            patch("faultweft.sandbox.sys.platform", "linux"),
            patch("faultweft.sandbox.SANDBOX_BACKEND_VERIFIED", True),
            patch("faultweft.sandbox.SANDBOX_PROVENANCE_TRUSTED_KEY_SHA256", None),
            patch("faultweft.sandbox.os.getuid", return_value=1000, create=True),
            patch("faultweft.sandbox.platform.machine", return_value="x86_64"),
            patch("faultweft.sandbox.shutil.which") as find_runtime,
            patch("faultweft.sandbox._read_selected_test") as read_test,
        ):
            result = run_untrusted_test(
                "missing-test.py",
                untrusted_root="missing-root",
                image_id=IMAGE_ID,
                approved=True,
                provenance=provenance,
            )

        self.assertEqual(result.status, "invalid_provenance")
        self.assertFalse(result.started)
        find_runtime.assert_not_called()
        read_test.assert_not_called()


if __name__ == "__main__":
    unittest.main()
