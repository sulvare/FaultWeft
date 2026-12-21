"""Linux-only, fail-closed execution of untrusted regression tests via Podman."""

from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Literal

from faultweft.regression_runner import MAX_CAPTURE_BYTES, _clean_output
from faultweft.sandbox_provenance import verify_image_provenance

SandboxStatus = Literal[
    "passed",
    "failed",
    "timed_out",
    "sandbox_unavailable",
    "runner_error",
    "approval_required",
    "invalid_path",
    "invalid_timeout",
    "invalid_image",
    "provenance_invalid",
]

MAX_TEST_BYTES = 256 * 1024
MAX_PACKAGE_FILES = 128
MAX_PACKAGE_BYTES = 4 * 1024 * 1024
MAX_STAGE_FILES = MAX_PACKAGE_FILES + 2
MAX_STAGE_ENTRIES = 512
MAX_STAGE_BYTES = MAX_PACKAGE_BYTES + MAX_TEST_BYTES
MAX_STAGE_MANIFEST_BYTES = 256 * 1024
MAX_STAGE_DEPTH = 32
MAX_TEST_TIMEOUT_SECONDS = 300
SANDBOX_PROFILE_LABEL = "org.faultweft.sandbox.profile"
SANDBOX_PROFILE_VALUE = "linux-rootless-v1"
_IMAGE_ID = re.compile(r"\Asha256:[0-9a-f]{64}\Z")
_IMAGE_ID_HEX = re.compile(r"\A(?:sha256:)?([0-9a-f]{64})\Z")
_TEST_SHA256 = re.compile(r"\A[0-9a-f]{64}\Z")
_REQUIRED_CONTROLLERS = {"cpu", "memory", "pids"}
_RUNTIME_ERROR_MARKERS = (
    (
        "runtime_option_rejected",
        ("unknown flag", "unknown option", "unrecognized option", "invalid option"),
    ),
    ("runtime_userns_setup_failed", ("user namespace", "userns", "newuidmap", "newgidmap")),
    ("runtime_cgroup_setup_failed", ("cgroup",)),
    ("runtime_network_setup_failed", ("network", "netavark", "aardvark")),
    (
        "runtime_image_setup_failed",
        (
            "image not known",
            "image not found",
            "no such image",
            "could not find image",
            "manifest unknown",
            "short-name",
        ),
    ),
    ("runtime_storage_setup_failed", ("storage driver", "graphroot", "overlay")),
    ("runtime_mount_relabel_failed", ("relabel", "selinux", "labeling")),
    (
        "runtime_mount_permission_denied",
        ("permission denied", "operation not permitted", "not shared"),
    ),
    (
        "runtime_mount_source_missing",
        ("no such file or directory", "not a directory", "does not exist"),
    ),
    (
        "runtime_mount_option_rejected",
        ("invalid mount", "invalid argument", "unknown mount option"),
    ),
    ("runtime_mount_setup_failed", ("mount", "bind mount")),
    (
        "runtime_permission_denied",
        ("permission denied", "operation not permitted", "access denied"),
    ),
)
_RUNTIME_MOUNT_TARGETS = (
    ("runtime_mount_dev_mqueue_failed", "/dev/mqueue"),
    ("runtime_mount_dev_pts_failed", "/dev/pts"),
    ("runtime_mount_tmpfs_dev_shm_failed", "/dev/shm"),
    ("runtime_mount_tmpfs_var_tmp_failed", "/var/tmp"),
    ("runtime_mount_tmpfs_tmp_failed", "/tmp"),
    ("runtime_mount_tmpfs_run_failed", "/run"),
    ("runtime_mount_resolver_failed", "/etc/resolv.conf"),
    ("runtime_mount_hostname_failed", "/etc/hostname"),
    ("runtime_mount_hosts_failed", "/etc/hosts"),
    ("runtime_mount_stage_failed", "/work"),
    ("runtime_mount_proc_failed", "/proc"),
    ("runtime_mount_sys_failed", "/sys"),
    ("runtime_mount_dev_failed", "/dev"),
)
_RUNNER_POLICY_ERROR_MARKERS = (
    ("runtime_policy_architecture_unsupported", ("only verified on x86_64",)),
    (
        "runtime_policy_identity_invalid",
        ("container user is not the configured unprivileged user",),
    ),
    ("runtime_policy_no_new_privileges_missing", ("no-new-privileges setting is missing",)),
    ("runtime_policy_seccomp_missing", ("seccomp syscall filter is missing",)),
    ("runtime_policy_capabilities_present", ("container still has effective capabilities",)),
    ("runtime_policy_unexpected_procfs_mounts", ("unexpected procfs mounts are present",)),
    ("runtime_policy_unexpected_sysfs_mounts", ("unexpected sysfs mounts are present",)),
    (
        "runtime_policy_unexpected_sysfs_block_mounts",
        ("unexpected sysfs_block mounts are present",),
    ),
    ("runtime_policy_unexpected_sysfs_bus_mounts", ("unexpected sysfs_bus mounts are present",)),
    (
        "runtime_policy_unexpected_sysfs_class_mounts",
        ("unexpected sysfs_class mounts are present",),
    ),
    (
        "runtime_policy_unexpected_sysfs_dev_block_mounts",
        ("unexpected sysfs_dev_block mounts are present",),
    ),
    (
        "runtime_policy_unexpected_sysfs_dev_block_root_mounts",
        ("unexpected sysfs_dev_block_root mounts are present",),
    ),
    (
        "runtime_policy_unexpected_sysfs_dev_block_root_filesystem_mounts",
        ("unexpected sysfs_dev_block_root_filesystem mounts are present",),
    ),
    (
        "runtime_policy_unexpected_sysfs_dev_block_root_flags_mounts",
        ("unexpected sysfs_dev_block_root_flags mounts are present",),
    ),
    (
        "runtime_policy_unexpected_sysfs_dev_block_root_size_mounts",
        ("unexpected sysfs_dev_block_root_size mounts are present",),
    ),
    (
        "runtime_policy_unexpected_sysfs_dev_block_nested_mounts",
        ("unexpected sysfs_dev_block_nested mounts are present",),
    ),
    (
        "runtime_policy_unexpected_sysfs_dev_char_mounts",
        ("unexpected sysfs_dev_char mounts are present",),
    ),
    (
        "runtime_policy_unexpected_sysfs_dev_other_mounts",
        ("unexpected sysfs_dev_other mounts are present",),
    ),
    (
        "runtime_policy_unexpected_sysfs_devices_mounts",
        ("unexpected sysfs_devices mounts are present",),
    ),
    ("runtime_policy_unexpected_sysfs_fs_mounts", ("unexpected sysfs_fs mounts are present",)),
    (
        "runtime_policy_unexpected_sysfs_kernel_mounts",
        ("unexpected sysfs_kernel mounts are present",),
    ),
    (
        "runtime_policy_unexpected_sysfs_hypervisor_mounts",
        ("unexpected sysfs_hypervisor mounts are present",),
    ),
    (
        "runtime_policy_unexpected_sysfs_module_mounts",
        ("unexpected sysfs_module mounts are present",),
    ),
    (
        "runtime_policy_unexpected_sysfs_power_mounts",
        ("unexpected sysfs_power mounts are present",),
    ),
    (
        "runtime_policy_unexpected_sysfs_subsystem_mounts",
        ("unexpected sysfs_subsystem mounts are present",),
    ),
    (
        "runtime_policy_unexpected_sysfs_firmware_mounts",
        ("unexpected sysfs_firmware mounts are present",),
    ),
    (
        "runtime_policy_unexpected_sysfs_other_mounts",
        ("unexpected sysfs_other mounts are present",),
    ),
    (
        "runtime_policy_unexpected_device_root_mounts",
        ("unexpected device_root mounts are present",),
    ),
    ("runtime_policy_unexpected_device_pts_mounts", ("unexpected device_pts mounts are present",)),
    (
        "runtime_policy_unexpected_device_pts_nested_mounts",
        ("unexpected device_pts_nested mounts are present",),
    ),
    (
        "runtime_policy_unexpected_device_ptmx_mounts",
        ("unexpected device_ptmx mounts are present",),
    ),
    (
        "runtime_policy_unexpected_device_console_mounts",
        ("unexpected device_console mounts are present",),
    ),
    (
        "runtime_policy_unexpected_device_kmsg_mounts",
        ("unexpected device_kmsg mounts are present",),
    ),
    (
        "runtime_policy_unexpected_device_null_mounts",
        ("unexpected device_null mounts are present",),
    ),
    (
        "runtime_policy_unexpected_device_random_mounts",
        ("unexpected device_random mounts are present",),
    ),
    (
        "runtime_policy_unexpected_device_tty_mounts",
        ("unexpected device_tty mounts are present",),
    ),
    (
        "runtime_policy_unexpected_device_urandom_mounts",
        ("unexpected device_urandom mounts are present",),
    ),
    (
        "runtime_policy_unexpected_device_zero_mounts",
        ("unexpected device_zero mounts are present",),
    ),
    (
        "runtime_policy_unexpected_device_mqueue_mounts",
        ("unexpected device_mqueue mounts are present",),
    ),
    (
        "runtime_policy_unexpected_device_mqueue_nested_mounts",
        ("unexpected device_mqueue_nested mounts are present",),
    ),
    ("runtime_policy_unexpected_device_shm_mounts", ("unexpected device_shm mounts are present",)),
    (
        "runtime_policy_unexpected_device_shm_nested_mounts",
        ("unexpected device_shm_nested mounts are present",),
    ),
    (
        "runtime_policy_unexpected_device_hugepages_mounts",
        ("unexpected device_hugepages mounts are present",),
    ),
    (
        "runtime_policy_hugepages_mount_missing",
        ("device_hugepages mask is not observable",),
    ),
    (
        "runtime_policy_hugepages_target_missing",
        ("device_hugepages mount target is missing",),
    ),
    (
        "runtime_policy_hugepages_filesystem_invalid",
        ("device_hugepages mount is not tmpfs",),
    ),
    (
        "runtime_policy_hugepages_readonly_missing",
        ("device_hugepages mount is not read-only",),
    ),
    (
        "runtime_policy_hugepages_not_empty",
        ("device_hugepages mount is not empty",),
    ),
    (
        "runtime_policy_unexpected_device_other_mounts",
        ("unexpected device_other mounts are present",),
    ),
    (
        "runtime_policy_unexpected_device_other_nested_mounts",
        ("unexpected device_other_nested mounts are present",),
    ),
    ("runtime_policy_unexpected_device_mounts", ("unexpected device mounts are present",)),
    ("runtime_policy_unexpected_config_mounts", ("unexpected config mounts are present",)),
    ("runtime_policy_unexpected_runtime_mounts", ("unexpected runtime mounts are present",)),
    ("runtime_policy_unexpected_image_mounts", ("unexpected image mounts are present",)),
    ("runtime_policy_unexpected_other_mounts", ("unexpected other mounts are present",)),
    ("runtime_policy_rootfs_writable", ("container root filesystem is writable",)),
    ("runtime_policy_stage_writable", ("staged test files are writable",)),
    (
        "runtime_policy_stage_identity_missing",
        ("expected stage identity is missing", "expected stage identity or manifest is missing"),
    ),
    ("runtime_policy_stage_source_mismatch", ("staging mount source does not match this run",)),
    ("runtime_policy_stage_type_invalid", ("staging mount is not a directory",)),
    ("runtime_policy_stage_device_mismatch", ("staging mount device does not match this run",)),
    ("runtime_policy_stage_inode_mismatch", ("staging mount inode does not match this run",)),
    ("runtime_policy_stage_manifest_invalid", ("expected stage manifest digest is invalid",)),
    (
        "runtime_policy_stage_manifest_mismatch",
        (
            "staged content manifest could not be verified",
            "staged content manifest does not match this run",
        ),
    ),
    ("runtime_policy_hosts_mounted", ("host name data is mounted in the container",)),
    ("runtime_policy_image_volume_mounted", ("image-declared volume is mounted in the container",)),
    (
        "runtime_policy_resolver_invalid",
        ("resolver data is not the expected empty read-only file",),
    ),
    ("runtime_policy_tmpfs_flags_missing", ("tmpfs mount flags are missing",)),
    ("runtime_policy_tmpfs_size_missing", ("tmpfs size limit is missing",)),
    ("runtime_policy_memory_limit_missing", ("memory limit is not effective",)),
    ("runtime_policy_swap_enabled", ("swap is not disabled",)),
    ("runtime_policy_pids_limit_missing", ("process limit is not effective",)),
    ("runtime_policy_cpu_limit_missing", ("cpu quota is not effective",)),
    ("runtime_policy_nofile_limit_missing", ("file descriptor limit is not effective",)),
    ("runtime_policy_network_interface_present", ("unexpected network interface is present",)),
    ("runtime_policy_network_route_present", ("non-loopback network route is present",)),
    ("runtime_policy_rootfs_not_readonly", ("root filesystem is not read-only",)),
    (
        "runtime_policy_landlock_thread_order",
        ("landlock must be applied before additional threads start",),
    ),
    ("runtime_policy_landlock_unsupported", ("landlock abi 3 or newer is required",)),
    ("runtime_policy_child_cleanup_failed", ("could not terminate test child processes",)),
)
_SAFE_DEVICE_MOUNT_CLASSES = frozenset(
    {
        "device_root",
        "device_pts",
        "device_pts_nested",
        "device_ptmx",
        "device_console",
        "device_kmsg",
        "device_null",
        "device_random",
        "device_tty",
        "device_urandom",
        "device_zero",
        "device_mqueue",
        "device_mqueue_nested",
        "device_shm",
        "device_shm_nested",
        "device_hugepages",
        "device_other",
        "device_other_nested",
    }
)
# Keep the public API closed until the real Linux attack job is green.
SANDBOX_BACKEND_VERIFIED = False
_LOCKED_CONTAINERS_CONFIG = """\
[containers]
default_capabilities = []
devices = []
env = []
env_host = false
host_containers_internal_ip = "none"
http_proxy = false
mounts = []
no_hosts = true
volumes = []

[engine]
hooks_dir = [{hooks_dir}]
image_volume_mode = "ignore"
"""


