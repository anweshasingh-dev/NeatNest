"""Construct a read-only plan from scanned names and validated categories."""

from pathlib import Path
import stat

from ollama_client import CATEGORIES


class PreviewError(Exception):
    """A fixed, user-facing preview validation failure."""


INVALID_PLAN = "A safe preview could not be generated. Scan the folder and request suggestions again."
BLOCKED_DESTINATION = "A destination already exists or is unavailable. Check category folders and files, then request suggestions again. Your files are unchanged."


def _is_link(metadata):
    # Reject all Windows reparse points, including junctions and symlinks.
    return stat.S_ISLNK(metadata.st_mode) or bool(
        getattr(metadata, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def _safe_filename(name):
    if (
        not isinstance(name, str) or not name or name in (".", "..")
        or name.endswith((".", " "))
        or any(character in '<>:"/\\|?*' or ord(character) < 32 or ord(character) == 127 for character in name)
    ):
        return False
    stem = name.split(".", 1)[0].rstrip(" ").upper()
    reserved = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    reserved.update(prefix + digit for prefix in ("COM", "LPT") for digit in "123456789¹²³")
    return stem not in reserved


def build_organization_preview(folder_path, files, suggestions):
    """Return original names and relative destinations; perform no writes.

    Recheck filesystem metadata after inference. Every destination must be an
    ordinary category directory under the scanned root, with no existing target.
    This is a snapshot for review, never authorization for a later file operation.
    """
    try:
        names = [file["name"] for file in files]
        if (
            not isinstance(suggestions, dict) or len(set(names)) != len(names)
            or set(suggestions) != set(names)
        ):
            raise PreviewError(INVALID_PLAN)
        folder = Path(folder_path)
        metadata = folder.lstat()
        if _is_link(metadata) or not stat.S_ISDIR(metadata.st_mode):
            raise PreviewError(INVALID_PLAN)
        folder = folder.resolve(strict=True)
        plan = []
        for name in names:
            category = suggestions[name]
            if not _safe_filename(name) or category not in CATEGORIES:
                raise PreviewError(INVALID_PLAN)
            source_metadata = (folder / name).lstat()
            if _is_link(source_metadata) or not stat.S_ISREG(source_metadata.st_mode):
                raise PreviewError(INVALID_PLAN)
            category_folder = folder / category
            try:
                category_metadata = category_folder.lstat()
            except FileNotFoundError:
                pass
            else:
                if _is_link(category_metadata) or not stat.S_ISDIR(category_metadata.st_mode):
                    raise PreviewError(BLOCKED_DESTINATION)
            destination = category_folder / name
            if not destination.resolve().is_relative_to(folder):
                raise PreviewError(INVALID_PLAN)
            try:
                destination.lstat()
            except FileNotFoundError:
                pass
            else:
                raise PreviewError(BLOCKED_DESTINATION)
            plan.append({"name": name, "category": category, "destination": f"{category}/{name}"})
        return {"folder": str(folder), "files": plan}
    except (OSError, ValueError, RuntimeError):
        raise PreviewError(INVALID_PLAN) from None
