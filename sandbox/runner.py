"""Container entry point. Verify runtime policy before importing staged tests."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import resource
import signal
import socket
import stat
import sys
import sysconfig

EXPECTED_MEMORY = "268435456"
EXPECTED_PIDS = "32"
EXPECTED_CPU = "100000 100000"
EXPECTED_NOFILE = 64
MAX_STAGE_FILES = 130
MAX_STAGE_ENTRIES = 512
MAX_STAGE_BYTES = 4 * 1024 * 1024 + 256 * 1024
MAX_STAGE_MANIFEST_BYTES = 256 * 1024
MAX_STAGE_DEPTH = 32
# Podman masks or makes these built-in OCI paths read-only; other mounts fail closed.
_ALLOWED_MOUNTPOINTS = {
    "/",
    "/dev",
    "/dev/full",
    "/dev/hugepages",
    "/dev/mqueue",
    "/dev/null",
    "/dev/pts",
    "/dev/random",
    "/dev/shm",
    "/dev/tty",
    "/dev/urandom",
    "/dev/zero",
    "/etc/hostname",
    "/etc/resolv.conf",
    "/proc",
    "/proc/acpi",
    "/proc/asound",
    "/proc/bus",
    "/proc/fs",
    "/proc/irq",
    "/proc/kcore",
    "/proc/keys",
    "/proc/latency_stats",
    "/proc/sched_debug",
    "/proc/scsi",
    "/proc/sys",
    "/proc/sysrq-trigger",
    "/proc/timer_list",
    "/proc/timer_stats",
    "/run",
    "/run/.containerenv",
    "/sys",
    "/sys/dev/block",
    "/sys/devices/virtual/powercap",
    "/sys/firmware",
    "/sys/fs/cgroup",
    "/sys/fs/selinux",
    "/tmp",
    "/var/tmp",
    "/work",
}
_DEVICE_MOUNT_CLASSES = {
    "console": "device_console",
    "kmsg": "device_kmsg",
    "hugepages": "device_hugepages",
    "mqueue": "device_mqueue",
    "null": "device_null",
    "pts": "device_pts",
    "ptmx": "device_ptmx",
    "random": "device_random",
    "shm": "device_shm",
    "tty": "device_tty",
    "urandom": "device_urandom",
    "zero": "device_zero",
}
_DEVICE_NESTED_MOUNT_CLASSES = {
    "mqueue": "device_mqueue_nested",
    "pts": "device_pts_nested",
    "shm": "device_shm_nested",
}
_MOUNTPOINT_CLASSES = (
    ("/proc", "procfs"),
    ("/sys/block", "sysfs_block"),
    ("/sys/bus", "sysfs_bus"),
    ("/sys/class", "sysfs_class"),
    ("/sys/dev/block", "sysfs_dev_block"),
    ("/sys/dev/char", "sysfs_dev_char"),
    ("/sys/dev", "sysfs_dev_other"),
    ("/sys/devices", "sysfs_devices"),
    ("/sys/fs", "sysfs_fs"),
    ("/sys/hypervisor", "sysfs_hypervisor"),
    ("/sys/kernel", "sysfs_kernel"),
    ("/sys/module", "sysfs_module"),
    ("/sys/power", "sysfs_power"),
    ("/sys/subsystem", "sysfs_subsystem"),
    ("/sys/firmware", "sysfs_firmware"),
    ("/sys", "sysfs_other"),
    ("/dev", "device"),
    ("/etc", "config"),
    ("/run", "runtime"),
    ("/opt", "image"),
)
_MOUNTPOINT_CLASS_ORDER = (
    "procfs",
    "sysfs_block",
    "sysfs_bus",
    "sysfs_class",
    "sysfs_dev_block",
    "sysfs_dev_block_root",
    "sysfs_dev_block_nested",
    "sysfs_dev_char",
    "sysfs_dev_other",
    "sysfs_devices",
    "sysfs_fs",
    "sysfs_hypervisor",
    "sysfs_kernel",
    "sysfs_module",
    "sysfs_power",
    "sysfs_subsystem",
    "sysfs_firmware",
    "sysfs_other",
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
    "device_other_nested",
    "device_other",
    "device",
    "config",
    "runtime",
    "image",
    "other",
)
LANDLOCK_CREATE_RULESET_SYSCALL = 444
LANDLOCK_ADD_RULE_SYSCALL = 445
LANDLOCK_RESTRICT_SELF_SYSCALL = 446
LANDLOCK_CREATE_RULESET_VERSION = 1
LANDLOCK_RULE_PATH_BENEATH = 1

LANDLOCK_ACCESS_FS_EXECUTE = 1 << 0
LANDLOCK_ACCESS_FS_WRITE_FILE = 1 << 1
LANDLOCK_ACCESS_FS_READ_FILE = 1 << 2
LANDLOCK_ACCESS_FS_READ_DIR = 1 << 3
LANDLOCK_ACCESS_FS_REMOVE_DIR = 1 << 4
LANDLOCK_ACCESS_FS_REMOVE_FILE = 1 << 5
LANDLOCK_ACCESS_FS_MAKE_CHAR = 1 << 6
LANDLOCK_ACCESS_FS_MAKE_DIR = 1 << 7
LANDLOCK_ACCESS_FS_MAKE_REG = 1 << 8
LANDLOCK_ACCESS_FS_MAKE_SOCK = 1 << 9
LANDLOCK_ACCESS_FS_MAKE_FIFO = 1 << 10
LANDLOCK_ACCESS_FS_MAKE_BLOCK = 1 << 11
LANDLOCK_ACCESS_FS_MAKE_SYM = 1 << 12
LANDLOCK_ACCESS_FS_REFER = 1 << 13
LANDLOCK_ACCESS_FS_TRUNCATE = 1 << 14

_LANDLOCK_READ_ONLY = (
    LANDLOCK_ACCESS_FS_EXECUTE | LANDLOCK_ACCESS_FS_READ_FILE | LANDLOCK_ACCESS_FS_READ_DIR
)
_LANDLOCK_WRITE = (
    LANDLOCK_ACCESS_FS_WRITE_FILE
    | LANDLOCK_ACCESS_FS_REMOVE_DIR
    | LANDLOCK_ACCESS_FS_REMOVE_FILE
    | LANDLOCK_ACCESS_FS_MAKE_CHAR
    | LANDLOCK_ACCESS_FS_MAKE_DIR
    | LANDLOCK_ACCESS_FS_MAKE_REG
    | LANDLOCK_ACCESS_FS_MAKE_SOCK
    | LANDLOCK_ACCESS_FS_MAKE_FIFO
    | LANDLOCK_ACCESS_FS_MAKE_BLOCK
    | LANDLOCK_ACCESS_FS_MAKE_SYM
    | LANDLOCK_ACCESS_FS_REFER
    | LANDLOCK_ACCESS_FS_TRUNCATE
)


class _RulesetAttr(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64)]


class _PathBeneathAttr(ctypes.Structure):
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


def _mount_records() -> dict[str, tuple[set[str], str, dict[str, str]]]:
    return _parse_mountinfo(Path("/proc/self/mountinfo").read_text(encoding="utf-8"))


def _parse_mountinfo(text: str) -> dict[str, tuple[set[str], str, dict[str, str]]]:
    mounts: dict[str, tuple[set[str], str, dict[str, str]]] = {}
    for line in text.splitlines():
        before, separator, after = line.partition(" - ")
        if not separator:
            continue
        fields = before.split()
        details = after.split()
        if len(fields) < 6 or len(details) < 3:
            continue
        mountpoint = fields[4].replace("\\040", " ").replace("\\011", "\t")
        options = set(fields[5].split(","))
        super_options = {}
        for option in details[2].split(","):
            key, equals, value = option.partition("=")
            if equals:
                super_options[key] = value
        mounts[mountpoint] = (options, details[0], super_options)
    return mounts


def _stage_manifest_digest(stage: Path) -> str:
    """Hash the bounded staged tree without following links or accepting extra files."""
    root_stat = os.lstat(stage)
    if not stat.S_ISDIR(root_stat.st_mode):
        raise ValueError("stage is not a directory")

    entries: list[list[str | int]] = []
    file_count = 0
    total_bytes = 0
    flags = os.O_RDONLY
    for flag_name in ("O_CLOEXEC", "O_NOFOLLOW"):
        flag = getattr(os, flag_name, None)
        if not isinstance(flag, int) or isinstance(flag, bool):
            raise ValueError("required stage file flags are unavailable")
        flags |= flag

    def visit(directory: Path, relative_parent: str, depth: int) -> None:
        nonlocal file_count, total_bytes
        if depth > MAX_STAGE_DEPTH:
            raise ValueError("stage exceeds its depth limit")
        before = os.lstat(directory)
        if not stat.S_ISDIR(before.st_mode):
            raise ValueError("stage contains a non-directory entry")
        with os.scandir(directory) as children:
            for child in children:
                relative = f"{relative_parent}/{child.name}" if relative_parent else child.name
                details = os.lstat(child.path)
                if stat.S_ISDIR(details.st_mode):
                    if len(entries) >= MAX_STAGE_ENTRIES:
                        raise ValueError("stage exceeds its entry limit")
                    entries.append([relative, "directory", stat.S_IMODE(details.st_mode)])
                    visit(Path(child.path), relative, depth + 1)
                    continue
                if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
                    raise ValueError("stage contains a linked or non-regular file")
                if details.st_size > MAX_STAGE_BYTES - total_bytes:
                    raise ValueError("stage exceeds its byte limit")
                if file_count >= MAX_STAGE_FILES or len(entries) >= MAX_STAGE_ENTRIES:
                    raise ValueError("stage exceeds its entry limit")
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
                        raise ValueError("stage changed while hashing")
                    file_hash = hashlib.sha256()
                    bytes_read = 0
                    while True:
                        chunk = os.read(descriptor, 64 * 1024)
                        if not chunk:
                            break
                        bytes_read += len(chunk)
                        if bytes_read > details.st_size:
                            raise ValueError("stage changed while hashing")
                        file_hash.update(chunk)
                    final_stat = os.fstat(descriptor)
                    if (
                        bytes_read != details.st_size
                        or (final_stat.st_dev, final_stat.st_ino, final_stat.st_size)
                        != (details.st_dev, details.st_ino, details.st_size)
                        or final_stat.st_mtime_ns != details.st_mtime_ns
                        or final_stat.st_ctime_ns != details.st_ctime_ns
                    ):
                        raise ValueError("stage changed while hashing")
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
                    raise ValueError("stage exceeds its entry limit")
        after = os.lstat(directory)
        if (before.st_dev, before.st_ino, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_dev,
            after.st_ino,
            after.st_mtime_ns,
            after.st_ctime_ns,
        ):
            raise ValueError("stage changed while hashing")

    visit(stage, "", 0)

    entries.sort(key=lambda entry: str(entry[0]))
    manifest = json.dumps(
        {"version": 1, "entries": entries}, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")
    if len(manifest) > MAX_STAGE_MANIFEST_BYTES:
        raise ValueError("stage manifest exceeds its size limit")
    return hashlib.sha256(manifest).hexdigest()


def _size_in_bytes(value: str) -> int | None:
    value = value.casefold()
    suffixes = {"k": 1024, "m": 1024**2, "g": 1024**3, "t": 1024**4}
    suffix = value[-1:]
    number = value[:-1] if suffix in suffixes else value
    try:
        return int(number) * suffixes.get(suffix, 1)
    except ValueError:
        return None


def _mountpoint_class(path: str) -> str:
    if path == "/sys/dev/block":
        return "sysfs_dev_block_root"
    if path.startswith("/sys/dev/block/"):
        child = path.removeprefix("/sys/dev/block/").split("/", 1)[0]
        major_minor = child.split(":")
        if len(major_minor) == 2 and all(part.isdecimal() for part in major_minor):
            return "sysfs_dev_block_nested"
        return "sysfs_dev_block"
    if path == "/dev":
        return "device_root"
    if path.startswith("/dev/"):
        parts = path.removeprefix("/dev/").split("/")
        child = parts[0]
        if len(parts) == 1 and child in _DEVICE_MOUNT_CLASSES:
            return _DEVICE_MOUNT_CLASSES[child]
        if len(parts) == 2 and child in _DEVICE_NESTED_MOUNT_CLASSES:
            return _DEVICE_NESTED_MOUNT_CLASSES[child]
        return "device_other_nested" if len(parts) > 1 else "device_other"
    for prefix, category in _MOUNTPOINT_CLASSES:
        if path == prefix or path.startswith(prefix + "/"):
            return category
    return "other"


def _first_mountpoint_class(paths: set[str]) -> str:
    classes = {_mountpoint_class(path) for path in paths}
    ordered = [
        category
        for category in _MOUNTPOINT_CLASS_ORDER
        if category not in {"device_other", "device_other_nested"}
    ]
    for category in ordered:
        if category in classes:
            return category
    device_classes = sorted(category for category in classes if category.startswith("device_"))
    if device_classes:
        return device_classes[0]
    return "other"


def _require_tmpfs(
    mounts: dict[str, tuple[set[str], str, dict[str, str]]],
    path: str,
    size: int,
) -> None:
    options, filesystem, super_options = mounts.get(path, (set(), "", {}))
    required_options = {"rw", "noexec", "nosuid", "nodev"}
    if filesystem != "tmpfs" or not required_options.issubset(options):
        raise RuntimeError("tmpfs mount flags are missing")
    if _size_in_bytes(super_options.get("size", "")) != size:
        raise RuntimeError("tmpfs size limit is missing")


def _is_empty_readonly_tmpfs(
    mount: tuple[set[str], str, dict[str, str]],
) -> bool:
    return _empty_readonly_tmpfs_error(mount) is None


def _empty_readonly_tmpfs_error(
    mount: tuple[set[str], str, dict[str, str]],
) -> str | None:
    options, filesystem, super_options = mount
    if filesystem != "tmpfs":
        return "filesystem"
    if "ro" not in options or "rw" in options:
        return "flags"
    if _size_in_bytes(super_options.get("size", "")) != 0:
        return "size"
    return None


def _is_readonly_empty_tmpfs(
    mount: tuple[set[str], str, dict[str, str]], *, directory_empty: bool
) -> bool:
    options, filesystem, _ = mount
    return filesystem == "tmpfs" and "ro" in options and "rw" not in options and directory_empty


def _hugepages_mask_error(
    mount: tuple[set[str], str, dict[str, str]] | None,
    *,
    path_exists: bool,
    directory_empty: bool = False,
) -> str | None:
    if mount is None:
        return None if not path_exists else "mount_missing"
    if not path_exists:
        return "target_missing"
    options, filesystem, _ = mount
    if filesystem != "tmpfs":
        return "filesystem_invalid"
    if "ro" not in options or "rw" in options:
        return "readonly_missing"
    if not directory_empty:
        return "not_empty"
    return None


def _hugepages_mask_is_verified(
    mount: tuple[set[str], str, dict[str, str]] | None,
    *,
    path_exists: bool,
    directory_empty: bool = False,
) -> bool:
    return (
        _hugepages_mask_error(
            mount,
            path_exists=path_exists,
            directory_empty=directory_empty,
        )
        is None
    )


def _is_expected_device_node(path: Path, major: int, minor: int) -> bool:
    try:
        device_stat = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISCHR(device_stat.st_mode) and (
        os.major(device_stat.st_rdev),
        os.minor(device_stat.st_rdev),
    ) == (major, minor)


def _verify_policy() -> None:
    if platform.machine().lower() not in {"x86_64", "amd64"}:
        raise RuntimeError("sandbox backend is only verified on x86_64")
    if os.geteuid() != 65534:
        raise RuntimeError("container user is not the configured unprivileged user")
    status_fields = {}
    for line in Path("/proc/self/status").read_text(encoding="ascii").splitlines():
        key, separator, value = line.partition(":")
        if separator:
            status_fields[key] = value.strip()
    if status_fields.get("NoNewPrivs") != "1":
        raise RuntimeError("no-new-privileges setting is missing")
    if status_fields.get("Seccomp") != "2":
        raise RuntimeError("seccomp syscall filter is missing")
    if int(status_fields.get("CapEff", "-1"), 16) != 0:
        raise RuntimeError("container still has effective capabilities")

    mounts = _mount_records()
    sysfs_dev_block_mask = mounts.get("/sys/dev/block")
    if sysfs_dev_block_mask is not None:
        mask_error = _empty_readonly_tmpfs_error(sysfs_dev_block_mask)
        if mask_error is not None:
            raise RuntimeError(f"unexpected sysfs_dev_block_root_{mask_error} mounts are present")
    full_device = Path("/dev/full")
    if not _is_expected_device_node(full_device, 1, 3):
        raise RuntimeError("unexpected device_full mount is present")
    null_device = Path("/dev/null")
    if not _is_expected_device_node(null_device, 1, 3):
        raise RuntimeError("unexpected device_null mount is present")
    random_device = Path("/dev/random")
    if not _is_expected_device_node(random_device, 1, 8):
        raise RuntimeError("unexpected device_random mount is present")
    tty_device = Path("/dev/tty")
    if not _is_expected_device_node(tty_device, 1, 3):
        raise RuntimeError("unexpected device_tty mount is present")
    urandom_device = Path("/dev/urandom")
    if not _is_expected_device_node(urandom_device, 1, 9):
        raise RuntimeError("unexpected device_urandom mount is present")
    zero_device = Path("/dev/zero")
    if not _is_expected_device_node(zero_device, 1, 5):
        raise RuntimeError("unexpected device_zero mount is present")
    hugepages_path = Path("/dev/hugepages")
    hugepages_mount = mounts.get("/dev/hugepages")
    hugepages_exists = os.path.lexists(hugepages_path)
    if hugepages_mount is not None and hugepages_exists:
        try:
            hugepages_stat = os.lstat(hugepages_path)
            hugepages_empty = stat.S_ISDIR(hugepages_stat.st_mode) and (
                next(hugepages_path.iterdir(), None) is None
            )
        except OSError:
            hugepages_empty = False
    else:
        hugepages_empty = False
    hugepages_error = _hugepages_mask_error(
        hugepages_mount,
        path_exists=hugepages_exists,
        directory_empty=hugepages_empty,
    )
    if hugepages_error is not None:
        hugepages_messages = {
            "mount_missing": "device_hugepages mask is not observable",
            "target_missing": "device_hugepages mount target is missing",
            "filesystem_invalid": "device_hugepages mount is not tmpfs",
            "readonly_missing": "device_hugepages mount is not read-only",
            "not_empty": "device_hugepages mount is not empty",
        }
        raise RuntimeError(hugepages_messages[hugepages_error])
    unexpected_mountpoints = set(mounts) - _ALLOWED_MOUNTPOINTS
    if unexpected_mountpoints:
        if "/etc/hosts" in unexpected_mountpoints:
            raise RuntimeError("host name data is mounted in the container")
        if "/opt/faultweft-image-volume" in unexpected_mountpoints:
            raise RuntimeError("image-declared volume is mounted in the container")
        category = _first_mountpoint_class(unexpected_mountpoints)
        raise RuntimeError(f"unexpected {category} mounts are present")
    root_mount = mounts.get("/")
    stage_mount = mounts.get("/work")
    if root_mount is None or "ro" not in root_mount[0]:
        raise RuntimeError("container root filesystem is writable")
    if stage_mount is None or "ro" not in stage_mount[0]:
        raise RuntimeError("staged test files are writable")
    try:
        expected_stage_device = int(os.environ["FAULTWEFT_STAGE_DEVICE"])
        expected_stage_manifest = os.environ["FAULTWEFT_STAGE_MANIFEST_SHA256"]
    except (KeyError, ValueError) as exc:
        raise RuntimeError("expected stage identity or manifest is missing") from exc
    if re.fullmatch(r"[0-9a-f]{64}", expected_stage_manifest) is None:
        raise RuntimeError("expected stage manifest digest is invalid")
    stage_stat = os.stat("/work", follow_symlinks=False)
    if not stat.S_ISDIR(stage_stat.st_mode):
        raise RuntimeError("staging mount is not a directory")
    if stage_stat.st_dev != expected_stage_device:
        raise RuntimeError("staging mount device does not match this run")
    try:
        observed_stage_manifest = _stage_manifest_digest(Path("/work"))
    except (OSError, ValueError):
        raise RuntimeError("staged content manifest could not be verified") from None
    if observed_stage_manifest != expected_stage_manifest:
        raise RuntimeError("staged content manifest does not match this run")
    if "/etc/hosts" in mounts:
        raise RuntimeError("host name data is mounted in the container")
    if "/opt/faultweft-image-volume" in mounts:
        raise RuntimeError("image-declared volume is mounted in the container")
    resolver_mount = mounts.get("/etc/resolv.conf")
    if (
        resolver_mount is None
        or "ro" not in resolver_mount[0]
        or Path("/etc/resolv.conf").read_bytes() != b""
    ):
        raise RuntimeError("resolver data is not the expected empty read-only file")
    _require_tmpfs(mounts, "/tmp", 16 * 1024 * 1024)
    _require_tmpfs(mounts, "/var/tmp", 8 * 1024 * 1024)
    _require_tmpfs(mounts, "/run", 8 * 1024 * 1024)
    _require_tmpfs(mounts, "/dev/shm", 8 * 1024 * 1024)

    cgroup = Path("/sys/fs/cgroup")
    if (cgroup / "memory.max").read_text().strip() != EXPECTED_MEMORY:
        raise RuntimeError("memory limit is not effective")
    if (cgroup / "memory.swap.max").read_text().strip() != "0":
        raise RuntimeError("swap is not disabled")
    if (cgroup / "pids.max").read_text().strip() != EXPECTED_PIDS:
        raise RuntimeError("process limit is not effective")
    if (cgroup / "cpu.max").read_text().strip() != EXPECTED_CPU:
        raise RuntimeError("CPU quota is not effective")
    nofile = resource.getrlimit(resource.RLIMIT_NOFILE)
    if nofile != (EXPECTED_NOFILE, EXPECTED_NOFILE):
        raise RuntimeError("file descriptor limit is not effective")
    interfaces = {name for _, name in socket.if_nameindex()}
    if not interfaces.issubset({"lo"}):
        raise RuntimeError("unexpected network interface is present")
    route_rows = Path("/proc/net/route").read_text().splitlines()[1:]
    if any(
        row.split()[0] != "lo" or row.split()[1] == "00000000" for row in route_rows if row.split()
    ):
        raise RuntimeError("non-loopback network route is present")
    if not (os.statvfs("/").f_flag & os.ST_RDONLY):
        raise RuntimeError("root filesystem is not read-only")


def _syscall(number: int, *arguments: object) -> int:
    syscall = ctypes.CDLL(None, use_errno=True).syscall
    syscall.restype = ctypes.c_long
    result = int(syscall(ctypes.c_long(number), *arguments))
    if result < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return result


def _landlock_path_rules() -> tuple[tuple[str, int, bool], ...]:
    """Return the bounded Landlock paths, access bits, and path kinds."""
    return (
        ("/", _LANDLOCK_READ_ONLY, True),
        ("/tmp", _LANDLOCK_READ_ONLY | _LANDLOCK_WRITE, True),
        ("/var/tmp", _LANDLOCK_READ_ONLY | _LANDLOCK_WRITE, True),
        ("/run", _LANDLOCK_READ_ONLY | _LANDLOCK_WRITE, True),
        ("/dev/shm", _LANDLOCK_READ_ONLY | _LANDLOCK_WRITE, True),
        # subprocess.DEVNULL must be writable; this grants no access to other devices.
        (
            "/dev/null",
            LANDLOCK_ACCESS_FS_WRITE_FILE,
            False,
        ),
    )


def _apply_landlock() -> None:
    """Restrict test file changes to the four bounded temporary mounts."""
    if len(tuple(Path("/proc/self/task").iterdir())) != 1:
        raise RuntimeError("Landlock must be applied before additional threads start")

    abi = _syscall(
        LANDLOCK_CREATE_RULESET_SYSCALL,
        ctypes.c_void_p(),
        ctypes.c_size_t(0),
        ctypes.c_uint(LANDLOCK_CREATE_RULESET_VERSION),
    )
    if abi < 3:
        raise RuntimeError("Landlock ABI 3 or newer is required")

    handled_access = (1 << 13) - 1
    if abi >= 2:
        handled_access |= LANDLOCK_ACCESS_FS_REFER
    if abi >= 3:
        handled_access |= LANDLOCK_ACCESS_FS_TRUNCATE
    if abi >= 5:
        handled_access |= 1 << 15  # LANDLOCK_ACCESS_FS_IOCTL_DEV

    ruleset_attr = _RulesetAttr(handled_access_fs=handled_access)
    ruleset_fd = _syscall(
        LANDLOCK_CREATE_RULESET_SYSCALL,
        ctypes.byref(ruleset_attr),
        ctypes.sizeof(ruleset_attr),
        ctypes.c_uint(0),
    )
    descriptors: list[int] = []
    try:
        for path, access, is_directory in _landlock_path_rules():
            flags = os.O_PATH | os.O_CLOEXEC | os.O_NOFOLLOW
            if is_directory:
                flags |= os.O_DIRECTORY
            descriptor = os.open(
                path,
                flags,
            )
            descriptors.append(descriptor)
            rule = _PathBeneathAttr(allowed_access=access, parent_fd=descriptor)
            _syscall(
                LANDLOCK_ADD_RULE_SYSCALL,
                ctypes.c_int(ruleset_fd),
                ctypes.c_int(LANDLOCK_RULE_PATH_BENEATH),
                ctypes.byref(rule),
                ctypes.c_uint(0),
            )

        _syscall(
            LANDLOCK_RESTRICT_SELF_SYSCALL,
            ctypes.c_int(ruleset_fd),
            ctypes.c_uint(0),
        )
    finally:
        os.close(ruleset_fd)
        for descriptor in descriptors:
            os.close(descriptor)


def _kill_children() -> None:
    try:
        os.kill(-1, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError as exc:
        raise RuntimeError("could not terminate test child processes") from exc
    while True:
        try:
            child_pid, _ = os.waitpid(-1, 0)
        except ChildProcessError:
            return
        if child_pid == 0:
            return


def main() -> int:
    try:
        _verify_policy()
        _apply_landlock()
    except (OSError, ValueError, RuntimeError, IndexError) as exc:
        print(f"FaultWeft sandbox policy check failed: {exc}", file=sys.stderr)
        return 125

    sys.path.insert(0, sysconfig.get_paths()["purelib"])
    sys.path.insert(0, "/work")
    try:
        import pytest

        status = int(
            pytest.main(
                [
                    "-q",
                    "-s",
                    "--noconftest",
                    "--tb=no",
                    "--show-capture=no",
                    "--no-header",
                    "--no-summary",
                    "-p",
                    "no:cacheprovider",
                    "--confcutdir=/work",
                    "--rootdir=/work",
                    "/work/test_faultweft_case.py",
                ]
            )
        )
    finally:
        _kill_children()
    return status


if __name__ == "__main__":
    raise SystemExit(main())