@dataclass(frozen=True, slots=True)
class UntrustedTestResult:
    """Bounded result from the Linux rootless-container sandbox backend."""

    status: SandboxStatus
    started: bool
    exit_code: int | None
    duration_seconds: float
    stdout: str
    stderr: str


class _BoundedCapture:
    """Drain a runtime pipe while retaining no more than the configured limit."""

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._truncated = False
        self._lock = threading.Lock()

    def drain(self, stream: BinaryIO) -> None:
        try:
            while chunk := stream.read(8192):
                with self._lock:
                    remaining = MAX_CAPTURE_BYTES - len(self._buffer)
                    if remaining > 0:
                        self._buffer.extend(chunk[:remaining])
                    if len(chunk) > max(remaining, 0):
                        self._truncated = True
        except (OSError, ValueError):
            return

    def snapshot(self) -> tuple[str, bool]:
        with self._lock:
            return bytes(self._buffer).decode("utf-8", errors="replace"), self._truncated


def run_untrusted_test(
    test_path: str | Path,
    *,
    untrusted_root: str | Path,
    image_id: str,
    approved_image_id: str | None = None,
    image_archive_path: str | Path | None = None,
    provenance_statement_path: str | Path | None = None,
    provenance_signature_path: str | Path | None = None,
    expected_sha256: str | None = None,
    approved: bool = False,
    timeout_seconds: int | float = 30,
) -> UntrustedTestResult:
    """Run one selected test in the verified, rootless Linux Podman backend.

    Windows, macOS, missing runtimes, incomplete kernel protections, and
    unpinned/unavailable images fail closed. The backend remains disabled until
    Linux attacks, signed image provenance, and independent security review pass.
    Runtime image setup is always local and never downloaded.
    """
    if approved is not True:
        return _result("approval_required", "Explicit test approval is required.")
    if not isinstance(expected_sha256, str) or _TEST_SHA256.fullmatch(expected_sha256) is None:
        return _result(
            "approval_required",
            "Approve the SHA-256 hash of the exact test file before execution.",
        )
    if approved_image_id != image_id:
        return _result(
            "approval_required",
            "Confirm the exact sandbox image digest from a trusted build before execution.",
        )
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
        return _result("invalid_timeout", "Timeout must be between 1 and 300 seconds.")
    if isinstance(timeout_seconds, float) and not math.isfinite(timeout_seconds):
        return _result("invalid_timeout", "Timeout must be between 1 and 300 seconds.")
    if not 1 <= timeout_seconds <= MAX_TEST_TIMEOUT_SECONDS:
        return _result("invalid_timeout", "Timeout must be between 1 and 300 seconds.")
    if not isinstance(image_id, str) or _IMAGE_ID.fullmatch(image_id) is None:
        return _result(
            "invalid_image",
            "Use the exact local sha256 image ID from the FaultWeft sandbox image.",
        )
    if not SANDBOX_BACKEND_VERIFIED:
        return _result(
            "sandbox_unavailable",
            "The sandbox is disabled until its Linux attack suite passes in CI.",
        )
    if (
        sys.platform != "linux"
        or not hasattr(os, "getuid")
        or os.getuid() == 0
        or platform.machine().lower() not in {"x86_64", "amd64"}
    ):
        return _result(
            "sandbox_unavailable",
            "The verified backend is available only to non-root x86_64 Linux users.",
        )

    if not verify_image_provenance(
        image_archive_path,
        provenance_statement_path,
        provenance_signature_path,
        image_id=image_id,
    ):
        return _result(
            "provenance_invalid",
            "A trusted signature for this exact local sandbox image is required.",
        )

    runtime = shutil.which("podman")
    if runtime is None:
        return _result(
            "sandbox_unavailable",
            "Rootless Podman is not installed; the test was not opened or run.",
        )
    try:
        with tempfile.TemporaryDirectory(
            prefix="faultweft-sandbox-config-", dir="/tmp"
        ) as config_name:
            config_file, config_home = _prepare_runtime_config(Path(config_name))
            runtime_env = _runtime_environment(config_file, config_home)
            if not _verify_runtime(runtime, runtime_env, image_id):
                if not _load_verified_image(runtime, runtime_env, image_archive_path):
                    return _result(
                        "sandbox_unavailable",
                        "The signed local sandbox image could not be loaded by Podman.",
                    )
                if not _verify_runtime(runtime, runtime_env, image_id):
                    return _result(
                        "sandbox_unavailable",
                        "Podman protections or the pinned local image could not be verified.",
                    )

            try:
                source = _read_selected_test(test_path, untrusted_root)
            except (OSError, TypeError, ValueError):
                return _result(
                    "invalid_path",
                    "Test must be a regular .py file below the selected untrusted root.",
                )
            if hashlib.sha256(source).hexdigest() != expected_sha256:
                return _result(
                    "approval_required",
                    "The test changed after approval; review its SHA-256 hash again.",
                )
            with tempfile.TemporaryDirectory(prefix="faultweft-sandbox-", dir="/tmp") as temp_name:
                private_root = Path(temp_name)
                stage = _create_private_stage(private_root)
                try:
                    _prepare_stage(stage, source)
                    _make_stage_read_only(stage)
                    return _execute_container(
                        runtime,
                        runtime_env,
                        stage,
                        image_id,
                        timeout_seconds=float(timeout_seconds),
                    )
                finally:
                    _make_stage_writable(stage)
    except (OSError, RuntimeError, ValueError) as exc:
        return _result(
            "runner_error",
            f"Sandbox staging or cleanup failed ({type(exc).__name__}); test status is unknown.",
        )


