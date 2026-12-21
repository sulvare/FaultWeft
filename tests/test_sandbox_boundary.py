from __future__ import annotations

import hashlib
from contextlib import redirect_stdout
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from faultweft import run_untrusted_test
from faultweft.sandbox import (
    _execute_container,
    _classify_runtime_error,
    _create_private_stage,
    _prepare_runtime_config,
    _prepare_stage,
    _read_selected_test,
    _runtime_environment,
    _stage_manifest_digest,
    _verify_runtime,
    _make_stage_read_only,
    _make_stage_writable,
    SANDBOX_PROFILE_VALUE,
)

if sys.platform == "linux":
    from sandbox.runner import (
        _ALLOWED_MOUNTPOINTS,
        _first_mountpoint_class,
        _is_empty_readonly_tmpfs,
        _empty_readonly_tmpfs_error,
        _hugepages_mask_error,
        _hugepages_mask_is_verified,
        _is_expected_device_node,
        _landlock_path_rules,
        _is_readonly_empty_tmpfs,
        _parse_mountinfo,
        _mountpoint_class,
        _stage_manifest_digest as _runner_stage_manifest_digest,
    )


IMAGE_ID = "sha256:" + "a" * 64
EMPTY_TEST_SHA256 = hashlib.sha256(b"").hexdigest()
_PREFLIGHT_SPEC = importlib.util.spec_from_file_location(
    "faultweft_sandbox_preflight",
    Path(__file__).resolve().parents[1] / "sandbox" / "preflight.py",
)
assert _PREFLIGHT_SPEC is not None and _PREFLIGHT_SPEC.loader is not None
_PREFLIGHT = importlib.util.module_from_spec(_PREFLIGHT_SPEC)
_PREFLIGHT_SPEC.loader.exec_module(_PREFLIGHT)


