import hashlib
import os
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
import shutil
import stat
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import app as neatnest
from ollama_client import CATEGORIES, SuggestionError
from organization import PreviewError, build_organization_preview
from testing.test_app import TemporaryFolderTestCase


class PreviewTests(TemporaryFolderTestCase):
    def preview(self, suggestions=None):
        files = neatnest.scan_folder(str(self.folder))
        if suggestions is None:
            suggestions = {file["name"]: "Documents" for file in files}
        return build_organization_preview(str(self.folder), files, suggestions)

    def test_destinations_preserve_names_and_stay_under_root(self):
        names = ["report.pdf", "Screenshot.png", "movie.mp4", "Recording.m4a", "backup.zip", "app.py", "README"]
        suggestions = dict(zip(names, CATEGORIES))
        for name in names:
            self.make_file(name)
        preview = self.preview(suggestions)
        self.assertEqual(Path(preview["folder"]), self.folder.resolve())
        self.assertEqual({row["name"]: row["destination"] for row in preview["files"]}, {
            name: f"{category}/{name}" for name, category in suggestions.items()
        })
        for row in preview["files"]:
            destination = (Path(preview["folder"]) / row["destination"]).resolve()
            self.assertTrue(destination.is_relative_to(self.folder.resolve()))
            self.assertEqual(destination.name, row["name"])

    def test_unicode_spaces_dotfiles_and_no_extension(self):
        names = ["caf\u00e9 \u6587\u4ef6 & 'notes'.TXT", ".settings", "README", "archive.backup.tar.gz"]
        for name in names:
            self.make_file(name)
        preview = self.preview({name: "Miscellaneous" for name in names})
        self.assertEqual({row["destination"] for row in preview["files"]}, {
            "Miscellaneous/" + name for name in names
        })

    def test_rejects_unsafe_filename_components(self):
        names = ["", ".", "..", "../outside.txt", "..\\outside.txt", "/absolute.txt", "C:\\outside.txt",
                 "C:drive.txt", "\\\\host\\share", "nested/file.txt", "nested\\file.txt", "file:stream",
                 "bad\0.txt", "bad\n.txt", "bad\x7f.txt", "file.", "file ", "CON", "nul.txt", "AUX.txt",
                 "COM1.log", "LPT9", "COM\u00b9.txt", "CON .txt", "CONIN$", "bad?.txt", "bad*.txt",
                 'bad".txt', "bad<.txt", "bad>.txt", "bad|.txt"]
        for name in names:
            with self.subTest(name=name), self.assertRaises(PreviewError):
                build_organization_preview(str(self.folder), [{"name": name}], {name: "Documents"})

    def test_rejects_unvalidated_categories_and_mismatched_files(self):
        self.make_file("report.txt")
        for category in ("../outside", "C:\\outside", "/tmp", "documents", "Documents/Other", "Documents ", None, []):
            with self.subTest(category=category), self.assertRaises(PreviewError):
                self.preview({"report.txt": category})
        for suggestions in ({}, {"invented.txt": "Documents"}, {"report.txt": "Documents", "extra.txt": "Audio"}):
            with self.subTest(suggestions=suggestions), self.assertRaises(PreviewError):
                self.preview(suggestions)
        with self.assertRaises(PreviewError):
            build_organization_preview(str(self.folder), [{"name": "report.txt"}] * 2, {"report.txt": "Documents"})

    def test_existing_ordinary_category_folder_is_allowed(self):
        self.make_file("report.txt")
        (self.folder / "Documents").mkdir()
        self.assertEqual(self.preview()["files"][0]["destination"], "Documents/report.txt")

    def test_existing_destination_or_non_directory_category_is_blocked(self):
        self.make_file("report.txt")
        category = self.folder / "Documents"
        category.write_bytes(b"not a folder")
        with self.assertRaises(PreviewError):
            self.preview()
        category.unlink()
        category.mkdir()
        for directory_target in (False, True):
            target = category / "report.txt"
            if directory_target:
                target.mkdir()
            else:
                target.write_bytes(b"do not overwrite")
            with self.subTest(directory_target=directory_target), self.assertRaises(PreviewError):
                self.preview()
            if directory_target:
                target.rmdir()
            else:
                self.assertEqual(target.read_bytes(), b"do not overwrite")
                target.unlink()

    def test_links_and_reparse_points_are_rejected_at_every_level(self):
        self.make_file("report.txt")
        files = neatnest.scan_folder(str(self.folder))
        original_lstat = Path.lstat
        for level in (self.folder, self.folder / "report.txt", self.folder / "Documents", self.folder / "Documents" / "report.txt"):
            for link_mode, attributes in ((stat.S_IFLNK, 0), (stat.S_IFDIR, 0x400)):
                def metadata(path, *args, **kwargs):
                    if path == level:
                        return SimpleNamespace(st_mode=link_mode, st_file_attributes=attributes)
                    return original_lstat(path, *args, **kwargs)
                with self.subTest(level=level, mode=link_mode), patch.object(Path, "lstat", metadata), self.assertRaises(PreviewError):
                    build_organization_preview(str(self.folder), files, {"report.txt": "Documents"})

    @unittest.skipUnless(os.name == "nt", "Windows junction safety")
    def test_real_category_junction_cannot_redirect_destinations(self):
        self.make_file("report.txt")
        target = self.root / "outside"
        target.mkdir()
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(self.folder / "Documents"), str(target)],
            capture_output=True,
        )
        if result.returncode:
            self.skipTest("Creating a test junction is unavailable")
        with self.assertRaises(PreviewError):
            self.preview()
        self.assertEqual(list(target.iterdir()), [])

    def test_resolved_destination_outside_root_is_rejected(self):
        self.make_file("report.txt")
        files = neatnest.scan_folder(str(self.folder))
        with patch.object(Path, "resolve", side_effect=[self.folder, self.root / "outside.txt"]), self.assertRaises(PreviewError):
            build_organization_preview(str(self.folder), files, {"report.txt": "Documents"})

    def test_source_removed_after_suggestions_is_friendly(self):
        file = self.make_file("report.txt")
        files = neatnest.scan_folder(str(self.folder))
        file.unlink()
        with self.assertRaises(PreviewError):
            build_organization_preview(str(self.folder), files, {"report.txt": "Documents"})

    def test_metadata_failures_do_not_leak_private_details(self):
        self.make_file("report.txt")
        files = neatnest.scan_folder(str(self.folder))
        for failure in (PermissionError, OSError):
            with self.subTest(failure=failure), patch.object(Path, "lstat", side_effect=failure("PRIVATE_DETAIL")), self.assertRaises(PreviewError) as caught:
                build_organization_preview(str(self.folder), files, {"report.txt": "Documents"})
            self.assertNotIn("PRIVATE_DETAIL", str(caught.exception))

    def test_preview_never_writes_or_reads_file_contents(self):
        self.make_file("report.txt", b"original contents")
        self.make_file("outside.txt", b"outside contents", directory=self.root)
        def snapshot():
            return {
                str(path.relative_to(self.root)): (
                    path.stat().st_mode, path.stat().st_size, path.stat().st_mtime_ns,
                    hashlib.sha256(path.read_bytes()).digest() if path.is_file() else None,
                ) for path in [self.root, *self.root.rglob("*")]
            }
        before = snapshot()
        with patch("builtins.open", side_effect=AssertionError("Opened contents")), patch("io.open", side_effect=AssertionError("Opened contents")):
            self.preview()
            self.preview()
        self.assertEqual(snapshot(), before)