def _load_verified_image(
    runtime: str,
    environment: dict[str, str],
    archive_path: str | Path | None,
) -> bool:
    """Load only the archive whose signature and digest were checked above."""
    if archive_path is None:
        return False
    try:
        loaded = subprocess.run(
            [runtime, "load", "--input", str(archive_path)],
            capture_output=True,
            text=True,
            env=environment,
            shell=False,
            close_fds=True,
            timeout=120,
            check=False,
        )
        return loaded.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _prepare_runtime_config(directory: Path) -> tuple[Path, Path]:
    """Use private empty hooks/mount configs and lock container defaults."""
    config_file = directory / "containers.conf"
    hooks_dir = directory / "empty-hooks"
    hooks_dir.mkdir(mode=0o500)
    config = _LOCKED_CONTAINERS_CONFIG.format(hooks_dir=json.dumps(str(hooks_dir)))
    config_file.write_text(config, encoding="utf-8")
    config_file.chmod(0o400)

    config_home = directory / "xdg"
    containers_config = config_home / "containers"
    containers_config.mkdir(parents=True, mode=0o700)
    mounts_file = containers_config / "mounts.conf"
    mounts_file.write_text("", encoding="utf-8")
    mounts_file.chmod(0o400)
    return config_file, config_home


def _runtime_environment(config_file: Path, config_home: Path) -> dict[str, str]:
    """Keep only host variables needed by rootless Podman; none enter the container."""
    allowed = (
        "PATH",
        "HOME",
        "XDG_RUNTIME_DIR",
        "DBUS_SESSION_BUS_ADDRESS",
        "LANG",
        "LC_ALL",
    )
    environment = {name: os.environ[name] for name in allowed if name in os.environ}
    environment["TMPDIR"] = "/tmp"
    environment["CONTAINERS_CONF"] = str(config_file)
    environment["XDG_CONFIG_HOME"] = str(config_home)
    environment["FAULTWEFT_PODMAN_HOOKS_DIR"] = str(config_file.parent / "empty-hooks")
    return environment


