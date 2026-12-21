"""Publication of prepared templates on a local POSIX organization provider."""

import fcntl
import os
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management.base import CommandError


PENDING = ".template-import-pending"
STAGING_PREFIX = ".template-import-stage-"


class TemplatePublicationUnavailable(CommandError):
    """A participating reader cannot obtain a complete edition yet."""


def _acquire(descriptor, timeout):
    if timeout is None:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        return
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise TemplatePublicationUnavailable("Template catalog is busy. Retry shortly.") from None
            time.sleep(0.05)


@contextmanager
def provider_lock(root, *, create=False, timeout=None):
    """Lock the directory inode, including on read-only mounts.

    If absent, coordinate its creation with a reader of the empty provider.
    Closing the descriptor also releases the lock on process exit.
    """
    root = Path(root).resolve()
    try:
        descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    except FileNotFoundError:
        with provider_lock(root.parent, create=create, timeout=timeout):
            if create:
                root.mkdir(exist_ok=True)
            if root.exists():
                with provider_lock(root, timeout=timeout):
                    yield
            else:
                yield
        return
    try:
        _acquire(descriptor, timeout)
        yield
    finally:
        os.close(descriptor)


def require_complete(root):
    if (root / PENDING).exists():
        raise TemplatePublicationUnavailable(
            "Template publication needs recovery. Run ingest_document_templates --recover-only before syncing."
        )


def _entries(directory):
    # iterdir propagates scan errors. Recovery must never mistake an
    # unreadable subtree for an empty directory.
    for path in directory.iterdir():
        yield path
        if path.is_dir():
            yield from _entries(path)


def finish_publication(root):
    """Roll forward remaining files of a committed batch while exclusively locked."""
    pending = root / PENDING
    if not pending.exists():
        return
    # A successful rename consumes one journal entry. Restarting needs only
    # the remaining files. Keep the marker until every rename has succeeded.
    entries = sorted(_entries(pending))
    files = [entry for entry in entries if entry.is_file()]
    for source in sorted(files, key=lambda path: path.name == "manifest.yaml"):
        target = root / source.relative_to(pending)
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(source, target)
    # Only remove empty directories. If a file remains, retain the marker.
    for directory in reversed(entries):
        if directory.is_dir():
            directory.rmdir()
    pending.rmdir()


@contextmanager
def stage_publication(root):
    """Caller holds provider_lock and has finished any prior publication."""
    with TemporaryDirectory(dir=root, prefix=STAGING_PREFIX) as scratch:
        output = Path(scratch) / "output"
        output.mkdir(mode=0o700)
        yield output
        # This rename is the decision to publish. Before it, live files are
        # untouched. After it, even a killed writer leaves a recoverable batch.
        device = output.stat().st_dev
        for source in _entries(output):
            if source.is_file():
                target = root / source.relative_to(output)
                parent = next(p for p in target.parents if p.exists())
                if not parent.is_dir() or target.is_dir():
                    raise CommandError(f"Template output location is occupied: {target}")
                if parent.stat().st_dev != device:
                    raise CommandError("Template outputs and staging must share a filesystem.")
        output.rename(root / PENDING)
        finish_publication(root)
