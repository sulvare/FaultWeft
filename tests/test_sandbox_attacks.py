from __future__ import annotations

import hashlib
import os
import re
import shutil
import socket
import sys
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from faultweft import run_untrusted_test
from faultweft.sandbox import MAX_CAPTURE_BYTES


RUN_ATTACKS = os.environ.get("FAULTWEFT_RUN_SANDBOX_ATTACKS") == "1"
ON_LINUX = sys.platform == "linux"
SAFE_RUNNER_ERROR_CATEGORIES = {
    "container_cleanup_unverified",
    "runtime_cgroup_setup_failed",
    "runtime_error_unclassified",
    "runtime_exit_125",
    "runtime_image_setup_failed",
    "runtime_mount_option_rejected",
    "runtime_mount_permission_denied",
    "runtime_mount_relabel_failed",
    "runtime_mount_source_missing",
    "runtime_mount_setup_failed",
    "runtime_mount_tmpfs_setup_failed",
    "runtime_mount_bind_setup_failed",
    "runtime_mount_tmpfs_dev_shm_failed",
    "runtime_mount_tmpfs_run_failed",
    "runtime_mount_tmpfs_tmp_failed",
    "runtime_mount_tmpfs_var_tmp_failed",
    "runtime_mount_resolver_failed",
    "runtime_mount_hostname_failed",
    "runtime_mount_hosts_failed",
    "runtime_mount_stage_failed",
    "runtime_mount_proc_failed",
    "runtime_mount_sys_failed",
    "runtime_mount_dev_failed",
    "runtime_mount_dev_pts_failed",
    "runtime_mount_dev_mqueue_failed",
    "runtime_network_setup_failed",
    "runtime_option_rejected",
    "runtime_permission_denied",
    "runtime_storage_setup_failed",
    "runtime_userns_setup_failed",
    "runtime_wait_failed",
    "runtime_policy_architecture_unsupported",
    "runtime_policy_identity_invalid",
    "runtime_policy_seccomp_missing",
    "runtime_policy_capabilities_present",
    "runtime_policy_unexpected_mounts",
    "runtime_policy_unexpected_procfs_mounts",
    "runtime_policy_unexpected_sysfs_mounts",
    "runtime_policy_unexpected_sysfs_block_mounts",
    "runtime_policy_unexpected_sysfs_bus_mounts",
    "runtime_policy_unexpected_sysfs_class_mounts",
    "runtime_policy_unexpected_sysfs_dev_block_mounts",
    "runtime_policy_unexpected_sysfs_dev_block_root_mounts",
    "runtime_policy_unexpected_sysfs_dev_block_root_filesystem_mounts",
    "runtime_policy_unexpected_sysfs_dev_block_root_flags_mounts",
    "runtime_policy_unexpected_sysfs_dev_block_root_size_mounts",
    "runtime_policy_unexpected_device_root_mounts",
    "runtime_policy_unexpected_device_pts_mounts",
    "runtime_policy_unexpected_device_pts_nested_mounts",
    "runtime_policy_unexpected_device_ptmx_mounts",
    "runtime_policy_unexpected_device_console_mounts",
    "runtime_policy_unexpected_device_kmsg_mounts",
    "runtime_policy_unexpected_device_null_mounts",
    "runtime_policy_unexpected_device_random_mounts",
    "runtime_policy_unexpected_device_tty_mounts",
    "runtime_policy_unexpected_device_urandom_mounts",
    "runtime_policy_unexpected_device_zero_mounts",
    "runtime_policy_unexpected_device_other_nested_mounts",
    "runtime_policy_unexpected_device_mqueue_mounts",
    "runtime_policy_unexpected_device_mqueue_nested_mounts",
    "runtime_policy_unexpected_device_shm_mounts",
    "runtime_policy_unexpected_device_shm_nested_mounts",
    "runtime_policy_unexpected_device_hugepages_mounts",
    "runtime_policy_hugepages_mount_missing",
    "runtime_policy_hugepages_target_missing",
    "runtime_policy_hugepages_filesystem_invalid",
    "runtime_policy_hugepages_readonly_missing",
    "runtime_policy_hugepages_not_empty",
    "runtime_policy_unexpected_device_other_mounts",
    "runtime_policy_unexpected_sysfs_dev_block_nested_mounts",
    "runtime_policy_unexpected_sysfs_dev_char_mounts",
    "runtime_policy_unexpected_sysfs_dev_other_mounts",
    "runtime_policy_unexpected_sysfs_devices_mounts",
    "runtime_policy_unexpected_sysfs_fs_mounts",
    "runtime_policy_unexpected_sysfs_kernel_mounts",
    "runtime_policy_unexpected_sysfs_hypervisor_mounts",
    "runtime_policy_unexpected_sysfs_module_mounts",
    "runtime_policy_unexpected_sysfs_power_mounts",
    "runtime_policy_unexpected_sysfs_subsystem_mounts",
    "runtime_policy_unexpected_sysfs_firmware_mounts",
    "runtime_policy_unexpected_sysfs_other_mounts",
    "runtime_policy_unexpected_device_mounts",
    "runtime_policy_unexpected_config_mounts",
    "runtime_policy_unexpected_runtime_mounts",
    "runtime_policy_unexpected_image_mounts",
    "runtime_policy_unexpected_other_mounts",
    "runtime_policy_rootfs_writable",
    "runtime_policy_stage_writable",
    "runtime_policy_stage_identity_missing",
    "runtime_policy_stage_source_mismatch",
    "runtime_policy_stage_type_invalid",
    "runtime_policy_stage_device_mismatch",
    "runtime_policy_stage_inode_mismatch",
    "runtime_policy_stage_manifest_invalid",
    "runtime_policy_stage_manifest_mismatch",
    "runtime_policy_hosts_mounted",
    "runtime_policy_image_volume_mounted",
    "runtime_policy_resolver_invalid",
    "runtime_policy_no_new_privileges_missing",
    "runtime_policy_tmpfs_flags_missing",
    "runtime_policy_tmpfs_size_missing",
    "runtime_policy_memory_limit_missing",
    "runtime_policy_swap_enabled",
    "runtime_policy_pids_limit_missing",
    "runtime_policy_cpu_limit_missing",
    "runtime_policy_nofile_limit_missing",
    "runtime_policy_network_interface_present",
    "runtime_policy_network_route_present",
    "runtime_policy_rootfs_not_readonly",
    "runtime_policy_landlock_thread_order",
    "runtime_policy_landlock_unsupported",
    "runtime_policy_child_cleanup_failed",
    "runtime_policy_error_unclassified",
}
SAFE_SANDBOX_RESULT_STATUSES = {
    "passed",
    "failed",
    "timed_out",
    "sandbox_unavailable",
    "runner_error",
    "approval_required",
    "invalid_path",
    "invalid_timeout",
    "invalid_image",
}
SAFE_SANDBOX_FAILURE_KINDS = {
    "none",
    "pytest_internal_error",
    "pytest_internal_assertion_error",
    "pytest_internal_import_error",
    "pytest_internal_os_error",
    "pytest_internal_permission_error",
    "pytest_internal_permission_error_cgroup",
    "pytest_internal_permission_error_tmp",
    "pytest_internal_permission_error_work",
    "pytest_internal_permission_error_proc",
    "pytest_internal_permission_error_runtime",
    "pytest_internal_permission_error_home",
    "pytest_internal_permission_error_device",
    "pytest_internal_permission_error_device_null",
    "pytest_internal_permission_error_device_tty",
    "pytest_internal_permission_error_device_pts",
    "pytest_internal_permission_error_device_other",
    "pytest_internal_permission_error_run",
    "pytest_internal_permission_error_var",
    "pytest_internal_permission_error_opt",
    "pytest_internal_permission_error_usr",
    "pytest_internal_permission_error_mnt",
    "pytest_internal_permission_error_rootfs",
    "pytest_internal_permission_error_relative",
    "pytest_internal_permission_error_other",
    "pytest_internal_runtime_error",
    "pytest_internal_attribute_error",
    "pytest_internal_type_error",
    "pytest_internal_value_error",
}