def _verify_runtime(runtime: str, environment: dict[str, str], image_id: str) -> bool:
    try:
        normalized_image_id = _normalize_image_id(image_id)
        if normalized_image_id is None:
            return False
        info = subprocess.run(
            [runtime, "info", "--format", "json"],
            capture_output=True,
            text=True,
            env=environment,
            shell=False,
            close_fds=True,
            timeout=10,
            check=False,
        )
        if info.returncode != 0:
            return False
        payload = json.loads(info.stdout)
        host = payload["host"]
        security = host["security"]
        if not security.get("rootless") or not security.get("seccompEnabled"):
            return False
        if str(host.get("cgroupManager")) != "systemd":
            return False
        if str(host.get("cgroupVersion")).lower().removeprefix("v") != "2":
            return False
        if not _REQUIRED_CONTROLLERS.issubset(set(host.get("cgroupControllers", []))):
            return False

        inspected = subprocess.run(
            [
                runtime,
                "image",
                "inspect",
                "--format",
                f'{{{{.Id}}}}|{{{{index .Config.Labels "{SANDBOX_PROFILE_LABEL}"}}}}',
                image_id.removeprefix("sha256:"),
            ],
            capture_output=True,
            text=True,
            env=environment,
            shell=False,
            close_fds=True,
            timeout=10,
            check=False,
        )
        if inspected.returncode != 0:
            return False
        observed_id, separator, profile = inspected.stdout.strip().partition("|")
        return (
            separator == "|"
            and _normalize_image_id(observed_id) == normalized_image_id
            and profile == SANDBOX_PROFILE_VALUE
        )
    except (
        OSError,
        UnicodeError,
        subprocess.SubprocessError,
        json.JSONDecodeError,
        KeyError,
        TypeError,
    ):
        return False