class PreviewMarkup(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.inputs = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag == "input":
            self.inputs.append(dict(attrs))


class PreviewRouteTests(TemporaryFolderTestCase):
    def setUp(self):
        super().setUp()
        self.client = neatnest.app.test_client()

    def suggest(self, suggestions, **extra):
        with patch.object(neatnest, "suggest_organization", return_value=suggestions):
            return self.client.post("/", data={"folder_path": str(self.folder), "action": "suggest", **extra})

    def test_preview_is_available_only_after_successful_suggestions(self):
        self.make_file("report.txt")
        responses = [self.client.get("/"), self.client.post("/", data={"folder_path": str(self.folder)})]
        with patch.object(neatnest, "suggest_organization", side_effect=SuggestionError("Ollama unavailable")):
            responses.append(self.client.post("/", data={"folder_path": str(self.folder), "action": "suggest"}))
        for response in responses:
            self.assertEqual(response.status_code, 200)
            self.assertNotIn(b"Organize Files", response.data)
        response = self.suggest({"report.txt": "Documents"})
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Organize Files", response.data)
        self.assertIn(b"Documents/report.txt", response.data)
        self.assertIn(b"Preview only", response.data)
        self.assertIn(b'All destinations are inside:', response.data)

    def test_initial_selection_and_folder_summary_match_plan(self):
        for name in ("first.txt", "second.pdf", "README"):
            self.make_file(name)
        html = self.suggest({"first.txt": "Documents", "second.pdf": "Documents", "README": "Miscellaneous"}).get_data(as_text=True)
        checkboxes = [item for item in PreviewMarkup(html).inputs if item.get("class") == "preview-file"]
        self.assertEqual({item["value"] for item in checkboxes}, {"first.txt", "second.pdf", "README"})
        self.assertTrue(all("checked" in item for item in checkboxes))
        self.assertIn('id="preview-select-all"', html)
        self.assertIn("3 of 3 files selected", html)
        self.assertIn("Documents/: 2 files; Miscellaneous/: 1 file", html)
        self.assertIn("Miscellaneous/README", html)

    def test_preview_preserves_and_escapes_original_names(self):
        name = "caf\u00e9 & 'notes'.txt"
        self.make_file(name)
        html = self.suggest({name: "Documents"}).get_data(as_text=True)
        self.assertIn("Documents/" + name, unescape(html))
        self.assertIn("&amp;", html)
        item = next(item for item in PreviewMarkup(html).inputs if item.get("class") == "preview-file")
        self.assertEqual(item["value"], name)
        self.assertEqual(item["aria-label"], "Include " + name)

    def test_blocked_preview_keeps_scan_and_valid_categories_visible(self):
        self.make_file("report.txt")
        self.make_file("Documents")
        html = self.suggest({"report.txt": "Documents", "Documents": "Miscellaneous"}).get_data(as_text=True)
        self.assertIn("destination already exists", html)
        self.assertIn("report.txt", html)
        self.assertIn("Suggested category", html)
        self.assertNotIn("Organize Files", html)
        self.assertNotIn("Traceback", html)

    def test_posted_destinations_and_names_are_ignored(self):
        self.make_file("report.txt")
        html = self.suggest({"report.txt": "Documents"}, destination="../outside", files="invented.txt", category="../outside").get_data(as_text=True)
        self.assertIn("Documents/report.txt", html)
        self.assertNotIn("../outside", html)
        self.assertNotIn("invented.txt", html)

    def test_suggestions_and_preview_leave_filesystem_unchanged(self):
        source = self.make_file("report.txt", b"keep me")
        before = (source.read_bytes(), source.stat().st_mtime_ns, self.folder.stat().st_mtime_ns, list(self.folder.iterdir()))
        self.suggest({"report.txt": "Documents"})
        after = (source.read_bytes(), source.stat().st_mtime_ns, self.folder.stat().st_mtime_ns, list(self.folder.iterdir()))
        self.assertEqual(after, before)

    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable for browser selection tests")
    def test_browser_selection_behavior(self):
        result = subprocess.run([shutil.which("node"), "--test", str(Path(__file__).with_name("test_preview.cjs"))], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
