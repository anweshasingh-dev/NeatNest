"""Apply a reviewed organization plan using Windows no-overwrite moves."""

from collections import OrderedDict
from contextlib import contextmanager, ExitStack
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import secrets
import stat
import threading
import time

from ollama_client import CATEGORIES
from organization import PreviewError, _is_link, _safe_filename, build_organization_preview


class OrganizationError(Exception):
    """A fixed message safe to display to the user."""


EXPIRED_PLAN = "This organization plan has expired or was already used. Scan the folder and request suggestions again."
CHANGED_PLAN = "The folder or selected files changed since the preview. Nothing was moved. Scan the folder and request suggestions again."


def _directory_identity(path):
    metadata = path.lstat()
    if _is_link(metadata) or not stat.S_ISDIR(metadata.st_mode):
        raise OrganizationError(CHANGED_PLAN)
    return metadata.st_dev, metadata.st_ino


def _file_identity(path):
    metadata = path.lstat()
    if _is_link(metadata) or not stat.S_ISREG(metadata.st_mode):
        raise OrganizationError(CHANGED_PLAN)
    return metadata.st_dev, metadata.st_ino, metadata.st_size, metadata.st_mtime_ns


def capture_plan(preview):
    """Bind a validated preview to the exact root and source file metadata."""
    folder = Path(preview["folder"])
    try:
        build_organization_preview(str(folder), preview["files"], {
            row["name"]: row["category"] for row in preview["files"]
        })
        return {
            "folder": str(folder), "identity": _directory_identity(folder),
            "files": [{**row, "identity": _file_identity(folder / row["name"])} for row in preview["files"]],
        }
    except (OSError, PreviewError, ValueError):
        raise OrganizationError(CHANGED_PLAN) from None


class OrganizationStore:
    """Bounded, expiring, browser-bound plans and read-only result receipts.

    Taking a plan consumes it atomically, so double-clicks and repeated POSTs
    cannot apply it twice. Nothing is persisted to the user's filesystem.
    """
    def __init__(self, ttl=1800, capacity=128, clock=time.monotonic):
        self.ttl = ttl
        self.capacity = capacity
        self.clock = clock
        self._records = OrderedDict()
        self._lock = threading.Lock()

    def _prune(self):
        now = self.clock()
        for token, record in list(self._records.items()):
            if record[0] <= now:
                del self._records[token]

    def _save(self, payload, owner, kind):
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._prune()
            while len(self._records) >= self.capacity:
                self._records.popitem(last=False)
            self._records[token] = (self.clock() + self.ttl, owner, kind, payload)
        return token

    def save_plan(self, preview, owner):
        return self._save(capture_plan(preview), owner, "plan")

    def save_result(self, report, owner):
        return self._save(report, owner, "result")

    def _get(self, token, owner, kind, consume=False):
        with self._lock:
            self._prune()
            record = self._records.get(token)
            if not owner or record is None or record[1] != owner or record[2] != kind:
                raise OrganizationError(EXPIRED_PLAN)
            if consume:
                del self._records[token]
            return record[3]

    def take_plan(self, token, owner):
        return self._get(token, owner, "plan", consume=True)

    def get_result(self, token, owner):
        return self._get(token, owner, "result")


