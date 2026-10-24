import os
import secrets
from pathlib import Path
import stat

from flask import Flask, flash, redirect, render_template, request, session, url_for

from ollama_client import SuggestionError, suggest_organization
from organization import PreviewError, build_organization_preview
from organizer import OrganizationError, OrganizationStore, organize_selected

app = Flask(__name__)
app.config.update(
    SECRET_KEY=secrets.token_hex(32),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Strict",
    TEMPLATES_AUTO_RELOAD=True,
)
organization_store = OrganizationStore()


@app.context_processor
def template_assets():
    def asset_url(filename):
        version = (Path(app.static_folder) / filename).stat().st_mtime_ns
        return url_for("static", filename=filename, v=version)
    return {"asset_url": asset_url}


def format_file_size(size):
    """Format a byte count using binary units."""
    if size < 1024:
        return f"{size} B"
    amount = size / 1024
    for unit in ("KiB", "MiB", "GiB", "TiB", "PiB", "EiB"):
        if amount < 1024 or unit == "EiB":
            return f"{amount:.1f} {unit}"
        amount /= 1024


def scan_folder(folder_path):
    """Read immediate regular-file metadata without following entry links."""
    folder_stat = os.stat(folder_path, follow_symlinks=False)
    is_junction = (
        getattr(folder_stat, "st_reparse_tag", None)
        == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)
    )
    if stat.S_ISLNK(folder_stat.st_mode) or is_junction:
        raise ValueError("Directory links are not scanned.")
    if not stat.S_ISDIR(folder_stat.st_mode):
        raise NotADirectoryError

    files = []
    with os.scandir(folder_path) as entries:
        for entry in entries:
            metadata = entry.stat(follow_symlinks=False)
            if stat.S_ISREG(metadata.st_mode):
                files.append({
                    "name": entry.name,
                    "extension": Path(entry.name).suffix or "No extension",
                    "size": format_file_size(metadata.st_size),
                })
    return sorted(files, key=lambda file: file["name"].casefold())


@app.get("/organization/<result_id>", endpoint="organization_result")
@app.route("/", methods=["GET", "POST"])
def index(result_id=None):
    folder_path = ""
    files = []
    scanned = False
    error = None
    suggestion_error = None
    suggestions = {}
    preview = None
    preview_error = None
    plan_id = None
    organization_report = None
    organization_error = None

    if result_id:
        try:
            organization_report = organization_store.get_result(result_id, session.get("organizer_id"))
            folder_path = organization_report["folder"]
        except OrganizationError as failure:
            organization_error = str(failure)

    if request.method == "POST" or organization_report:
        if not organization_report:
            folder_path = request.form.get("folder_path", "")
        if not folder_path.strip():
            error = "Enter a folder path to scan."
        else:
            try:
                files = scan_folder(folder_path.strip())
                scanned = True
            except FileNotFoundError:
                error = "The folder or one of its files could not be found. Check the path and try again."
            except NotADirectoryError:
                error = "That path does not point to a folder. Enter a directory path."
            except PermissionError:
                error = "Access denied. Choose a folder you have permission to read."
            except ValueError:
                error = "Enter a valid folder path. Use the folder's direct path rather than a directory link or junction."
            except OSError:
                error = "This folder could not be read. It may be unavailable or in use. Check access and try again."

    if scanned and files and request.form.get("action") == "suggest":
        try:
            suggestions = suggest_organization(files)
        except SuggestionError as failure:
            suggestion_error = str(failure)
        else:
            try:
                preview = build_organization_preview(folder_path.strip(), files, suggestions)
                owner = session.setdefault("organizer_id", secrets.token_urlsafe(32))
                plan_id = organization_store.save_plan(preview, owner)
            except (PreviewError, OrganizationError) as failure:
                preview_error = str(failure)

    return render_template(
        "index.html", folder_path=folder_path, files=files, scanned=scanned, error=error,
        suggestions=suggestions, suggestion_error=suggestion_error,
        preview=preview, preview_error=preview_error, plan_id=plan_id,
        organization_report=organization_report, organization_error=organization_error,
    )


@app.post("/organize")
def organize():
    owner = session.get("organizer_id")
    try:
        plan = organization_store.take_plan(request.form.get("plan_id", ""), owner)
    except OrganizationError as failure:
        flash(str(failure), "organization_error")
        return redirect(url_for("index", _anchor="results"), code=303)
    try:
        report = organize_selected(plan, request.form.getlist("selected_files"))
    except OrganizationError as failure:
        report = {"folder": plan["folder"], "moved": [], "failed": [], "error": str(failure)}
    receipt = organization_store.save_result(report, owner)
    return redirect(url_for("organization_result", result_id=receipt, _anchor="results"), code=303)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000)