@unittest.skipUnless(sys.platform == "linux", "mountpoint checks require Linux")
class MountpointClassificationTests(unittest.TestCase):
    def test_host_and_embedded_runner_stage_manifests_match(self) -> None:
        with tempfile.TemporaryDirectory() as stage_name:
            stage = Path(stage_name)
            (stage / "faultweft").mkdir()
            (stage / "test_faultweft_case.py").write_text("assert True\n", encoding="ascii")
            (stage / "faultweft" / "__init__.py").write_text("VALUE = 1\n", encoding="ascii")

            self.assertEqual(_stage_manifest_digest(stage), _runner_stage_manifest_digest(stage))

    def test_landlock_writes_are_limited_to_temporary_paths_and_null_sink(self) -> None:
        from sandbox.runner import LANDLOCK_ACCESS_FS_WRITE_FILE

        rules = {
            path: (access, is_directory) for path, access, is_directory in _landlock_path_rules()
        }
        writable_device_paths = {
            path
            for path, (access, _) in rules.items()
            if path.startswith("/dev/") and access & LANDLOCK_ACCESS_FS_WRITE_FILE
        }

        self.assertEqual(writable_device_paths, {"/dev/null", "/dev/shm"})
        self.assertFalse(rules["/dev/null"][1])

    def test_mountpoint_classes_are_fixed(self) -> None:
        cases = {
            "/proc/custom": "procfs",
            "/sys/devices/custom": "sysfs_devices",
            "/sys/block/custom": "sysfs_block",
            "/sys/bus/custom": "sysfs_bus",
            "/sys/class/custom": "sysfs_class",
            "/sys/dev/block/custom": "sysfs_dev_block",
            "/sys/dev/block/custom/holders": "sysfs_dev_block",
            "/sys/dev/block": "sysfs_dev_block_root",
            "/sys/dev/block/8:0": "sysfs_dev_block_nested",
            "/sys/dev/block/8:0/holders": "sysfs_dev_block_nested",
            "/sys/dev/char/custom": "sysfs_dev_char",
            "/sys/dev/custom": "sysfs_dev_other",
            "/sys/fs/custom": "sysfs_fs",
            "/sys/hypervisor/custom": "sysfs_hypervisor",
            "/sys/kernel/custom": "sysfs_kernel",
            "/sys/module/custom": "sysfs_module",
            "/sys/power/custom": "sysfs_power",
            "/sys/subsystem/custom": "sysfs_subsystem",
            "/sys/firmware/custom": "sysfs_firmware",
            "/sys/custom": "sysfs_other",
            "/dev": "device_root",
            "/dev/pts": "device_pts",
            "/dev/pts/ptmx": "device_pts_nested",
            "/dev/ptmx": "device_ptmx",
            "/dev/mqueue": "device_mqueue",
            "/dev/shm": "device_shm",
            "/dev/hugepages": "device_hugepages",
            "/dev/console": "device_console",
            "/dev/kmsg": "device_kmsg",
            "/dev/null": "device_null",
            "/dev/random": "device_random",
            "/dev/custom": "device_other",
            "/dev/customer-token": "device_other",
            "/dev/pts/ptmx/extra": "device_other_nested",
            "/dev/tty": "device_tty",
            "/dev/urandom": "device_urandom",
            "/dev/zero": "device_zero",
            "/etc/custom": "config",
            "/run/custom": "runtime",
            "/opt/custom": "image",
            "/unknown/custom": "other",
        }
        for path, expected in cases.items():
            with self.subTest(path=path):
                self.assertEqual(_mountpoint_class(path), expected)

    def test_multiple_classes_use_fixed_priority(self) -> None:
        self.assertEqual(_first_mountpoint_class({"/sys/custom", "/proc/custom"}), "procfs")

    def test_only_the_expected_null_character_device_is_accepted(self) -> None:
        expected = SimpleNamespace(st_mode=stat.S_IFCHR | 0o666, st_rdev=os.makedev(1, 3))
        wrong_device = SimpleNamespace(st_mode=stat.S_IFCHR | 0o666, st_rdev=os.makedev(1, 7))
        regular_file = SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_rdev=os.makedev(1, 3))
        symlink = SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_rdev=os.makedev(1, 3))

        for node, accepted in (
            (expected, True),
            (wrong_device, False),
            (regular_file, False),
            (symlink, False),
        ):
            with self.subTest(accepted=accepted, mode=node.st_mode):
                with patch("sandbox.runner.os.lstat", return_value=node):
                    self.assertEqual(_is_expected_device_node(Path("/dev/null"), 1, 3), accepted)

        with patch("sandbox.runner.os.lstat", side_effect=FileNotFoundError):
            self.assertFalse(_is_expected_device_node(Path("/dev/null"), 1, 3))

        masked_full = SimpleNamespace(st_mode=stat.S_IFCHR | 0o666, st_rdev=os.makedev(1, 3))
        unmasked_full = SimpleNamespace(st_mode=stat.S_IFCHR | 0o666, st_rdev=os.makedev(1, 7))
        with patch("sandbox.runner.os.lstat", return_value=masked_full):
            self.assertTrue(_is_expected_device_node(Path("/dev/full"), 1, 3))
        with patch("sandbox.runner.os.lstat", return_value=unmasked_full):
            self.assertFalse(_is_expected_device_node(Path("/dev/full"), 1, 3))

        random_device = SimpleNamespace(st_mode=stat.S_IFCHR | 0o666, st_rdev=os.makedev(1, 8))
        null_device = SimpleNamespace(st_mode=stat.S_IFCHR | 0o666, st_rdev=os.makedev(1, 3))
        with patch("sandbox.runner.os.lstat", return_value=random_device):
            self.assertTrue(_is_expected_device_node(Path("/dev/random"), 1, 8))
        with patch("sandbox.runner.os.lstat", return_value=null_device):
            self.assertFalse(_is_expected_device_node(Path("/dev/random"), 1, 8))
        with patch("sandbox.runner.os.lstat", return_value=null_device):
            self.assertTrue(_is_expected_device_node(Path("/dev/tty"), 1, 3))
        tty_device = SimpleNamespace(st_mode=stat.S_IFCHR | 0o666, st_rdev=os.makedev(5, 0))
        with patch("sandbox.runner.os.lstat", return_value=tty_device):
            self.assertFalse(_is_expected_device_node(Path("/dev/tty"), 1, 3))
        urandom_device = SimpleNamespace(
            st_mode=stat.S_IFCHR | 0o666,
            st_rdev=os.makedev(1, 9),
        )
        with patch("sandbox.runner.os.lstat", return_value=urandom_device):
            self.assertTrue(_is_expected_device_node(Path("/dev/urandom"), 1, 9))
        with patch("sandbox.runner.os.lstat", return_value=null_device):
            self.assertFalse(_is_expected_device_node(Path("/dev/urandom"), 1, 9))
        zero_device = SimpleNamespace(st_mode=stat.S_IFCHR | 0o666, st_rdev=os.makedev(1, 5))
        with patch("sandbox.runner.os.lstat", return_value=zero_device):
            self.assertTrue(_is_expected_device_node(Path("/dev/zero"), 1, 5))
        with patch("sandbox.runner.os.lstat", return_value=null_device):
            self.assertFalse(_is_expected_device_node(Path("/dev/zero"), 1, 5))

    def test_only_known_devices_are_in_the_mount_allowlist(self) -> None:
        self.assertIn("/dev/null", _ALLOWED_MOUNTPOINTS)
        self.assertIn("/dev/random", _ALLOWED_MOUNTPOINTS)
        self.assertIn("/dev/tty", _ALLOWED_MOUNTPOINTS)
        self.assertIn("/dev/urandom", _ALLOWED_MOUNTPOINTS)
        self.assertIn("/dev/zero", _ALLOWED_MOUNTPOINTS)

    def test_only_empty_readonly_tmpfs_is_accepted_for_podman_block_mask(self) -> None:
        self.assertTrue(_is_empty_readonly_tmpfs(({"ro"}, "tmpfs", {"size": "0k"})))
        self.assertFalse(_is_empty_readonly_tmpfs(({"rw"}, "tmpfs", {"size": "0k"})))
        self.assertFalse(_is_empty_readonly_tmpfs(({"ro"}, "tmpfs", {"size": "1k"})))
        self.assertFalse(_is_empty_readonly_tmpfs(({"ro"}, "sysfs", {"size": "0k"})))
        self.assertEqual(
            _empty_readonly_tmpfs_error(({"ro"}, "sysfs", {"size": "0k"})),
            "filesystem",
        )
        self.assertEqual(_empty_readonly_tmpfs_error(({"rw"}, "tmpfs", {"size": "0k"})), "flags")
        self.assertEqual(_empty_readonly_tmpfs_error(({"ro"}, "tmpfs", {"size": "1k"})), "size")

    def test_only_readonly_empty_tmpfs_is_accepted_for_masked_hugepages(self) -> None:
        mount = ({"ro"}, "tmpfs", {"size": "1m"})
        self.assertTrue(_is_readonly_empty_tmpfs(mount, directory_empty=True))
        self.assertFalse(_is_readonly_empty_tmpfs(mount, directory_empty=False))
        self.assertFalse(_is_readonly_empty_tmpfs(({"rw"}, "tmpfs", {}), directory_empty=True))
        self.assertFalse(_is_readonly_empty_tmpfs(({"ro"}, "hugetlbfs", {}), directory_empty=True))

    def test_hugepages_mask_must_be_observable(self) -> None:
        mount = ({"ro"}, "tmpfs", {"size": "1m"})
        self.assertTrue(_hugepages_mask_is_verified(None, path_exists=False))
        self.assertFalse(_hugepages_mask_is_verified(None, path_exists=True))
        self.assertTrue(_hugepages_mask_is_verified(mount, path_exists=True, directory_empty=True))
        self.assertFalse(
            _hugepages_mask_is_verified(mount, path_exists=False, directory_empty=True)
        )
        self.assertFalse(_hugepages_mask_is_verified(mount, path_exists=True))

    def test_hugepages_mask_errors_are_specific_and_safe(self) -> None:
        readonly_tmpfs = ({"ro"}, "tmpfs", {"size": "64k"})
        self.assertEqual(
            _hugepages_mask_error(None, path_exists=True),
            "mount_missing",
        )
        self.assertEqual(
            _hugepages_mask_error(readonly_tmpfs, path_exists=False),
            "target_missing",
        )
        self.assertEqual(
            _hugepages_mask_error(({"ro"}, "hugetlbfs", {}), path_exists=True),
            "filesystem_invalid",
        )
        self.assertEqual(
            _hugepages_mask_error(({"rw"}, "tmpfs", {}), path_exists=True),
            "readonly_missing",
        )
        self.assertEqual(
            _hugepages_mask_error(readonly_tmpfs, path_exists=True, directory_empty=False),
            "not_empty",
        )

    def test_mountinfo_keeps_mount_flags_separate_from_superblock_flags(self) -> None:
        mountinfo = (
            "36 25 0:32 / /sys/dev/block ro,nosuid,nodev,noexec,relatime "
            "- tmpfs tmpfs rw,size=0k,mode=755\n"
        )
        record = _parse_mountinfo(mountinfo)["/sys/dev/block"]
        options, filesystem, super_options = record

        self.assertEqual(options, {"ro", "nosuid", "nodev", "noexec", "relatime"})
        self.assertEqual(filesystem, "tmpfs")
        self.assertEqual(super_options["size"], "0k")
        self.assertTrue(_is_empty_readonly_tmpfs(record))