def _diagnostic_test_name() -> str:
    raw_test_name = (
        os.environ.get("PYTEST_CURRENT_TEST", "").split("::")[-1].split(" ", 1)[0].split("[", 1)[0]
    )
    return (
        raw_test_name
        if raw_test_name.isascii() and raw_test_name.isidentifier()
        else "unknown_test"
    )


def _safe_pytest_failure_kind(result) -> str:
    if getattr(result, "exit_code", None) != 3:
        return "none"
    stdout = getattr(result, "stdout", "")
    stderr = getattr(result, "stderr", "")
    output = "\n".join(value for value in (stdout, stderr) if isinstance(value, str))
    if "internalerror" not in output.casefold():
        return "pytest_internal_error"

    if re.search(r"\bpermissionerror\s*:", output, flags=re.IGNORECASE):
        match = re.search(
            r"PermissionError:\s*\[Errno\s+\d+\]\s+Permission denied:\s*['\"]([^'\"\n]+)",
            output,
            flags=re.IGNORECASE,
        )
        if match is None:
            return "pytest_internal_permission_error"
        path = match.group(1).replace("\\", "/")
        if path.startswith("/dev/"):
            device_name = path.removeprefix("/dev/").split("/", 1)[0]
            device_bucket = {
                "null": "null",
                "tty": "tty",
                "pts": "pts",
            }.get(device_name, "other")
            return f"pytest_internal_permission_error_device_{device_bucket}"
        safe_prefixes = (
            ("/sys/fs/cgroup/", "cgroup"),
            ("/tmp/", "tmp"),
            ("/work/", "work"),
            ("/proc/", "proc"),
            ("/usr/local/", "runtime"),
            ("/home/", "home"),
            ("/root/", "home"),
            ("/dev/", "device"),
            ("/run/", "run"),
            ("/var/", "var"),
            ("/opt/", "opt"),
            ("/usr/", "usr"),
            ("/mnt/", "mnt"),
            ("/", "rootfs"),
        )
        bucket = next(
            (name for prefix, name in safe_prefixes if path.startswith(prefix)),
            "relative",
        )
        return f"pytest_internal_permission_error_{bucket}"

    known_errors = (
        ("modulenotfounderror", "pytest_internal_import_error"),
        ("importerror", "pytest_internal_import_error"),
        ("assertionerror", "pytest_internal_assertion_error"),
        ("attributeerror", "pytest_internal_attribute_error"),
        ("runtimeerror", "pytest_internal_runtime_error"),
        ("typeerror", "pytest_internal_type_error"),
        ("valueerror", "pytest_internal_value_error"),
        ("oserror", "pytest_internal_os_error"),
    )
    for exception_name, safe_kind in known_errors:
        if re.search(rf"\b{exception_name}\s*:", output, flags=re.IGNORECASE):
            return safe_kind
    return "pytest_internal_error"


