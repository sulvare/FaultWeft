"""Container entry point. Verify runtime policy before importing staged tests."""

from __future__ import annotations

import ctypes
import os
from pathlib import Path
import platform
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
_SAFE_FAILURE_TYPES = frozenset(
    {
        "AssertionError",
        "FileNotFoundError",
        "ImportError",
        "ModuleNotFoundError",
        "NameError",
        "OSError",
        "PermissionError",
        "RuntimeError",
        "TimeoutError",
        "TypeError",
    }
)
_ALLOWED_MOUNTPOINTS = {
    "/",
    "/dev",
    "/dev/full",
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
    "/proc/kcore",
    "/proc/keys",
    "/proc/latency_stats",
    "/proc/bus",
    "/proc/fs",
    "/proc/irq",
    "/proc/scsi",
    "/proc/sys",
    "/proc/sysrq-trigger",
    "/proc/timer_list",
    "/run",
    "/run/.containerenv",
    "/sys",
    "/sys/dev/block",
    "/sys/firmware",
    "/sys/fs/cgroup",
    "/tmp",
    "/var/tmp",
    "/work",
}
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


class _SafeFailureSummary:
    """Report bounded test failure locations without test text or tracebacks."""

    def __init__(self) -> None:
        self.reported = 0
        self.test_failures = 0
        self.collection_failures = 0

    def _record_failure(self, report: object) -> None:
        if self.reported >= 8:
            return
        crash = getattr(getattr(report, "longrepr", None), "reprcrash", None)
        line = getattr(crash, "lineno", 0)
        message = str(getattr(crash, "message", ""))
        failure_type = message.partition(":")[0].strip()
        if failure_type not in _SAFE_FAILURE_TYPES:
            failure_type = "Other"
        if not isinstance(line, int) or line < 0:
            line = 0
        sys.stderr.write(f"FaultWeft sandbox test failure: line={line}, type={failure_type}\n")
        self.reported += 1

    def pytest_collectreport(self, report: object) -> None:
        if getattr(report, "failed", False):
            self.collection_failures += 1
            self._record_failure(report)

    def pytest_runtest_logreport(self, report: object) -> None:
        if getattr(report, "failed", False):
            self.test_failures += 1
            self._record_failure(report)

    def pytest_sessionfinish(self, session: object, exitstatus: int) -> None:
        if exitstatus != 0:
            sys.stderr.write(
                "FaultWeft sandbox pytest summary: "
                f"test_failures={self.test_failures}, "
                f"collection_failures={self.collection_failures}\n"
            )


def _mount_records() -> dict[str, tuple[set[str], str, dict[str, str]]]:
    mounts: dict[str, tuple[set[str], str, dict[str, str]]] = {}
    for line in Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines():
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
            else:
                options.add(key)
        mounts[mountpoint] = (options, details[0], super_options)
    return mounts


def _size_in_bytes(value: str) -> int | None:
    value = value.casefold()
    suffixes = {"k": 1024, "m": 1024**2, "g": 1024**3, "t": 1024**4}
    suffix = value[-1:]
    number = value[:-1] if suffix in suffixes else value
    try:
        return int(number) * suffixes.get(suffix, 1)
    except ValueError:
        return None


def _is_safely_masked(path: str, mount: tuple[set[str], str, dict[str, str]]) -> bool:
    _, filesystem, _ = mount
    try:
        path_stat = os.lstat(path)
        read_only = bool(os.statvfs(path).f_flag & os.ST_RDONLY)
    except OSError:
        return False
    if stat.S_ISCHR(path_stat.st_mode):
        return read_only and (os.major(path_stat.st_rdev), os.minor(path_stat.st_rdev)) == (1, 3)
    if filesystem not in {"tmpfs", "proc"} or not read_only:
        return False
    if stat.S_ISDIR(path_stat.st_mode):
        try:
            return next(Path(path).iterdir(), None) is None
        except OSError:
            return False
    return stat.S_ISREG(path_stat.st_mode) and path_stat.st_size == 0


def _is_expected_device_node(path: Path, expected: set[tuple[int, int]]) -> bool:
    try:
        device_stat = os.lstat(path)
    except OSError:
        return False
    return (
        stat.S_ISCHR(device_stat.st_mode)
        and (
            os.major(device_stat.st_rdev),
            os.minor(device_stat.st_rdev),
        )
        in expected
    )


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
    if status_fields.get("NoNewPrivs") != "1" or status_fields.get("Seccomp") != "2":
        raise RuntimeError("kernel privilege or syscall filter is missing")
    if int(status_fields.get("CapEff", "-1"), 16) != 0:
        raise RuntimeError("container still has effective capabilities")

    mounts = _mount_records()
    unexpected_mountpoints = set(mounts) - _ALLOWED_MOUNTPOINTS
    if unexpected_mountpoints:
        raise RuntimeError(f"unexpected container mounts: {sorted(unexpected_mountpoints)}")
    for path, expected_devices in (
        (Path("/dev/full"), {(1, 3), (1, 7)}),
        (Path("/dev/null"), {(1, 3)}),
        (Path("/dev/random"), {(1, 8)}),
        (Path("/dev/tty"), {(1, 3), (5, 0)}),
        (Path("/dev/urandom"), {(1, 9)}),
        (Path("/dev/zero"), {(1, 5)}),
    ):
        if not _is_expected_device_node(path, expected_devices):
            name = path.name
            raise RuntimeError(f"unexpected device_{name} mounts are present")
    masked_paths = (
        ("/proc/acpi", "procfs_acpi"),
        ("/proc/kcore", "procfs_kcore"),
        ("/proc/keys", "procfs_keys"),
        ("/proc/latency_stats", "procfs_latency_stats"),
        ("/proc/timer_list", "procfs_timer_list"),
        ("/sys/dev/block", "sysfs_dev_block"),
        ("/sys/firmware", "sysfs_firmware"),
    )
    invalid_masked_paths = []
    for path, path_class in masked_paths:
        mount = mounts.get(path)
        if mount is not None and not _is_safely_masked(path, mount):
            invalid_masked_paths.append(path_class)
    if invalid_masked_paths:
        raise RuntimeError(
            "masked kernel paths failed validation: " + ",".join(invalid_masked_paths)
        )
    root_mount = mounts.get("/")
    stage_mount = mounts.get("/work")
    if root_mount is None or "ro" not in root_mount[0]:
        raise RuntimeError("container root filesystem is writable")
    if stage_mount is None or "ro" not in stage_mount[0]:
        raise RuntimeError("staged test files are writable")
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
    allowed_paths = [
        ("/", _LANDLOCK_READ_ONLY),
        ("/tmp", _LANDLOCK_READ_ONLY | _LANDLOCK_WRITE),
        ("/var/tmp", _LANDLOCK_READ_ONLY | _LANDLOCK_WRITE),
        ("/run", _LANDLOCK_READ_ONLY | _LANDLOCK_WRITE),
        ("/dev/shm", _LANDLOCK_READ_ONLY | _LANDLOCK_WRITE),
    ]
    descriptors: list[int] = []
    try:
        for path, access in allowed_paths:
            descriptor = os.open(
                path,
                os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW,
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

        pytest_args = [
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
        if os.environ.get("FAULTWEFT_CI_SANDBOX_DEBUG") == "1":
            pytest_args.remove("--tb=no")
            pytest_args.remove("--no-summary")
            pytest_args.extend(("--tb=short", "-r", "f"))
        status = int(
            pytest.main(
                pytest_args,
                plugins=[_SafeFailureSummary()],
            )
        )
    finally:
        _kill_children()
    return status


if __name__ == "__main__":
    raise SystemExit(main())