def _normalize_image_id(value: str) -> str | None:
    match = _IMAGE_ID_HEX.fullmatch(value)
    return f"sha256:{match.group(1)}" if match else None


def _read_selected_test(test_path: str | Path, untrusted_root: str | Path) -> bytes:
    root = Path(untrusted_root).expanduser().resolve(strict=True)
    root_details = root.stat()
    if not stat.S_ISDIR(root_details.st_mode):
        raise ValueError("untrusted root must be a directory")
    supplied = Path(test_path).expanduser()
    if ".." in supplied.parts:
        raise ValueError("parent traversal is not accepted")
    lexical = Path(os.path.abspath(supplied if supplied.is_absolute() else root / supplied))
    relative = lexical.relative_to(root)
    if not relative.parts or any(part in {"", ".", ".."} for part in relative.parts):
        raise ValueError("invalid relative test path")
    if lexical.suffix.casefold() != ".py":
        raise ValueError("only Python test files are accepted")

    directory_flags = os.O_RDONLY | _required_open_flags("O_DIRECTORY", "O_CLOEXEC", "O_NOFOLLOW")
    root_fd = _open_directory_no_follow(root, directory_flags)
    current_fd = root_fd
    try:
        opened_root = os.fstat(root_fd)
        if (opened_root.st_dev, opened_root.st_ino) != (
            root_details.st_dev,
            root_details.st_ino,
        ):
            raise ValueError("untrusted root changed while it was opened")
        for component in relative.parts[:-1]:
            next_fd = os.open(component, directory_flags, dir_fd=current_fd)
            if current_fd != root_fd:
                os.close(current_fd)
            current_fd = next_fd
        file_fd = os.open(
            relative.parts[-1],
            os.O_RDONLY | _required_open_flags("O_CLOEXEC", "O_NOFOLLOW"),
            dir_fd=current_fd,
        )
        try:
            metadata = os.fstat(file_fd)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > MAX_TEST_BYTES:
                raise ValueError("test is not a bounded regular file")
            chunks = bytearray()
            while len(chunks) <= MAX_TEST_BYTES:
                chunk = os.read(file_fd, min(64 * 1024, MAX_TEST_BYTES + 1 - len(chunks)))
                if not chunk:
                    break
                chunks.extend(chunk)
            if len(chunks) > MAX_TEST_BYTES:
                raise ValueError("test file is too large")
            return bytes(chunks)
        finally:
            os.close(file_fd)
    finally:
        if current_fd != root_fd:
            os.close(current_fd)
        os.close(root_fd)


def _open_directory_no_follow(path: Path, flags: int) -> int:
    """Open an absolute directory one component at a time without following symlinks."""
    if not path.is_absolute() or path.anchor != os.sep:
        raise ValueError("untrusted root must be an absolute POSIX path")
    current_fd = os.open(os.sep, flags)
    try:
        for component in path.parts[1:]:
            next_fd = os.open(component, flags, dir_fd=current_fd)
            os.close(current_fd)
            current_fd = next_fd
        return current_fd
    except OSError:
        os.close(current_fd)
        raise