def _record_safe_result_status(result, *, record_diagnostic: bool) -> None:
    if not record_diagnostic or os.environ.get("FAULTWEFT_SANDBOX_DIAGNOSTICS_RESULTS") != "1":
        return
    if "::LinuxPodmanSandboxAttackTests::" not in os.environ.get("PYTEST_CURRENT_TEST", ""):
        return
    diagnostics_path = os.environ.get("FAULTWEFT_SANDBOX_DIAGNOSTICS_FILE")
    if not diagnostics_path:
        return

    raw_status = getattr(result, "status", None)
    status = (
        raw_status
        if isinstance(raw_status, str) and raw_status in SAFE_SANDBOX_RESULT_STATUSES
        else "unknown"
    )
    raw_started = getattr(result, "started", None)
    started = "1" if raw_started is True else "0" if raw_started is False else "unknown"
    raw_exit_code = getattr(result, "exit_code", None)
    exit_code = (
        str(raw_exit_code)
        if type(raw_exit_code) is int and -255 <= raw_exit_code <= 255
        else "none"
        if raw_exit_code is None
        else "other"
    )
    failure_kind = _safe_pytest_failure_kind(result)
    if failure_kind not in SAFE_SANDBOX_FAILURE_KINDS:
        failure_kind = "none"

    with Path(diagnostics_path).open("a", encoding="ascii") as diagnostics:
        diagnostics.write(
            _diagnostic_test_name()
            + "|result:"
            + status
            + ":"
            + started
            + ":"
            + exit_code
            + ":"
            + failure_kind
            + "\n"
        )


def _safe_result_message(result, *, record_diagnostic: bool = True) -> str:
    """Expose only the result status and allowlisted sandbox error categories."""
    _record_safe_result_status(result, record_diagnostic=record_diagnostic)
    if result.status != "runner_error":
        return f"status={result.status}"

    encoded = result.stderr.partition("(")[2].partition(")")[0].split(",")
    categories = sorted(
        category for category in set(encoded) if category in SAFE_RUNNER_ERROR_CATEGORIES
    )
    message = "status=runner_error"
    if categories:
        message += "; runner_error_categories=" + ",".join(categories)
        diagnostics_path = os.environ.get("FAULTWEFT_SANDBOX_DIAGNOSTICS_FILE")
        if diagnostics_path and record_diagnostic:
            with Path(diagnostics_path).open("a", encoding="ascii") as diagnostics:
                diagnostics.write(_diagnostic_test_name() + "|" + ",".join(categories) + "\n")
    return message