@contextmanager
def _lock_directory(path):
    """Hold a Windows directory open without permitting rename or deletion.

    FILE_FLAG_OPEN_REPARSE_POINT prevents following a directory link while
    opening it. No elevated privileges are requested; access failures stop work.
    """
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                       wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    # FILE_LIST_DIRECTORY access makes Windows enforce delete sharing.
    # Share read/write, but not delete; OPEN_EXISTING; directory + no-follow.
    handle = create(str(path), 0x1, 0x3, None, 3, 0x02000000 | 0x00200000, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        _directory_identity(path)
        yield
    finally:
        close(handle)


def _check_root(plan):
    folder = Path(plan["folder"])
    if folder.resolve(strict=True) != folder or _directory_identity(folder) != plan["identity"]:
        raise OrganizationError(CHANGED_PLAN)
    return folder


def _check_files(plan, rows):
    folder = _check_root(plan)
    build_organization_preview(str(folder), rows, {row["name"]: row["category"] for row in rows})
    for row in rows:
        if _file_identity(folder / row["name"]) != row["identity"]:
            raise OrganizationError(CHANGED_PLAN)
    return folder


def organize_selected(plan, selected_names, journal=None, operation_id=None):
    """Move only selected, unchanged sources; never replace a destination.

    Windows os.rename fails atomically if a destination exists. We intentionally
    avoid shutil.move's copy fallback and Unix rename's overwrite semantics.
    Directory handles keep the root, its ancestors and each category in place
    during writes. Errors after earlier successful moves are reported per file.
    """
    if os.name != "nt":
        raise OrganizationError("Automatic organization is currently supported on Windows only.")
    available = {row["name"]: row for row in plan["files"]}
    if (not selected_names or len(set(selected_names)) != len(selected_names)
            or any(name not in available for name in selected_names)):
        raise OrganizationError("Select at least one file from the preview. No files were moved. Request suggestions again to retry.")
    selected = set(selected_names)
    rows = [row for row in plan["files"] if row["name"] in selected]
    if any(not _safe_filename(row["name"]) or row["category"] not in CATEGORIES for row in rows):
        raise OrganizationError(CHANGED_PLAN)
    report = {"folder": plan["folder"], "moved": [], "failed": [], "selected_count": len(rows)}
    try:
        folder = Path(plan["folder"])
        with ExitStack() as locks:
            # Lock ancestors first, preventing their replacement with junctions.
            for directory in [*reversed(folder.parents), folder]:
                locks.enter_context(_lock_directory(directory))
            _check_files(plan, rows)  # All selected files pass before any mkdir.
            for row in rows:
                try:
                    _check_files(plan, [row])
                    category = folder / row["category"]
                    category.mkdir(exist_ok=True)
                    with _lock_directory(category):
                        _check_files(plan, [row])
                        if journal is not None:
                            journal.checkpoint(operation_id, row["name"], category_identity=_directory_identity(category))
                            _check_files(plan, [row])
                        os.rename(folder / row["name"], category / row["name"])
                    report["moved"].append({"name": row["name"], "destination": row["destination"]})
                except FileExistsError:
                    report["failed"].append({"name": row["name"], "reason": "The destination already exists. No file was overwritten."})
                except PermissionError:
                    report["failed"].append({"name": row["name"], "reason": "Access denied or file in use. Close the file and try again."})
                except (OSError, PreviewError, OrganizationError, ValueError):
                    report["failed"].append({"name": row["name"], "reason": "The source or destination changed, or the file could not be moved. Scan again to retry."})
                if journal is not None:
                    if report["failed"] and report["failed"][-1]["name"] == row["name"]:
                        journal.checkpoint(operation_id, row["name"], "failed", report["failed"][-1]["reason"])
                    else:
                        journal.checkpoint(operation_id, row["name"], "moved")
        return report
    except (OSError, PreviewError, ValueError, RuntimeError):
        raise OrganizationError(CHANGED_PLAN) from None


UNDO_CHANGED = "The file or its folder changed after organization. It was not restored."
UNDO_CONFLICT = "The original path is occupied. No file was overwritten."


def _restore_file(record, row, journal):
    folder = _check_root({**record, "identity": tuple(record["identity"])})
    name, category = row["name"], row["category"]
    if not _safe_filename(name) or category not in CATEGORIES or row["destination"] != f"{category}/{name}":
        raise OrganizationError(UNDO_CHANGED)
    original = folder / name
    source = folder / category / name
    identity = tuple(row["identity"])
    # A crash after rename but before its checkpoint can be reconciled without
    # moving anything twice. lstat never follows a file link.
    try:
        original_metadata = original.lstat()
    except FileNotFoundError:
        original_metadata = None
    if original_metadata is not None:
        if (row["state"] in ("pending", "restore_pending") and not _is_link(original_metadata)
                and stat.S_ISREG(original_metadata.st_mode) and _file_identity(original) == identity):
            try:
                source.lstat()
            except FileNotFoundError:
                state = "restored" if row["state"] == "restore_pending" else "not_moved"
                journal.checkpoint(record["id"], name, state, "This file was not moved before the operation stopped.")
                return
        raise OrganizationError(UNDO_CONFLICT)
    with _lock_directory(folder / category):
        _check_root({**record, "identity": tuple(record["identity"])})
        if _directory_identity(folder / category) != tuple(row.get("category_identity", ())):
            raise OrganizationError(UNDO_CHANGED)
        if _file_identity(source) != identity:
            raise OrganizationError(UNDO_CHANGED)
        journal.checkpoint(record["id"], name, "restore_pending", moved=True)
        # Recheck both names immediately before the Windows no-overwrite rename.
        try:
            original.lstat()
        except FileNotFoundError:
            pass
        else:
            raise OrganizationError(UNDO_CONFLICT)
        if _file_identity(source) != identity:
            raise OrganizationError(UNDO_CHANGED)
        os.rename(source, original)
    journal.checkpoint(record["id"], name, "restored")


def undo_organization(record, journal):
    """Restore a claimed receipt once, preserving conflicts and changed files."""
    if os.name != "nt":
        raise OrganizationError("Undo organization is currently supported on Windows only.")
    rows = [row for row in record["files"] if row["state"] in ("moved", "pending", "restore_pending")]
    try:
        folder = Path(record["folder"])
        with ExitStack() as locks:
            for directory in [*reversed(folder.parents), folder]:
                locks.enter_context(_lock_directory(directory))
            for row in rows:
                try:
                    _restore_file(record, row, journal)
                except FileExistsError:
                    journal.checkpoint(record["id"], row["name"], "restore_failed", UNDO_CONFLICT)
                except PermissionError:
                    journal.checkpoint(record["id"], row["name"], "restore_failed", "Access denied or file in use. The file was not restored.")
                except (OSError, OrganizationError, ValueError, RuntimeError):
                    journal.checkpoint(record["id"], row["name"], "restore_failed", UNDO_CHANGED)
    except (OSError, OrganizationError, ValueError, RuntimeError):
        for row in rows:
            journal.checkpoint(record["id"], row["name"], "restore_failed", UNDO_CHANGED)
    journal.finish_undo(record["id"])