class UntrustedSandboxBoundaryTests(unittest.TestCase):
    def test_stage_manifest_binds_paths_and_contents(self) -> None:
        with tempfile.TemporaryDirectory() as stage_name:
            stage = Path(stage_name)
            selected = stage / "test_faultweft_case.py"
            selected.write_bytes(b"def test_approved(): pass\n")
            original = _stage_manifest_digest(stage)

            self.assertEqual(_stage_manifest_digest(stage), original)
            selected.write_bytes(b"def test_changed(): pass\n")
            self.assertNotEqual(_stage_manifest_digest(stage), original)
            selected.write_bytes(b"def test_approved(): pass\n")
            (stage / "neighbor-secret.txt").write_bytes(b"synthetic")
            self.assertNotEqual(_stage_manifest_digest(stage), original)

    def test_stage_manifest_rejects_hardlinks(self) -> None:
        with tempfile.TemporaryDirectory() as stage_name:
            stage = Path(stage_name)
            original = stage / "test_faultweft_case.py"
            original.write_bytes(b"def test_approved(): pass\n")
            try:
                os.link(original, stage / "linked.py")
            except OSError:
                self.skipTest("hard-link creation is unavailable")

            with self.assertRaises(ValueError):
                _stage_manifest_digest(stage)

    def test_stage_manifest_rejects_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as stage_name:
            stage = Path(stage_name)
            original = stage / "test_faultweft_case.py"
            original.write_bytes(b"def test_approved(): pass\n")
            try:
                (stage / "linked.py").symlink_to(original)
            except OSError:
                self.skipTest("symlink creation is unavailable")

            with self.assertRaises(ValueError):
                _stage_manifest_digest(stage)

    @unittest.skipUnless(os.name == "posix", "FIFO creation requires POSIX")
    def test_stage_manifest_rejects_special_files(self) -> None:
        with tempfile.TemporaryDirectory() as stage_name:
            stage = Path(stage_name)
            os.mkfifo(stage / "test_faultweft_case.py")

            with self.assertRaises(ValueError):
                _stage_manifest_digest(stage)

    @unittest.skipUnless(os.name == "posix", "directory mode checks require POSIX")
    def test_readonly_stage_keeps_private_parent_unreadable(self) -> None:
        with tempfile.TemporaryDirectory(prefix="faultweft-private-stage-") as temp_name:
            private_root = Path(temp_name)
            stage = _create_private_stage(private_root)
            _prepare_stage(stage, b"def test_synthetic():\n    assert True\n")
            _make_stage_read_only(stage)
            try:
                self.assertEqual(stat.S_IMODE(private_root.stat().st_mode) & 0o077, 0)
                self.assertEqual(stat.S_IMODE(stage.stat().st_mode), 0o555)
                test_file = stage / "test_faultweft_case.py"
                self.assertEqual(stat.S_IMODE(test_file.stat().st_mode), 0o444)
            finally:
                _make_stage_writable(stage)

    def test_runtime_failure_output_maps_to_safe_categories(self) -> None:
        cases = {
            "Error: invalid configuration for cgroup: memory.swap.max": "runtime_cgroup_setup_failed",
            "Error: mounting /tmp failed: operation not permitted": "runtime_mount_permission_denied",
            "Error: unknown flag: --test-option": "runtime_option_rejected",
            "Error: could not find image": "runtime_image_setup_failed",
            "Error: relabeling volume failed": "runtime_mount_relabel_failed",
            "Error: mounting /work: operation not permitted": "runtime_mount_permission_denied",
            "Error: mounting source: no such file or directory": "runtime_mount_source_missing",
            "Error: invalid mount argument": "runtime_mount_option_rejected",
            "Error: mounting tmpfs at /dev/shm: failed": "runtime_mount_tmpfs_dev_shm_failed",
            "Error: mounting tmpfs at /var/tmp: failed": "runtime_mount_tmpfs_var_tmp_failed",
            "Error: mounting tmpfs at /tmp: failed": "runtime_mount_tmpfs_tmp_failed",
            "Error: mounting tmpfs at /run: failed": "runtime_mount_tmpfs_run_failed",
            "Error: mounting /dev/mqueue: failed": "runtime_mount_dev_mqueue_failed",
            "Error: mounting /dev/pts: failed": "runtime_mount_dev_pts_failed",
            "Error: mounting /work: failed": "runtime_mount_stage_failed",
            "Error: mounting /etc/resolv.conf: failed": "runtime_mount_resolver_failed",
            "Error: mounting /etc/hostname: failed": "runtime_mount_hostname_failed",
            "Error: mounting /etc/hosts: failed": "runtime_mount_hosts_failed",
            "Error: mounting /proc: failed": "runtime_mount_proc_failed",
            "Error: mounting /sys: failed": "runtime_mount_sys_failed",
            "Error: mounting /dev: failed": "runtime_mount_dev_failed",
            "Error: mounting tmpfs to /root/overlay/merged/run: failed": "runtime_mount_tmpfs_run_failed",
            "Error: mounting tmpfs: failed": "runtime_mount_tmpfs_setup_failed",
            "Error: bind mount setup failed": "runtime_mount_bind_setup_failed",
            "FaultWeft sandbox policy check failed: tmpfs mount flags are missing": (
                "runtime_policy_tmpfs_flags_missing"
            ),
            "FaultWeft sandbox policy check failed: tmpfs size limit is missing; synthetic-secret": (
                "runtime_policy_tmpfs_size_missing"
            ),
            "FaultWeft sandbox policy check failed: Landlock ABI 3 or newer is required": (
                "runtime_policy_landlock_unsupported"
            ),
            "FaultWeft sandbox policy check failed: unexpected procfs mounts are present": (
                "runtime_policy_unexpected_procfs_mounts"
            ),
            "FaultWeft sandbox policy check failed: unexpected sysfs_fs mounts are present": (
                "runtime_policy_unexpected_sysfs_fs_mounts"
            ),
            "FaultWeft sandbox policy check failed: unexpected sysfs_power mounts are present": (
                "runtime_policy_unexpected_sysfs_power_mounts"
            ),
            "FaultWeft sandbox policy check failed: unexpected sysfs_dev_block mounts are present": (
                "runtime_policy_unexpected_sysfs_dev_block_mounts"
            ),
            "FaultWeft sandbox policy check failed: unexpected sysfs_dev_block_root mounts are present": (
                "runtime_policy_unexpected_sysfs_dev_block_root_mounts"
            ),
            "FaultWeft sandbox policy check failed: unexpected sysfs_dev_block_root_filesystem mounts are present": (
                "runtime_policy_unexpected_sysfs_dev_block_root_filesystem_mounts"
            ),
            "FaultWeft sandbox policy check failed: unexpected sysfs_dev_block_root_flags mounts are present": (
                "runtime_policy_unexpected_sysfs_dev_block_root_flags_mounts"
            ),
            "FaultWeft sandbox policy check failed: unexpected sysfs_dev_block_root_size mounts are present": (
                "runtime_policy_unexpected_sysfs_dev_block_root_size_mounts"
            ),
            "FaultWeft sandbox policy check failed: unexpected device_hugepages mounts are present": (
                "runtime_policy_unexpected_device_hugepages_mounts"
            ),
            "FaultWeft sandbox policy check failed: device_hugepages mask is not observable": (
                "runtime_policy_hugepages_mount_missing"
            ),
            "FaultWeft sandbox policy check failed: device_hugepages mount target is missing": (
                "runtime_policy_hugepages_target_missing"
            ),
            "FaultWeft sandbox policy check failed: device_hugepages mount is not tmpfs": (
                "runtime_policy_hugepages_filesystem_invalid"
            ),
            "FaultWeft sandbox policy check failed: device_hugepages mount is not read-only": (
                "runtime_policy_hugepages_readonly_missing"
            ),
            "FaultWeft sandbox policy check failed: device_hugepages mount is not empty": (
                "runtime_policy_hugepages_not_empty"
            ),
            "FaultWeft sandbox policy check failed: unexpected device_customer-token mounts are present": (
                "runtime_policy_unexpected_device_other_mounts"
            ),
            "FaultWeft sandbox policy check failed: no-new-privileges setting is missing": (
                "runtime_policy_no_new_privileges_missing"
            ),
            "FaultWeft sandbox policy check failed: staging mount is not a directory": (
                "runtime_policy_stage_type_invalid"
            ),
            "FaultWeft sandbox policy check failed: staging mount device does not match this run": (
                "runtime_policy_stage_device_mismatch"
            ),
            "FaultWeft sandbox policy check failed: staging mount inode does not match this run": (
                "runtime_policy_stage_inode_mismatch"
            ),
            "FaultWeft sandbox policy check failed: expected stage manifest digest is invalid": (
                "runtime_policy_stage_manifest_invalid"
            ),
            "FaultWeft sandbox policy check failed: staged content manifest does not match this run": (
                "runtime_policy_stage_manifest_mismatch"
            ),
            "FaultWeft sandbox policy check failed: staged content manifest could not be verified": (
                "runtime_policy_stage_manifest_mismatch"
            ),
            "FaultWeft sandbox policy check failed: seccomp syscall filter is missing": (
                "runtime_policy_seccomp_missing"
            ),
            "FaultWeft sandbox policy check failed: unknown private detail; synthetic-secret": (
                "runtime_policy_error_unclassified"
            ),
            "child output: FaultWeft sandbox policy check failed: tmpfs size limit is missing": (
                "runtime_error_unclassified"
            ),
            "Error: opaque private detail": "runtime_error_unclassified",
        }
        for runtime_output, expected in cases.items():
            with self.subTest(expected=expected):
                self.assertEqual(_classify_runtime_error(runtime_output), expected)

    def test_preflight_reports_first_failed_phase_without_runtime_output(self) -> None:
        results = [
            SimpleNamespace(returncode=0, stderr=""),
            SimpleNamespace(
                returncode=125,
                stderr="user namespace setup failed: synthetic-private-output",
            ),
        ]
        with (
            patch.object(_PREFLIGHT.shutil, "which", return_value="/usr/bin/podman"),
            patch.object(_PREFLIGHT.subprocess, "run", side_effect=results) as run,
            patch.object(_PREFLIGHT, "_remove_container", return_value=True),
        ):
            summary = _PREFLIGHT.run_preflight(IMAGE_ID)

        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(
            summary,
            "phase=identity;category=runtime_userns_setup_failed",
        )
        self.assertNotIn("synthetic-private-output", summary)
        self.assertNotIn("--userns=keep-id:uid=65534,gid=65534", commands[0])
        self.assertIn("--userns=keep-id:uid=65534,gid=65534", commands[1])
        self.assertEqual(commands[1][-4:], ["-I", "-S", "-c", "pass"])

    def test_preflight_cli_prints_only_the_safe_summary(self) -> None:
        summary = "phase=identity;category=runtime_userns_setup_failed"
        output = io.StringIO()
        with (
            patch.dict(os.environ, {"FAULTWEFT_SANDBOX_IMAGE_ID": IMAGE_ID}),
            patch.object(_PREFLIGHT, "run_preflight", return_value=summary),
            redirect_stdout(output),
        ):
            self.assertEqual(_PREFLIGHT.main(), 0)

        self.assertEqual(output.getvalue(), summary + "\n")

    def test_parent_directory_traversal_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as parent_name:
            parent = Path(parent_name)
            root = parent / "untrusted"
            root.mkdir()
            outside = parent / "outside.py"
            outside.write_text("def test_noop(): pass\n", encoding="utf-8")

            with self.assertRaises(ValueError):
                _read_selected_test(root / ".." / "outside.py", root)

    @unittest.skipUnless(
        sys.platform == "linux" and hasattr(os, "getuid") and os.getuid() != 0,
        "API path checks require an unprivileged Linux process",
    )
    def test_api_rejects_symlink_and_parent_escape_before_process_start(self) -> None:
        with tempfile.TemporaryDirectory() as parent_name:
            parent = Path(parent_name)
            root = parent / "untrusted"
            root.mkdir()
            outside = parent / "outside.py"
            source = b"def test_noop(): pass\n"
            outside.write_bytes(source)
            linked = root / "test_link.py"
            linked.symlink_to(outside)

            for candidate in (linked, root / ".." / "outside.py"):
                with self.subTest(candidate=candidate.name):
                    with (
                        patch("faultweft.sandbox.SANDBOX_BACKEND_VERIFIED", True),
                        patch("faultweft.sandbox.verify_image_provenance", return_value=True),
                        patch("faultweft.sandbox.shutil.which", return_value="podman"),
                        patch("faultweft.sandbox._verify_runtime", return_value=True),
                        patch("faultweft.sandbox.subprocess.Popen") as process_start,
                    ):
                        result = run_untrusted_test(
                            candidate,
                            untrusted_root=root,
                            image_id=IMAGE_ID,
                            approved_image_id=IMAGE_ID,
                            expected_sha256=hashlib.sha256(source).hexdigest(),
                            approved=True,
                        )

                    self.assertEqual(result.status, "invalid_path")
                    self.assertFalse(result.started)
                    process_start.assert_not_called()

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
            hooks_dir = Path(environment["FAULTWEFT_PODMAN_HOOKS_DIR"])
            self.assertTrue(hooks_dir.is_dir())
            self.assertEqual(list(hooks_dir.iterdir()), [])

        self.assertEqual(environment["XDG_CONFIG_HOME"], str(config_home))
        self.assertEqual(environment["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/run/user/1000/bus")
        self.assertNotIn("FAULTWEFT_TEST_SECRET", environment)
        self.assertEqual(mounts_config, "")
        self.assertNotIn("CONTAINERS_CONF_OVERRIDE", environment)
        self.assertNotIn("dns_servers", locked_defaults)
        self.assertIn('host_containers_internal_ip = "none"', locked_defaults)
        self.assertIn("no_hosts = true", locked_defaults)
        self.assertIn("[engine]", locked_defaults)
        self.assertIn('image_volume_mode = "ignore"', locked_defaults)
        self.assertEqual(parsed_config["engine"]["hooks_dir"], [str(hooks_dir)])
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
                approved_image_id="python:latest",
                expected_sha256=EMPTY_TEST_SHA256,
                approved=True,
            )

        self.assertEqual(result.status, "invalid_image")
        self.assertFalse(result.started)
        run_command.assert_not_called()
        read_test.assert_not_called()

    def test_requires_explicit_approval_of_exact_image_digest(self) -> None:
        for approved_image_id in (None, "sha256:" + "b" * 64):
            with self.subTest(approved_image_id=approved_image_id):
                with (
                    patch("faultweft.sandbox.shutil.which") as find_runtime,
                    patch("faultweft.sandbox._read_selected_test") as read_test,
                ):
                    result = run_untrusted_test(
                        "missing-test.py",
                        untrusted_root="missing-root",
                        image_id=IMAGE_ID,
                        approved_image_id=approved_image_id,
                        expected_sha256=EMPTY_TEST_SHA256,
                        approved=True,
                    )

                self.assertEqual(result.status, "approval_required")
                find_runtime.assert_not_called()
                read_test.assert_not_called()

    def test_requires_a_valid_test_hash_before_runtime_or_file_access(self) -> None:
        with (
            patch("faultweft.sandbox.shutil.which") as find_runtime,
            patch("faultweft.sandbox._read_selected_test") as read_test,
        ):
            result = run_untrusted_test(
                "missing-test.py",
                untrusted_root="missing-root",
                image_id=IMAGE_ID,
                approved_image_id=IMAGE_ID,
                expected_sha256="not-a-sha256",
                approved=True,
            )

        self.assertEqual(result.status, "approval_required")
        find_runtime.assert_not_called()
        read_test.assert_not_called()

    def test_changed_test_bytes_require_new_approval_before_start(self) -> None:
        with tempfile.TemporaryDirectory() as temp_name:
            root = Path(temp_name)
            test_file = root / "test_example.py"
            test_file.write_text("def test_ok(): pass\n", encoding="utf-8")
            original_temporary_directory = tempfile.TemporaryDirectory
            with (
                patch("faultweft.sandbox.SANDBOX_BACKEND_VERIFIED", True),
                patch("faultweft.sandbox.verify_image_provenance", return_value=True),
                patch("faultweft.sandbox.sys.platform", "linux"),
                patch("faultweft.sandbox.os.getuid", return_value=1000, create=True),
                patch("faultweft.sandbox.platform.machine", return_value="x86_64"),
                patch("faultweft.sandbox.shutil.which", return_value="podman"),
                patch("faultweft.sandbox._verify_runtime", return_value=True),
                patch(
                    "faultweft.sandbox._read_selected_test",
                    return_value=b"def test_ok(): pass\n",
                ),
                patch(
                    "faultweft.sandbox.tempfile.TemporaryDirectory",
                    side_effect=lambda *args, **kwargs: original_temporary_directory(),
                ),
                patch("faultweft.sandbox._execute_container") as execute,
            ):
                result = run_untrusted_test(
                    test_file,
                    untrusted_root=root,
                    image_id=IMAGE_ID,
                    approved_image_id=IMAGE_ID,
                    expected_sha256="0" * 64,
                    approved=True,
                )

        self.assertEqual(result.status, "approval_required")
        self.assertFalse(result.started)
        execute.assert_not_called()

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
                        approved_image_id=IMAGE_ID,
                        expected_sha256=EMPTY_TEST_SHA256,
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
                approved_image_id=IMAGE_ID,
                expected_sha256=EMPTY_TEST_SHA256,
                approved=True,
            )

        self.assertEqual(result.status, "sandbox_unavailable")
        self.assertFalse(result.started)
        find_runtime.assert_not_called()
        run_command.assert_not_called()
        read_test.assert_not_called()

    def test_missing_trusted_provenance_key_fails_before_podman_or_file_access(self) -> None:
        with (
            patch("faultweft.sandbox.SANDBOX_BACKEND_VERIFIED", True),
            patch("faultweft.sandbox.sys.platform", "linux"),
            patch("faultweft.sandbox.os.getuid", return_value=1000, create=True),
            patch("faultweft.sandbox.platform.machine", return_value="x86_64"),
            patch("faultweft.sandbox.shutil.which") as find_runtime,
            patch("faultweft.sandbox._read_selected_test") as read_test,
        ):
            result = run_untrusted_test(
                "missing-test.py",
                untrusted_root="missing-root",
                image_id=IMAGE_ID,
                approved_image_id=IMAGE_ID,
                expected_sha256=EMPTY_TEST_SHA256,
                approved=True,
            )

        self.assertEqual(result.status, "provenance_invalid")
        self.assertFalse(result.started)
        find_runtime.assert_not_called()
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

    def test_cgroup_v2_identifiers_are_accepted_and_v1_is_rejected(self) -> None:
        podman_image_ids = (IMAGE_ID, IMAGE_ID.removeprefix("sha256:"))
        for version in ("2", "v2"):
            for podman_image_id in podman_image_ids:
                with self.subTest(version=version, podman_image_id=podman_image_id):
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
                                stdout=f"{podman_image_id}|{SANDBOX_PROFILE_VALUE}\n",
                            ),
                        ],
                    ) as run_command:
                        verified = _verify_runtime("podman", {"PATH": ""}, IMAGE_ID)

                    self.assertTrue(verified)
                    self.assertEqual(run_command.call_count, 2)
                    inspect_command = run_command.call_args_list[1].args[0]
                    self.assertEqual(inspect_command[-1], IMAGE_ID.removeprefix("sha256:"))

        info = {
            "host": {
                "security": {"rootless": True, "seccompEnabled": True},
                "cgroupManager": "systemd",
                "cgroupVersion": "v1",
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

    def test_unsupported_platform_fails_closed_without_read_or_process(self) -> None:
        for platform_name in ("win32", "darwin"):
            with self.subTest(platform=platform_name):
                with (
                    patch("faultweft.sandbox.sys.platform", platform_name),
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
                        approved_image_id=IMAGE_ID,
                        expected_sha256=EMPTY_TEST_SHA256,
                        approved=True,
                    )

                self.assertEqual(result.status, "sandbox_unavailable")
                self.assertFalse(result.started)
                find_runtime.assert_not_called()
                process_start.assert_not_called()
                run_command.assert_not_called()
                read_test.assert_not_called()

    def test_missing_podman_fails_closed_without_open_or_fallback(self) -> None:
        with (
            patch("faultweft.sandbox.sys.platform", "linux"),
            patch("faultweft.sandbox.SANDBOX_BACKEND_VERIFIED", True),
            patch("faultweft.sandbox.verify_image_provenance", return_value=True),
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
                approved_image_id=IMAGE_ID,
                expected_sha256=EMPTY_TEST_SHA256,
                approved=True,
            )

        self.assertEqual(result.status, "sandbox_unavailable")
        self.assertFalse(result.started)
        process_start.assert_not_called()
        run_command.assert_not_called()
        read_test.assert_not_called()
        trusted_runner.assert_not_called()

    def test_container_runtime_does_not_inherit_host_stdin(self) -> None:
        class _Stream:
            def read(self, _size: int) -> bytes:
                return b""

            def close(self) -> None:
                return None

        class _Process:
            stdout = _Stream()
            stderr = _Stream()

            def wait(self, timeout: float) -> int:
                return 0

        with tempfile.TemporaryDirectory() as stage_name:
            stage = Path(stage_name)
            stage_details = stage.stat()
            stage_manifest_digest = _stage_manifest_digest(stage)
            with (
                patch("faultweft.sandbox.subprocess.Popen", return_value=_Process()) as start,
                patch("faultweft.sandbox._remove_container", return_value=True),
            ):
                result = _execute_container(
                    "podman",
                    {
                        "PATH": "",
                        "FAULTWEFT_PODMAN_HOOKS_DIR": "/tmp/faultweft-empty-hooks",
                    },
                    stage,
                    IMAGE_ID,
                    timeout_seconds=1,
                )

        self.assertEqual(result.status, "passed")
        self.assertIs(start.call_args.kwargs["stdin"], subprocess.DEVNULL)
        command = start.call_args.args[0]
        self.assertIn("--hooks-dir=/tmp/faultweft-empty-hooks", command)
        self.assertIn("--security-opt=mask=/dev/full", command)
        self.assertIn("--security-opt=mask=/dev/tty", command)
        self.assertEqual(command[2], "run")
        tmpfs_mounts = [argument for argument in command if argument.startswith("--tmpfs=")]
        self.assertEqual(len(tmpfs_mounts), 5)
        self.assertIn(
            "--tmpfs=/dev/hugepages:ro,noexec,nosuid,nodev,size=64k,mode=0755,notmpcopyup",
            command,
        )
        self.assertTrue(
            all(
                option not in mount
                for mount in tmpfs_mounts
                for option in ("uid=", "gid=", "nr_inodes=")
            )
        )
        run_mount = next(mount for mount in tmpfs_mounts if mount.startswith("--tmpfs=/run:"))
        self.assertIn("mode=0755", run_mount)
        self.assertIn(f"--env=FAULTWEFT_STAGE_DEVICE={stage_details.st_dev}", command)
        self.assertIn(f"--env=FAULTWEFT_STAGE_MANIFEST_SHA256={stage_manifest_digest}", command)
        self.assertEqual(command[-5], IMAGE_ID.removeprefix("sha256:"))

    def test_runner_error_exposes_safe_reason_without_runtime_output(self) -> None:
        class _Stream:
            def __init__(self, content: bytes) -> None:
                self.content = content

            def read(self, _size: int) -> bytes:
                content, self.content = self.content, b""
                return content

            def close(self) -> None:
                return None

        class _Process:
            stdout = _Stream(b"")
            stderr = _Stream(b"synthetic-private-runtime-output")

            def wait(self, timeout: float) -> int:
                return 125

        with tempfile.TemporaryDirectory() as stage_name:
            with (
                patch("faultweft.sandbox.subprocess.Popen", return_value=_Process()),
                patch("faultweft.sandbox._remove_container", return_value=True),
            ):
                result = _execute_container(
                    "podman",
                    {
                        "PATH": "",
                        "FAULTWEFT_PODMAN_HOOKS_DIR": "/tmp/faultweft-empty-hooks",
                    },
                    Path(stage_name),
                    IMAGE_ID,
                    timeout_seconds=1,
                )

        self.assertEqual(result.status, "runner_error")
        self.assertIn("runtime_exit_125", result.stderr)
        self.assertIn("runtime_error_unclassified", result.stderr)
        self.assertNotIn("synthetic-private-runtime-output", result.stderr)


if __name__ == "__main__":
    unittest.main()
