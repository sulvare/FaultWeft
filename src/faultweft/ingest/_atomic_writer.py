"""Atomic creation of new files without replacing an existing path."""

from __future__ import annotations

from collections.abc import Iterable
import os
from pathlib import Path
import tempfile


class AtomicWriteError(Exception):
    """Describe a failed write without including a path or file contents."""

    def __init__(
        self,
        *,
        already_exists: bool = False,
        published: bool = False,
        cleanup_failed: bool = False,
        too_large: bool = False,
    ) -> None:
        super().__init__()
        self.already_exists = already_exists
        self.published = published
        self.cleanup_failed = cleanup_failed
        self.too_large = too_large


def write_new_file(content: bytes, destination: Path, *, prefix: str) -> int:
    """Write bytes atomically, refusing to replace an existing destination."""
    temporary_path: Path | None = None
    file_descriptor: int | None = None
    published = False
    already_exists = False
    write_failed = False
    cleanup_failed = False

    try:
        file_descriptor, temporary_name = tempfile.mkstemp(
            prefix=prefix,
            suffix=".tmp",
            dir=destination.parent,
        )
        temporary_path = Path(temporary_name)
        with os.fdopen(file_descriptor, "wb") as stream:
            file_descriptor = None
            written = stream.write(content)
            if written != len(content):
                raise OSError("incomplete file write")
            stream.flush()
            os.fsync(stream.fileno())

        # Windows rename refuses an existing destination. POSIX rename may
        # replace it, so publish there with a no-clobber hard link.
        if os.name == "nt":
            os.rename(temporary_path, destination)
        else:
            os.link(temporary_path, destination)
        published = True
    except FileExistsError:
        already_exists = True
    except (OSError, TypeError, ValueError, NotImplementedError):
        write_failed = True
    finally:
        if file_descriptor is not None:
            try:
                os.close(file_descriptor)
            except OSError:
                pass
        if temporary_path is not None:
            try:
                temporary_path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                cleanup_failed = True

    if already_exists or write_failed or cleanup_failed:
        raise AtomicWriteError(
            already_exists=already_exists,
            published=published,
            cleanup_failed=cleanup_failed,
        ) from None

    return len(content)


def write_new_file_chunks(
    chunks: Iterable[bytes],
    destination: Path,
    *,
    prefix: str,
    max_bytes: int,
) -> int:
    """Atomically write bounded chunks without replacing an existing path."""
    temporary_path: Path | None = None
    file_descriptor: int | None = None
    published = False
    already_exists = False
    write_failed = False
    cleanup_failed = False
    too_large = False
    total_bytes = 0
    pending_error: Exception | None = None

    try:
        file_descriptor, temporary_name = tempfile.mkstemp(
            prefix=prefix,
            suffix=".tmp",
            dir=destination.parent,
        )
        temporary_path = Path(temporary_name)
        with os.fdopen(file_descriptor, "wb") as stream:
            file_descriptor = None
            for chunk in chunks:
                if not isinstance(chunk, bytes):
                    raise TypeError("file chunks must be bytes")
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    too_large = True
                    break
                written = stream.write(chunk)
                if written != len(chunk):
                    raise OSError("incomplete file write")
            if not too_large:
                stream.flush()
                os.fsync(stream.fileno())

        if not too_large:
            # Windows rename refuses an existing destination. POSIX rename may
            # replace it, so publish there with a no-clobber hard link.
            if os.name == "nt":
                os.rename(temporary_path, destination)
            else:
                os.link(temporary_path, destination)
            published = True
    except FileExistsError:
        already_exists = True
    except (OSError, NotImplementedError):
        write_failed = True
    except Exception as exc:
        pending_error = exc
    finally:
        if file_descriptor is not None:
            try:
                os.close(file_descriptor)
            except OSError:
                pass
        if temporary_path is not None:
            try:
                temporary_path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                cleanup_failed = True

    if pending_error is not None:
        if cleanup_failed:
            raise AtomicWriteError(
                published=published,
                cleanup_failed=True,
            ) from pending_error
        raise pending_error

    if already_exists or write_failed or cleanup_failed or too_large:
        raise AtomicWriteError(
            already_exists=already_exists,
            published=published,
            cleanup_failed=cleanup_failed,
            too_large=too_large,
        ) from None

    return total_bytes
