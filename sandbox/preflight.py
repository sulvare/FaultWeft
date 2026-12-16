"""Safely identify which fixed Podman option group prevents container startup."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from uuid import uuid4

from faultweft.sandbox import (
    _IMAGE_ID,
    _classify_runtime_error,
    _kill_container,
    _prepare_runtime_config,
    _remove_container,
    _runtime_environment,
)


def _phase_options(stage: Path) -> tuple[tuple[str, tuple[str, ...]], ...]:
    stage_stat = stage.stat()
    return (
        (
            "base",
            (
                "--network=none",
                "--no-hosts",
                "--hostname=faultweft-sandbox",
                "--image-volume=ignore",
                "--read-only",
                "--read-only-tmpfs=false",
            ),
        ),
        (
            "identity",
            (
                "--userns=keep-id:uid=65534,gid=65534",
                "--user=65534:65534",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",
            ),
        ),
        (
            "resources",
            (
                "--pids-limit=32",
                "--cgroup-conf=memory.swap.max=0",
                "--memory=256m",
                "--cpus=1",
                "--ulimit=nofile=64:64",
                "--ulimit=core=0:0",
            ),
        ),
        ("tmpfs-tmp", ("--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777",)),
        (
            "tmpfs-var-tmp",
            ("--tmpfs=/var/tmp:rw,noexec,nosuid,nodev,size=8m,mode=1777",),
        ),
        ("tmpfs-run", ("--tmpfs=/run:rw,noexec,nosuid,nodev,size=8m,mode=0755",)),
        (
            "tmpfs-dev-shm",
            ("--tmpfs=/dev/shm:rw,noexec,nosuid,nodev,size=8m,mode=1777",),
        ),
        ("stage-work", ("--volume", f"{stage}:/work:ro,Z")),
        ("resolver", ("--volume", f"{stage / 'empty-resolv.conf'}:/etc/resolv.conf:ro,Z")),
        (
            "application-options",
            (
                "--workdir=/work",
                "--env=HOME=/tmp",
                "--env=PYTHONNOUSERSITE=1",
                "--env=PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
                f"--env=FAULTWEFT_STAGE_DEVICE={stage_stat.st_dev}",
                f"--env=FAULTWEFT_STAGE_INODE={stage_stat.st_ino}",
            ),
        ),
    )


def run_preflight(image_id: str) -> str:
    """Run only a fixed Python no-op, returning a safe phase/category summary."""
    if not isinstance(image_id, str) or _IMAGE_ID.fullmatch(image_id) is None:
        return "phase=image;category=runtime_image_setup_failed"
    runtime = shutil.which("podman")
    if runtime is None:
        return "phase=runtime;category=runtime_error_unclassified"

    try:
        with tempfile.TemporaryDirectory(prefix="faultweft-preflight-") as name:
            root = Path(name)
            config_dir = root / "config"
            config_dir.mkdir()
            config_file, config_home = _prepare_runtime_config(config_dir)
            environment = _runtime_environment(config_file, config_home)
            stage = root / "stage"
            stage.mkdir()
            resolver = stage / "empty-resolv.conf"
            resolver.write_bytes(b"")
            resolver.chmod(0o444)

            accumulated: list[str] = []
            for index, (phase, options) in enumerate(_phase_options(stage)):
                accumulated.extend(options)
                container_name = f"faultweft-preflight-{index}-{uuid4().hex[:12]}"
                command = [
                    runtime,
                    f"--hooks-dir={environment['FAULTWEFT_PODMAN_HOOKS_DIR']}",
                    "run",
                    "--rm",
                    "--name",
                    container_name,
                    "--pull=never",
                    *accumulated,
                    "--entrypoint=/usr/local/bin/python",
                    image_id.removeprefix("sha256:"),
                    "-I",
                    "-S",
                    "-c",
                    "pass",
                ]
                try:
                    result = subprocess.run(
                        command,
                        cwd="/tmp",
                        env=environment,
                        shell=False,
                        close_fds=True,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.PIPE,
                        text=True,
                        timeout=20,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    _kill_container(runtime, environment, container_name)
                    if not _remove_container(runtime, environment, container_name):
                        return f"phase={phase};category=container_cleanup_unverified"
                    return f"phase={phase};category=runtime_wait_failed"
                except OSError:
                    return f"phase={phase};category=runtime_error_unclassified"

                if result.returncode != 0:
                    category = _classify_runtime_error(result.stderr)
                    if not _remove_container(runtime, environment, container_name):
                        category = "container_cleanup_unverified"
                    return f"phase={phase};category={category}"

            return "phase=complete;category=none"
    except (OSError, ValueError, KeyError, RuntimeError):
        return "phase=diagnostic;category=runtime_error_unclassified"


def main() -> int:
    image_id = os.environ.get("FAULTWEFT_SANDBOX_IMAGE_ID", "")
    print("### Safe sandbox preflight")
    print(f"- {run_preflight(image_id)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