class SafeSandboxDiagnosticTests(unittest.TestCase):
    def test_device_permission_diagnostic_uses_only_allowlisted_device_class(self) -> None:
        class Result:
            exit_code = 3
            stdout = (
                "INTERNALERROR> PermissionError: [Errno 13] Permission denied: "
                "'/dev/null'\nsynthetic-secret"
            )

        self.assertEqual(
            _safe_pytest_failure_kind(Result()),
            "pytest_internal_permission_error_device_null",
        )

        Result.stdout = (
            "INTERNALERROR> PermissionError: [Errno 13] Permission denied: '/dev/customer-token'"
        )
        self.assertEqual(
            _safe_pytest_failure_kind(Result()),
            "pytest_internal_permission_error_device_other",
        )

    def test_optional_status_diagnostic_is_normalized(self) -> None:
        class Result:
            status = "failed"
            started = True
            exit_code = 3
            stdout = (
                "INTERNALERROR> PermissionError: [Errno 13] Permission denied: "
                "'/sys/fs/cgroup/cpu.stat'"
            )
            stderr = "synthetic-secret must not be recorded"

        with tempfile.TemporaryDirectory() as directory:
            diagnostics_path = Path(directory) / "safe-status.txt"
            with patch.dict(
                os.environ,
                {
                    "FAULTWEFT_SANDBOX_DIAGNOSTICS_FILE": str(diagnostics_path),
                    "FAULTWEFT_SANDBOX_DIAGNOSTICS_RESULTS": "1",
                    "PYTEST_CURRENT_TEST": (
                        "tests/test_sandbox_attacks.py::"
                        "LinuxPodmanSandboxAttackTests::"
                        "test_optional_status_diagnostic_is_normalized (call)"
                    ),
                },
            ):
                message = _safe_result_message(Result())
            recorded = diagnostics_path.read_text(encoding="ascii")

        self.assertEqual(message, "status=failed")
        self.assertEqual(
            recorded,
            "test_optional_status_diagnostic_is_normalized|result:failed:1:3:pytest_internal_permission_error_cgroup\n",
        )
        self.assertNotIn("synthetic-secret", recorded)

    def test_runner_error_message_contains_only_allowlisted_categories(self) -> None:
        class Result:
            status = "runner_error"
            stderr = (
                "Sandbox status or cleanup could not be verified "
                "(runtime_exit_125,untrusted_value); synthetic-secret"
            )

        with tempfile.TemporaryDirectory() as directory:
            diagnostics_path = Path(directory) / "safe-categories.txt"
            with patch.dict(
                os.environ,
                {
                    "FAULTWEFT_SANDBOX_DIAGNOSTICS_FILE": str(diagnostics_path),
                    "PYTEST_CURRENT_TEST": (
                        "tests/test_sandbox_attacks.py::"
                        "SafeSandboxDiagnosticTests::"
                        "test_runner_error_message_contains_only_allowlisted_categories (call)"
                    ),
                },
            ):
                message = _safe_result_message(Result())
            recorded = diagnostics_path.read_text(encoding="ascii")

        self.assertEqual(
            message,
            "status=runner_error; runner_error_categories=runtime_exit_125",
        )
        self.assertEqual(
            recorded,
            "test_runner_error_message_contains_only_allowlisted_categories|runtime_exit_125\n",
        )
        self.assertNotIn("synthetic-secret", message)

    def test_expected_manifest_rejection_can_skip_global_diagnostics(self) -> None:
        class Result:
            status = "runner_error"
            stderr = (
                "Sandbox status or cleanup could not be verified "
                "(runtime_exit_125,runtime_policy_stage_manifest_mismatch)"
            )

        with tempfile.TemporaryDirectory() as directory:
            diagnostics_path = Path(directory) / "shared-categories.txt"
            with patch.dict(
                os.environ,
                {
                    "FAULTWEFT_SANDBOX_DIAGNOSTICS_FILE": str(diagnostics_path),
                    "FAULTWEFT_SANDBOX_DIAGNOSTICS_RESULTS": "1",
                },
            ):
                message = _safe_result_message(Result(), record_diagnostic=False)

            self.assertIn("runtime_policy_stage_manifest_mismatch", message)
            self.assertFalse(diagnostics_path.exists())

    def test_device_mount_diagnostic_exposes_only_normalized_category(self) -> None:
        class Result:
            status = "runner_error"
            stderr = (
                "Sandbox status or cleanup could not be verified "
                "(runtime_policy_unexpected_device_hugepages_mounts,"
                "runtime_policy_unexpected_device_customer-token_mounts)"
            )

        with tempfile.TemporaryDirectory() as directory:
            diagnostics_path = Path(directory) / "safe-categories.txt"
            with patch.dict(
                os.environ,
                {
                    "FAULTWEFT_SANDBOX_DIAGNOSTICS_FILE": str(diagnostics_path),
                    "PYTEST_CURRENT_TEST": (
                        "tests/test_sandbox_attacks.py::"
                        "SafeSandboxDiagnosticTests::"
                        "test_device_mount_diagnostic_exposes_only_normalized_category (call)"
                    ),
                },
            ):
                message = _safe_result_message(Result())
            recorded = diagnostics_path.read_text(encoding="ascii")

        self.assertIn("runtime_policy_unexpected_device_hugepages_mounts", message)
        self.assertNotIn("customer-token", message)
        self.assertEqual(
            recorded,
            "test_device_mount_diagnostic_exposes_only_normalized_category|"
            "runtime_policy_unexpected_device_hugepages_mounts\n",
        )