def _required_open_flags(*names: str) -> int:
    flags = 0
    for name in names:
        value = getattr(os, name, None)
        if not isinstance(value, int) or isinstance(value, bool):
            raise OSError(f"required POSIX open flag is unavailable: {name}")
        flags |= value
    return flags


def _prepare_stage(stage: Path, test_source: bytes) -> None:
    resolver_file = stage / "empty-resolv.conf"
    resolver_file.write_bytes(b"")
    resolver_file.chmod(0o444)

    test_destination = stage / "test_faultweft_case.py"
    test_destination.write_bytes(test_source)
    test_destination.chmod(0o444)

    package_source = Path(__file__).resolve().parent
    package_destination = stage / "faultweft"
    package_destination.mkdir(mode=0o700)
    copied_files = 0
    copied_bytes = 0
    directories: list[Path] = [package_destination]
    for current, child_dirs, filenames in os.walk(package_source, followlinks=False):
        current_path = Path(current)
        relative_directory = current_path.relative_to(package_source)
        destination_directory = package_destination / relative_directory
        for directory_name in child_dirs:
            source_directory = current_path / directory_name
            if source_directory.is_symlink():
                raise ValueError("package source contains a symlink")
            destination = destination_directory / directory_name
            destination.mkdir(mode=0o700)
            directories.append(destination)
        for filename in filenames:
            source_file = current_path / filename
            if source_file.is_symlink():
                raise ValueError("package source contains a symlink")
            if source_file.suffix != ".py":
                continue
            source_stat = source_file.stat(follow_symlinks=False)
            if not stat.S_ISREG(source_stat.st_mode):
                raise ValueError("package source contains a non-regular file")
            if source_stat.st_size > MAX_PACKAGE_BYTES - copied_bytes:
                raise ValueError("package source exceeds the staging limit")
            flags = os.O_RDONLY | _required_open_flags("O_CLOEXEC", "O_NOFOLLOW")
            descriptor = os.open(source_file, flags)
            try:
                opened_stat = os.fstat(descriptor)
                if (
                    not stat.S_ISREG(opened_stat.st_mode)
                    or opened_stat.st_ino != source_stat.st_ino
                ):
                    raise ValueError("package source changed while staging")
                content = bytearray()
                while len(content) <= source_stat.st_size:
                    chunk = os.read(
                        descriptor,
                        min(64 * 1024, source_stat.st_size + 1 - len(content)),
                    )
                    if not chunk:
                        break
                    content.extend(chunk)
                if len(content) != source_stat.st_size:
                    raise ValueError("package source changed while staging")
            finally:
                os.close(descriptor)
            destination_file = destination_directory / filename
            destination_file.write_bytes(bytes(content))
            destination_file.chmod(0o444)
            copied_files += 1
            copied_bytes += len(content)
            if copied_files > MAX_PACKAGE_FILES:
                raise ValueError("package has too many files")

    for directory in reversed(directories):
        directory.chmod(0o555)


def _create_private_stage(private_root: Path) -> Path:
    """Keep the writable temp root private while the staged test is read-only."""
    root_details = private_root.stat(follow_symlinks=False)
    if not stat.S_ISDIR(root_details.st_mode) or stat.S_IMODE(root_details.st_mode) & 0o077:
        raise PermissionError("sandbox staging parent is not private")
    stage = private_root / "stage"
    stage.mkdir(mode=0o700)
    stage_details = stage.stat(follow_symlinks=False)
    if not stat.S_ISDIR(stage_details.st_mode) or stat.S_IMODE(stage_details.st_mode) & 0o077:
        raise PermissionError("sandbox staging directory is not private")
    return stage


def _make_stage_read_only(stage: Path) -> None:
    for current, child_dirs, _ in os.walk(stage, topdown=False):
        for directory_name in child_dirs:
            (Path(current) / directory_name).chmod(0o555)
        Path(current).chmod(0o555)


def _make_stage_writable(stage: Path) -> None:
    for current, child_dirs, _ in os.walk(stage, topdown=True):
        current_path = Path(current)
        current_path.chmod(0o700)
        for directory_name in child_dirs:
            (current_path / directory_name).chmod(0o700)