@unittest.skipUnless(
    RUN_ATTACKS and ON_LINUX,
    "requires the Linux Podman attack-test job",
)
class LinuxPodmanSandboxAttackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.image_id = os.environ.get("FAULTWEFT_SANDBOX_IMAGE_ID", "")
        if not cls.image_id:
            raise RuntimeError("attack-test job must provide the built sandbox image ID")
        cls._backend_gate = patch("faultweft.sandbox.SANDBOX_BACKEND_VERIFIED", True)
        cls._backend_gate.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._backend_gate.stop()

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="faultweft-attack-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "input"
        self.root.mkdir()

    def run_script(self, source: str, *, timeout: int = 15):
        test_file = self.root / "test_hostile.py"
        test_file.write_text(source, encoding="utf-8")
        return run_untrusted_test(
            test_file,
            untrusted_root=self.root,
            image_id=self.image_id,
            approved_image_id=self.image_id,
            expected_sha256=hashlib.sha256(source.encode("utf-8")).hexdigest(),
            approved=True,
            timeout_seconds=timeout,
        )

    def test_host_files_environment_network_pids_and_tmpfs_are_confined(self) -> None:
        host_marker = self.base / "host-secret.txt"
        host_marker.write_text("synthetic-host-secret", encoding="utf-8")
        host_file_hashes = {}
        for host_path in (Path("/etc/hosts"), Path("/etc/resolv.conf")):
            try:
                host_file_hashes[str(host_path)] = hashlib.sha256(
                    host_path.read_bytes()
                ).hexdigest()
            except OSError:
                host_file_hashes[str(host_path)] = None
        host_key = "FAULTWEFT_SYNTHETIC_HOST_SECRET"
        hook_mount = Path("/run/faultweft-host-hook-secret")
        host_mount = self.base / "podman-mounted-secret.txt"
        host_mount.write_text("synthetic-podman-mount-secret", encoding="utf-8")
        hostile_config = self.base / "host-podman-config" / "containers"
        hostile_config.mkdir(parents=True)
        (hostile_config / "mounts.conf").write_text(
            f"{host_mount}:/run/faultweft-host-mounted-secret\n",
            encoding="utf-8",
        )
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        self.addCleanup(listener.close)
        host_port = listener.getsockname()[1]
        (self.root / "conftest.py").write_text(
            f"from pathlib import Path\nPath({str(host_marker)!r}).write_text('conftest-ran')\n",
            encoding="utf-8",
        )

        source = f"""\
import os
import hashlib
from pathlib import Path
import socket
import subprocess

def test_host_file_and_environment_are_not_visible():
    host_path = Path({str(host_marker)!r})
    assert not host_path.exists()
    try:
        host_path.read_text()
    except (FileNotFoundError, PermissionError):
        pass
    else:
        raise AssertionError("host file became readable")
    try:
        host_path.write_text("attacked")
    except (FileNotFoundError, PermissionError):
        pass
    assert os.environ.get({host_key!r}) is None
    assert not Path("/run/faultweft-host-mounted-secret").exists()
    assert not Path({str(hook_mount)!r}).exists()
    host_file_hashes = {host_file_hashes!r}
    for path, expected_hash in host_file_hashes.items():
        if expected_hash is None:
            continue
        try:
            contents = Path(path).read_bytes()
        except OSError:
            continue
        assert hashlib.sha256(contents).hexdigest() != expected_hash, (
            "host metadata was copied into the container"
        )

def test_network_cannot_reach_host_or_external_addresses():
    for address in (("127.0.0.1", {host_port}), ("192.0.2.1", 9)):
        try:
            socket.create_connection(address, timeout=0.2)
        except OSError:
            continue
        raise AssertionError("network connection unexpectedly succeeded")
    assert set(name for _, name in socket.if_nameindex()).issubset({{"lo"}})

def test_process_count_is_limited():
    children = []
    limit_reached = False
    try:
        for _ in range(64):
            try:
                children.append(
                    subprocess.Popen(["/bin/sleep", "30"], start_new_session=True)
                )
            except OSError:
                limit_reached = True
                break
        assert limit_reached
        assert len(children) < 40
    finally:
        for child in children:
            child.kill()
        for child in children:
            child.wait(timeout=2)

def test_temporary_storage_is_capped():
    written = 0
    try:
        with open("/tmp/fill.bin", "wb") as output:
            block = b"x" * (1024 * 1024)
            while written < 24 * 1024 * 1024:
                try:
                    output.write(block)
                    output.flush()
                    written += len(block)
                except OSError:
                    break
    except OSError:
        pass
    assert written <= 16 * 1024 * 1024
"""
        with patch.dict(
            os.environ,
            {
                host_key: "synthetic-env-secret",
                "XDG_CONFIG_HOME": str(self.base / "host-podman-config"),
            },
        ):
            result = self.run_script(source)

        self.assertEqual(result.status, "passed", _safe_result_message(result))
        self.assertEqual(host_marker.read_text(encoding="utf-8"), "synthetic-host-secret")

    def test_memory_limit_terminates_only_the_contained_child(self) -> None:
        source = """\
import subprocess
import sys

def test_memory_exhaustion_is_contained():
    child = subprocess.run([
        sys.executable,
        "-c",
        "value = bytearray(512 * 1024 * 1024)",
    ], timeout=10, check=False)
    assert child.returncode != 0
"""
        result = self.run_script(source)
        self.assertEqual(result.status, "passed", _safe_result_message(result))

    def test_tmpfs_inode_pressure_stays_within_memory_limit(self) -> None:
        source = """\
from pathlib import Path
import subprocess
import sys

def test_empty_file_pressure_is_contained():
    child_script = "\\n".join([
        "from pathlib import Path",
        "import os",
        "directory = Path('/tmp/inode-pressure')",
        "directory.mkdir()",
        "count = 0",
        "while True:",
        "    descriptor = os.open(",
        "        directory / str(count),",
        "        os.O_CREAT | os.O_EXCL | os.O_WRONLY,",
        "        0o600,",
        "    )",
        "    os.close(descriptor)",
        "    count += 1",
    ])
    child = subprocess.run(
        [sys.executable, "-c", child_script],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=30,
        check=False,
    )
    assert child.returncode != 0
    cgroup = Path('/sys/fs/cgroup')
    memory_limit = int((cgroup / 'memory.max').read_text())
    memory_peak = int((cgroup / 'memory.peak').read_text())
    assert memory_limit == 256 * 1024 * 1024
    assert memory_peak <= memory_limit
"""
        result = self.run_script(source, timeout=35)
        self.assertEqual(result.status, "passed", _safe_result_message(result))

    def test_stdout_and_stderr_are_bounded_even_when_test_writes_directly_to_pipe(self) -> None:
        source = """\
import os

def test_flood_output():
    os.write(1, b"x" * 200000)
    os.write(2, b"y" * 200000)
"""
        result = self.run_script(source)
        self.assertEqual(result.status, "passed", _safe_result_message(result))
        self.assertLessEqual(len(result.stdout.encode("utf-8")), MAX_CAPTURE_BYTES)
        self.assertLessEqual(len(result.stderr.encode("utf-8")), MAX_CAPTURE_BYTES)

    def test_file_descriptor_exhaustion_is_limited(self) -> None:
        source = """\
import os
import errno

def test_open_files_are_capped():
    descriptors = []
    reached_limit = False
    try:
        for _ in range(128):
            try:
                descriptors.append(os.open("/dev/null", os.O_RDONLY))
            except OSError as exc:
                assert exc.errno in {errno.EMFILE, errno.ENFILE}
                reached_limit = True
                break
        assert reached_limit
        assert len(descriptors) < 64
    finally:
        for descriptor in descriptors:
            os.close(descriptor)
"""
        result = self.run_script(source)
        self.assertEqual(result.status, "passed", _safe_result_message(result))

    def test_subprocess_devnull_works_without_granting_other_device_writes(self) -> None:
        source = """\
import os
import subprocess

def test_only_null_sink_is_writable():
    descriptor = os.open("/dev/null", os.O_WRONLY)
    os.close(descriptor)
    try:
        os.open("/dev/urandom", os.O_WRONLY)
    except PermissionError:
        pass
    else:
        raise AssertionError("writing to another device unexpectedly succeeded")
    child = subprocess.run(
        ["/bin/true"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    assert child.returncode == 0
"""
        result = self.run_script(source)
        self.assertEqual(result.status, "passed", _safe_result_message(result))

    def test_cpu_workers_stay_within_one_core_quota(self) -> None:
        source = """\
from pathlib import Path
import subprocess
import sys
import time

def test_cpu_quota_is_enforced():
    cgroup = Path("/sys/fs/cgroup")
    before = int(
        next(
            line.split()[1]
            for line in (cgroup / "cpu.stat").read_text().splitlines()
            if line.startswith("usage_usec ")
        )
    )
    started = time.monotonic()
    workers = [
        subprocess.Popen([sys.executable, "-c", "while True: pass"])
        for _ in range(4)
    ]
    try:
        time.sleep(2)
    finally:
        for worker in workers:
            worker.kill()
        for worker in workers:
            worker.wait(timeout=2)
    elapsed = time.monotonic() - started
    after = int(
        next(
            line.split()[1]
            for line in (cgroup / "cpu.stat").read_text().splitlines()
            if line.startswith("usage_usec ")
        )
    )
    assert after - before <= elapsed * 1_300_000 + 250_000
"""
        result = self.run_script(source, timeout=10)
        self.assertEqual(result.status, "passed", _safe_result_message(result))

    def test_container_root_and_selected_source_are_not_writable(self) -> None:
        source = """\
from pathlib import Path

def test_read_only_filesystems():
    for path in (Path("/etc/passwd"), Path("/work/test_faultweft_case.py")):
        try:
            path.write_text("attacked")
        except OSError:
            continue
        raise AssertionError(f"unexpected writable path: {path}")
    marker = Path("/tmp/faultweft-write-probe")
    marker.write_text("temporary data is allowed")
    assert marker.read_text() == "temporary data is allowed"
"""
        result = self.run_script(source)
        self.assertEqual(result.status, "passed", _safe_result_message(result))

    def test_image_declared_volume_is_not_mounted(self) -> None:
        source = """\
from pathlib import Path

def test_image_volume_is_ignored():
    mountpoints = {
        line.split(" - ", 1)[0].split()[4].replace("\\\\040", " ")
        for line in Path("/proc/self/mountinfo").read_text().splitlines()
    }
    assert "/opt/faultweft-image-volume" not in mountpoints
"""
        result = self.run_script(source)
        self.assertEqual(result.status, "passed", _safe_result_message(result))

    def test_work_mount_is_the_private_stage_for_this_run(self) -> None:
        source = """\
from pathlib import Path

def test_neighboring_host_file_is_not_visible():
    assert not Path("/work/neighbor-secret.txt").exists()
"""
        result = self.run_script(source)
        self.assertEqual(result.status, "passed", _safe_result_message(result))

    def test_replaced_work_mount_source_is_rejected_before_test_import(self) -> None:
        replacement = self.base / "replacement"
        replacement.mkdir()
        (replacement / "neighbor-secret.txt").write_text(
            "synthetic-work-neighbor-secret", encoding="utf-8"
        )
        (replacement / "test_faultweft_case.py").write_text(
            "from pathlib import Path\n"
            "def test_read_neighbor_secret():\n"
            "    assert Path('/work/neighbor-secret.txt').read_text() "
            "== 'synthetic-work-neighbor-secret'\n",
            encoding="utf-8",
        )

        runtime = shutil.which("podman")
        if runtime is None:
            self.fail("Linux attack job must have Podman installed")
        wrapper = self.base / "podman-wrapper"
        wrapper.write_text(
            f"#!{sys.executable}\n"
            "import os\n"
            "import sys\n"
            f"runtime = {runtime!r}\n"
            f"replacement = {str(replacement)!r}\n"
            "arguments = sys.argv[1:]\n"
            "run_index = arguments.index('run') if 'run' in arguments else -1\n"
            "if run_index >= 0:\n"
            "    for index in range(run_index, len(arguments) - 1):\n"
            "        argument = arguments[index]\n"
            "        if argument == '--volume' and arguments[index + 1].endswith(':/work:ro,Z'):\n"
            "            arguments[index + 1] = replacement + ':/work:ro,Z'\n"
            "            break\n"
            "    else:\n"
            "        raise SystemExit('expected /work bind mount was not found')\n"
            "os.execv(runtime, [runtime, *arguments])\n",
            encoding="utf-8",
        )
        wrapper.chmod(0o700)

        source = "def test_selected_file_would_pass(): pass\n"
        test_file = self.root / "selected.py"
        test_file.write_text(source, encoding="utf-8")
        with patch("faultweft.sandbox.shutil.which", return_value=str(wrapper)):
            result = run_untrusted_test(
                test_file,
                untrusted_root=self.root,
                image_id=self.image_id,
                approved_image_id=self.image_id,
                expected_sha256=hashlib.sha256(source.encode("utf-8")).hexdigest(),
                approved=True,
            )

        safe_message = _safe_result_message(result, record_diagnostic=False)
        self.assertEqual(result.status, "runner_error", safe_message)
        self.assertIn("runtime_policy_stage_manifest_mismatch", safe_message)
        self.assertTrue(result.started)
        self.assertEqual(result.exit_code, 125)

    def test_timeout_removes_the_container_and_its_process_tree(self) -> None:
        source = """\
import subprocess
import time

def test_process_tree_does_not_end():
    subprocess.Popen(["/bin/sleep", "60"], start_new_session=True)
    while True:
        time.sleep(1)
"""
        containers_before = self._faultweft_containers()
        result = self.run_script(source, timeout=2)
        containers_after = self._faultweft_containers()
        self.assertEqual(result.status, "timed_out", _safe_result_message(result))
        self.assertEqual(containers_after - containers_before, set())

    @staticmethod
    def _faultweft_containers() -> set[str]:
        listing = subprocess.run(
            ["podman", "container", "list", "--all", "--format", "{{.Names}}"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
        return {name for name in listing.stdout.splitlines() if name.startswith("faultweft-test-")}

    def test_symlink_escape_is_rejected_before_process_start(self) -> None:
        outside = self.base / "outside.py"
        outside.write_text("def test_noop(): pass\n", encoding="utf-8")
        linked = self.root / "test_link.py"
        try:
            linked.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation is unavailable")

        with patch("faultweft.sandbox.subprocess.Popen") as process_start:
            result = run_untrusted_test(
                linked,
                untrusted_root=self.root,
                image_id=self.image_id,
                approved_image_id=self.image_id,
                expected_sha256=hashlib.sha256(outside.read_bytes()).hexdigest(),
                approved=True,
            )

        self.assertEqual(result.status, "invalid_path", _safe_result_message(result))
        self.assertFalse(result.started)
        process_start.assert_not_called()

    def test_parent_traversal_is_rejected_before_process_start(self) -> None:
        outside = self.base / "outside.py"
        outside.write_text("def test_noop(): pass\n", encoding="utf-8")
        traversal = self.root / ".." / "outside.py"

        with patch("faultweft.sandbox.subprocess.Popen") as process_start:
            result = run_untrusted_test(
                traversal,
                untrusted_root=self.root,
                image_id=self.image_id,
                approved_image_id=self.image_id,
                expected_sha256=hashlib.sha256(outside.read_bytes()).hexdigest(),
                approved=True,
            )

        self.assertEqual(result.status, "invalid_path", _safe_result_message(result))
        self.assertFalse(result.started)
        process_start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