def _stage_manifest_digest(stage: Path) -> str:
    """Hash the exact bounded tree exposed to the container, rejecting links and special files."""
    root_stat = os.lstat(stage)
    if not stat.S_ISDIR(root_stat.st_mode):
        raise ValueError("sandbox stage is not a directory")

    entries: list[list[str | int]] = []
    file_count = 0
    total_bytes = 0
    flags = os.O_RDONLY
    if os.name != "nt":
        flags |= _required_open_flags("O_CLOEXEC", "O_NOFOLLOW")

    def visit(directory: Path, relative_parent: str, depth: int) -> None:
        nonlocal file_count, total_bytes
        if depth > MAX_STAGE_DEPTH:
            raise ValueError("sandbox stage exceeds its depth limit")
        before = os.lstat(directory)
        if not stat.S_ISDIR(before.st_mode):
            raise ValueError("sandbox stage contains a non-directory entry")
        with os.scandir(directory) as children:
            for child in children:
                relative = f"{relative_parent}/{child.name}" if relative_parent else child.name
                details = os.lstat(child.path)
                if stat.S_ISDIR(details.st_mode):
                    if len(entries) >= MAX_STAGE_ENTRIES:
                        raise ValueError("sandbox stage exceeds its entry limit")
                    entries.append([relative, "directory", stat.S_IMODE(details.st_mode)])
                    visit(Path(child.path), relative, depth + 1)
                    continue
                if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
                    raise ValueError("sandbox stage contains a linked or non-regular file")
                if details.st_size > MAX_STAGE_BYTES - total_bytes:
                    raise ValueError("sandbox stage exceeds its byte limit")
                if file_count >= MAX_STAGE_FILES or len(entries) >= MAX_STAGE_ENTRIES:
                    raise ValueError("sandbox stage exceeds its entry limit")
                file_count += 1

                descriptor = os.open(child.path, flags)
                try:
                    opened_stat = os.fstat(descriptor)
                    if (
                        not stat.S_ISREG(opened_stat.st_mode)
                        or opened_stat.st_nlink != 1
                        or (opened_stat.st_dev, opened_stat.st_ino, opened_stat.st_size)
                        != (details.st_dev, details.st_ino, details.st_size)
                    ):
                        raise ValueError("sandbox stage changed while hashing")
                    file_hash = hashlib.sha256()
                    bytes_read = 0
                    while True:
                        chunk = os.read(descriptor, 64 * 1024)
                        if not chunk:
                            break
                        bytes_read += len(chunk)
                        if bytes_read > details.st_size:
                            raise ValueError("sandbox stage changed while hashing")
                        file_hash.update(chunk)
                    final_stat = os.fstat(descriptor)
                    if (
                        bytes_read != details.st_size
                        or (final_stat.st_dev, final_stat.st_ino, final_stat.st_size)
                        != (details.st_dev, details.st_ino, details.st_size)
                        or final_stat.st_mtime_ns != details.st_mtime_ns
                        or final_stat.st_ctime_ns != details.st_ctime_ns
                    ):
                        raise ValueError("sandbox stage changed while hashing")
                finally:
                    os.close(descriptor)
                entries.append(
                    [
                        relative,
                        "file",
                        stat.S_IMODE(details.st_mode),
                        details.st_size,
                        file_hash.hexdigest(),
                    ]
                )
                total_bytes += bytes_read
                if len(entries) > MAX_STAGE_ENTRIES:
                    raise ValueError("sandbox stage exceeds its entry limit")
        after = os.lstat(directory)
        if (before.st_dev, before.st_ino, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_dev,
            after.st_ino,
            after.st_mtime_ns,
            after.st_ctime_ns,
        ):
            raise ValueError("sandbox stage changed while hashing")

    visit(stage, "", 0)

    entries.sort(key=lambda entry: str(entry[0]))
    manifest = json.dumps(
        {"version": 1, "entries": entries}, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")
    if len(manifest) > MAX_STAGE_MANIFEST_BYTES:
        raise ValueError("sandbox stage manifest exceeds its size limit")
    return hashlib.sha256(manifest).hexdigest()


def _execute_container(
    runtime: str,
    environment: dict[str, str],
    stage: Path,
    image_id: str,
    *,
    timeout_seconds: float,
) -> UntrustedTestResult:
    name = f"faultweft-test-{uuid.uuid4().hex}"
    stage_stat = stage.stat()
    stage_manifest_digest = _stage_manifest_digest(stage)
    command = [
        runtime,
        f"--hooks-dir={environment['FAULTWEFT_PODMAN_HOOKS_DIR']}",
        "run",
        "--rm",
        "--name",
        name,
        "--pull=never",
        "--network=none",
        "--no-hosts",
        "--hostname=faultweft-sandbox",
        "--image-volume=ignore",
        "--read-only",
        "--read-only-tmpfs=false",
        "--userns=keep-id:uid=65534,gid=65534",
        "--user=65534:65534",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--security-opt=mask=/dev/full",
        "--security-opt=mask=/dev/tty",
        "--pids-limit=32",
        "--cgroup-conf=memory.swap.max=0",
        "--memory=256m",
        "--cpus=1",
        "--ulimit=nofile=64:64",
        "--ulimit=core=0:0",
        "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777",
        "--tmpfs=/var/tmp:rw,noexec,nosuid,nodev,size=8m,mode=1777",
        "--tmpfs=/run:rw,noexec,nosuid,nodev,size=8m,mode=0755",
        "--tmpfs=/dev/shm:rw,noexec,nosuid,nodev,size=8m,mode=1777",
        "--tmpfs=/dev/hugepages:ro,noexec,nosuid,nodev,size=64k,mode=0755,notmpcopyup",
        "--volume",
        f"{stage}:/work:ro,Z",
        "--volume",
        f"{stage / 'empty-resolv.conf'}:/etc/resolv.conf:ro,Z",
        "--workdir=/work",
        "--env=HOME=/tmp",
        "--env=PYTHONNOUSERSITE=1",
        "--env=PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
        f"--env=FAULTWEFT_STAGE_DEVICE={stage_stat.st_dev}",
        f"--env=FAULTWEFT_STAGE_MANIFEST_SHA256={stage_manifest_digest}",
        "--entrypoint=/usr/local/bin/python",
        image_id.removeprefix("sha256:"),
        "-I",
        "-S",
        "/opt/faultweft-sandbox/runner.py",
        "/work/test_faultweft_case.py",
    ]
    started = time.monotonic()
    try:
        process = subprocess.Popen(
            command,
            cwd="/tmp",
            env=environment,
            shell=False,
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError:
        return UntrustedTestResult(
            "runner_error", False, None, 0.0, "", "Sandbox could not be started."
        )

    assert process.stdout is not None
    assert process.stderr is not None
    stdout_capture = _BoundedCapture()
    stderr_capture = _BoundedCapture()
    readers = (
        threading.Thread(target=stdout_capture.drain, args=(process.stdout,), daemon=True),
        threading.Thread(target=stderr_capture.drain, args=(process.stderr,), daemon=True),
    )
    for reader in readers:
        reader.start()

    timed_out = False
    wait_failed = False
    exit_code: int | None = None
    cleanup_ok = True
    try:
        try:
            exit_code = process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_container(runtime, environment, name)
            try:
                exit_code = process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                try:
                    exit_code = process.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    wait_failed = True
        except OSError:
            wait_failed = True
            _kill_container(runtime, environment, name)
    finally:
        cleanup_ok = _remove_container(runtime, environment, name)
        for reader in readers:
            reader.join(timeout=1)
        for stream in (process.stdout, process.stderr):
            try:
                stream.close()
            except (OSError, ValueError):
                pass
        for reader in readers:
            reader.join(timeout=1)

    stdout_text, stdout_truncated = stdout_capture.snapshot()
    stderr_text, stderr_truncated = stderr_capture.snapshot()
    cleaned_stdout = _clean_output(stdout_text, truncated=stdout_truncated)
    cleaned_stderr = _clean_output(stderr_text, truncated=stderr_truncated)
    duration = round(time.monotonic() - started, 3)
    if wait_failed or not cleanup_ok or exit_code == 125:
        reasons = []
        if wait_failed:
            reasons.append("runtime_wait_failed")
        if not cleanup_ok:
            reasons.append("container_cleanup_unverified")
        if exit_code == 125:
            reasons.append("runtime_exit_125")
            reasons.append(_classify_runtime_error(stderr_text))
        return UntrustedTestResult(
            "runner_error",
            True,
            exit_code,
            duration,
            cleaned_stdout,
            "Sandbox status or cleanup could not be verified (" + ",".join(reasons) + ").",
        )
    return UntrustedTestResult(
        "timed_out" if timed_out else "passed" if exit_code == 0 else "failed",
        True,
        None if timed_out else exit_code,
        duration,
        cleaned_stdout,
        cleaned_stderr,
    )


def _classify_runtime_error(stderr_text: str) -> str:
    """Map runtime output to one fixed category without returning its contents."""
    normalized = stderr_text.casefold()
    policy_prefix = "faultweft sandbox policy check failed:"
    if normalized.lstrip().startswith(policy_prefix):
        policy_error = normalized.lstrip()[len(policy_prefix) :]
        device_mount = re.search(
            r"unexpected (device_[a-z0-9._-]{1,41}) mounts are present",
            policy_error,
        )
        if device_mount is not None:
            device_class = device_mount.group(1)
            if device_class in _SAFE_DEVICE_MOUNT_CLASSES:
                return f"runtime_policy_unexpected_{device_class}_mounts"
            return "runtime_policy_unexpected_device_other_mounts"
        for category, policy_markers in _RUNNER_POLICY_ERROR_MARKERS:
            if any(marker in policy_error for marker in policy_markers):
                return category
        return "runtime_policy_error_unclassified"
    deferred_categories = {"runtime_storage_setup_failed", "runtime_mount_setup_failed"}
    for category, runtime_markers in _RUNTIME_ERROR_MARKERS:
        if category in deferred_categories:
            continue
        if any(marker in normalized for marker in runtime_markers):
            return category
    if "mount" in normalized:
        for target_category, target in _RUNTIME_MOUNT_TARGETS:
            boundary = rf"{re.escape(target)}(?=[\\s:'\"`,]|$)"
            if re.search(boundary, normalized):
                return target_category
        if "tmpfs" in normalized:
            return "runtime_mount_tmpfs_setup_failed"
        if "bind mount" in normalized or "volume" in normalized:
            return "runtime_mount_bind_setup_failed"
    for category, runtime_markers in _RUNTIME_ERROR_MARKERS:
        if category in deferred_categories and any(
            marker in normalized for marker in runtime_markers
        ):
            return category
    return "runtime_error_unclassified"


def _kill_container(runtime: str, environment: dict[str, str], name: str) -> None:
    try:
        subprocess.run(
            [runtime, "kill", "--signal", "KILL", name],
            capture_output=True,
            env=environment,
            shell=False,
            close_fds=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return


def _remove_container(runtime: str, environment: dict[str, str], name: str) -> bool:
    try:
        exists = subprocess.run(
            [runtime, "container", "exists", name],
            capture_output=True,
            env=environment,
            shell=False,
            close_fds=True,
            timeout=5,
            check=False,
        )
        if exists.returncode not in {0, 1}:
            return False
        if exists.returncode == 0:
            _kill_container(runtime, environment, name)
            removed = subprocess.run(
                [runtime, "rm", "--force", name],
                capture_output=True,
                env=environment,
                shell=False,
                close_fds=True,
                timeout=5,
                check=False,
            )
            if removed.returncode != 0:
                return False
        remaining = subprocess.run(
            [runtime, "container", "exists", name],
            capture_output=True,
            env=environment,
            shell=False,
            close_fds=True,
            timeout=5,
            check=False,
        )
        return remaining.returncode == 1
    except (OSError, subprocess.SubprocessError):
        return False


def _result(status: SandboxStatus, message: str) -> UntrustedTestResult:
    return UntrustedTestResult(status, False, None, 0.0, "", message)
