import hashlib
from html import escape
import io
import os
from pathlib import Path
import stat
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

import app as neatnest
from journal import OperationJournal


class TemporaryFolderTestCase(unittest.TestCase):
    def setUp(self):
        # Keep every fixture inside the project and remove it even on failure.
        temporary = tempfile.TemporaryDirectory(
            prefix=".neatnest-test-", dir=Path(__file__).resolve().parent
        )
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        journal = patch.object(neatnest, "operation_journal", OperationJournal(self.root / "data" / "operations.sqlite3"))
        journal.start()
        self.addCleanup(journal.stop)
        configuration = patch.dict(neatnest.app.config, SECRET_KEY="neatnest-test-session-key", TESTING=True)
        configuration.start()
        self.addCleanup(configuration.stop)
        self.folder = self.root / "selected folder"
        self.folder.mkdir()

    def make_file(self, name, content=b"", directory=None):
        path = (self.folder if directory is None else directory) / name
        path.write_bytes(content)
        return path

    def fake_entries(self, *entries):
        context = MagicMock()
        context.__enter__.return_value = iter(entries)
        return patch.object(neatnest.os, "scandir", return_value=context)


class ScannerTests(TemporaryFolderTestCase):
    def test_file_names_extensions_and_sizes(self):
        expected = {
            "a report.txt": (".txt", "1.5 KiB", b"a" * 1536),
            "archive.backup.tar.gz": (".gz", "1.0 KiB", b"b" * 1024),
            "README": ("No extension", "0 B", b""),
            ".settings": ("No extension", "1 B", b"c"),
            "caf\u00e9 \u6587\u4ef6 & (final) [1]; 'notes'.TXT": (".TXT", "17 B", b"d" * 17),
        }
        for name, (_, _, content) in expected.items():
            self.make_file(name, content)
        files = neatnest.scan_folder(str(self.folder))
        self.assertEqual([file["name"] for file in files], sorted(expected, key=str.casefold))
        self.assertEqual(
            {file["name"]: (file["extension"], file["size"]) for file in files},
            {name: (extension, size) for name, (extension, size, _) in expected.items()},
        )

    def test_empty_directory(self):
        self.assertEqual(neatnest.scan_folder(str(self.folder)), [])

    def test_directory_containing_only_subdirectories(self):
        (self.folder / "child").mkdir()
        self.assertEqual(neatnest.scan_folder(str(self.folder)), [])

    def test_scan_is_non_recursive(self):
        self.make_file("visible.txt", b"top level")
        nested = self.folder / "nested"
        nested.mkdir()
        self.make_file("hidden.txt", b"nested", directory=nested)
        with patch.object(neatnest.os, "scandir", wraps=os.scandir) as scanner:
            files = neatnest.scan_folder(str(self.folder))
        self.assertEqual([file["name"] for file in files], ["visible.txt"])
        self.assertEqual(scanner.call_count, 1)

    def test_missing_path_and_regular_file_are_rejected(self):
        regular_file = self.make_file("file.txt")
        for path, expected in ((self.root / "missing", FileNotFoundError), (regular_file, NotADirectoryError)):
            with self.subTest(path=path), self.assertRaises(expected):
                neatnest.scan_folder(str(path))

    def test_scan_does_not_read_contents_or_modify_files(self):
        self.make_file("original.txt", b"unchanged")
        nested = self.folder / "nested"
        nested.mkdir()
        self.make_file("nested.txt", b"also unchanged", directory=nested)

        def snapshot():
            return {
                path.relative_to(self.folder).as_posix(): (
                    path.stat().st_mode,
                    path.stat().st_size,
                    path.stat().st_mtime_ns,
                    hashlib.sha256(path.read_bytes()).digest() if path.is_file() else None,
                )
                for path in [self.folder, *self.folder.rglob("*")]
            }

        before = snapshot()
        with patch("builtins.open", side_effect=AssertionError("Scanner opened a file")), patch.object(
            io, "open", side_effect=AssertionError("Scanner opened file contents")
        ):
            neatnest.scan_folder(str(self.folder))
        self.assertEqual(snapshot(), before)

    def test_entry_links_and_special_files_are_skipped_without_following(self):
        entries = [
            SimpleNamespace(name=name, stat=Mock(return_value=SimpleNamespace(st_mode=mode)))
            for name, mode in (("linked-file", stat.S_IFLNK), ("directory", stat.S_IFDIR), ("pipe", stat.S_IFIFO))
        ]
        with self.fake_entries(*entries):
            self.assertEqual(neatnest.scan_folder(str(self.folder)), [])
        for entry in entries:
            entry.stat.assert_called_once_with(follow_symlinks=False)

    def test_selected_directory_link_is_rejected(self):
        metadata = SimpleNamespace(st_mode=stat.S_IFLNK)
        with patch.object(neatnest.os, "stat", return_value=metadata), self.assertRaises(ValueError):
            neatnest.scan_folder(str(self.folder))

    def test_selected_junction_is_rejected(self):
        tag = 0xA0000003
        metadata = SimpleNamespace(st_mode=stat.S_IFDIR, st_reparse_tag=tag)
        with patch.object(stat, "IO_REPARSE_TAG_MOUNT_POINT", tag, create=True), patch.object(
            neatnest.os, "stat", return_value=metadata
        ), self.assertRaises(ValueError):
            neatnest.scan_folder(str(self.folder))

    def test_real_symlinks_are_not_followed(self):
        target = self.root / "target"
        target.mkdir()
        self.make_file("outside.txt", b"outside", directory=target)
        try:
            os.symlink(target, self.folder / "directory-link", target_is_directory=True)
            os.symlink(target / "outside.txt", self.folder / "file-link.txt")
            os.symlink(target / "missing.txt", self.folder / "broken-link.txt")
        except (OSError, NotImplementedError):
            self.skipTest("Creating symbolic links requires OS support and permission")
        self.assertEqual(neatnest.scan_folder(str(self.folder)), [])
        for suffix in ("", os.sep, os.sep + "."):
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                neatnest.scan_folder(str(self.folder / "directory-link") + suffix)

    @unittest.skipUnless(os.name == "nt", "Windows junction regression")
    def test_real_windows_junction_and_trailing_separators(self):
        target = self.root / "target"
        target.mkdir()
        self.make_file("outside.txt", b"outside", directory=target)
        junction = self.folder / "junction"
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junction), str(target)],
            capture_output=True,
        )
        if result.returncode:
            self.skipTest("Creating a test junction is unavailable")
        self.assertEqual(neatnest.scan_folder(str(self.folder)), [])
        for suffix in ("", os.sep, os.sep + "."):
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                neatnest.scan_folder(str(junction) + suffix)

    def test_entry_metadata_errors_propagate_for_friendly_route_handling(self):
        for error_type in (FileNotFoundError, PermissionError, OSError):
            entry = SimpleNamespace(name="changed.txt", stat=Mock(side_effect=error_type("private detail")))
            with self.subTest(error=error_type), self.fake_entries(entry), self.assertRaises(error_type):
                neatnest.scan_folder(str(self.folder))


class FileSizeTests(unittest.TestCase):
    def test_binary_size_boundaries(self):
        for size, expected in (
            (0, "0 B"), (1, "1 B"), (1023, "1023 B"), (1024, "1.0 KiB"),
            (1536, "1.5 KiB"), (1024 ** 2, "1.0 MiB"), (1024 ** 3, "1.0 GiB"),
        ):
            with self.subTest(size=size):
                self.assertEqual(neatnest.format_file_size(size), expected)


class RouteTests(TemporaryFolderTestCase):
    def setUp(self):
        super().setUp()
        configuration = patch.dict(neatnest.app.config, TESTING=True)
        configuration.start()
        self.addCleanup(configuration.stop)
        self.client = neatnest.app.test_client()

    def post_path(self, path):
        return self.client.post("/", data={"folder_path": str(path)})

    def assert_friendly_error(self, response, message):
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn(message, html)
        self.assertIn('role="alert"', html)
        self.assertIn('aria-invalid="true"', html)
        self.assertNotIn("Traceback", html)
        self.assertNotIn("PRIVATE_SERVER_DETAIL", html)
        self.assertNotIn('class="file-table"', html)

    def test_homepage_and_get_query_do_not_scan(self):
        with patch.object(neatnest, "scan_folder") as scanner:
            for url in ("/", "/?folder_path=do-not-scan"):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertIn(b"No files scanned yet", response.data)
                self.assertIn(b'Your local file organizer', response.data)
                self.assertIn(b'method="post"', response.data)
            scanner.assert_not_called()

    def test_successful_post_retains_path_and_shows_real_results(self):
        self.make_file("report.txt", b"a" * 1536)
        response = self.post_path(self.folder)
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("report.txt", html)
        self.assertIn(".txt", html)
        self.assertIn("1.5 KiB", html)
        self.assertIn("1 file in this folder", html)
        self.assertIn(f'value="{escape(str(self.folder), quote=True)}"', html)
        self.assertNotIn('role="alert"', html)

    def test_empty_and_only_subdirectory_empty_states(self):
        for with_child in (False, True):
            if with_child:
                (self.folder / "child").mkdir()
            with self.subTest(with_child=with_child):
                response = self.post_path(self.folder)
                self.assertEqual(response.status_code, 200)
                self.assertIn(b"No regular files found", response.data)
                self.assertIn(b"0 files in this folder", response.data)

    def test_empty_and_whitespace_input_never_scans(self):
        with patch.object(neatnest, "scan_folder") as scanner:
            for data in ({}, {"folder_path": ""}, {"folder_path": " \t\r\n "}):
                with self.subTest(data=data):
                    self.assert_friendly_error(self.client.post("/", data=data), "Enter a folder path to scan.")
            scanner.assert_not_called()

    def test_missing_path_and_file_path_have_clear_errors(self):
        regular_file = self.make_file("not-a-folder.txt")
        for path, message in ((self.root / "missing", "could not be found"), (regular_file, "does not point to a folder")):
            with self.subTest(path=path):
                response = self.post_path(path)
                self.assert_friendly_error(response, message)
                self.assertIn(f'value="{escape(str(path), quote=True)}"', response.get_data(as_text=True))

    def test_malformed_path_is_friendly(self):
        self.assert_friendly_error(self.post_path("bad\0path"), "Enter a valid folder path")

    def test_permission_and_directory_read_errors_do_not_leak_details(self):
        for error_type, message in ((PermissionError, "Access denied"), (OSError, "This folder could not be read")):
            with self.subTest(error=error_type), patch.object(
                neatnest.os, "scandir", side_effect=error_type("PRIVATE_SERVER_DETAIL")
            ):
                self.assert_friendly_error(self.post_path(self.folder), message)

    def test_files_disappearing_or_becoming_inaccessible_do_not_show_partial_results(self):
        for error_type, message in (
            (FileNotFoundError, "could not be found"),
            (PermissionError, "Access denied"),
            (OSError, "This folder could not be read"),
        ):
            readable = SimpleNamespace(name="partial.txt", stat=Mock(return_value=SimpleNamespace(st_mode=stat.S_IFREG, st_size=1)))
            changed = SimpleNamespace(name="changed.txt", stat=Mock(side_effect=error_type("PRIVATE_SERVER_DETAIL")))
            with self.subTest(error=error_type), self.fake_entries(readable, changed):
                response = self.post_path(self.folder)
                self.assert_friendly_error(response, message)
                self.assertNotIn(b"partial.txt", response.data)

    def test_entry_iteration_errors_are_friendly(self):
        def interrupted_entries():
            raise OSError("PRIVATE_SERVER_DETAIL")
            yield
        context = MagicMock()
        context.__enter__.return_value = interrupted_entries()
        with patch.object(neatnest.os, "scandir", return_value=context):
            self.assert_friendly_error(self.post_path(self.folder), "This folder could not be read")

    def test_unusual_real_filename_is_rendered_safely(self):
        name = "caf\u00e9 \u6587\u4ef6 & (draft) [2]; notes.txt"
        self.make_file(name, b"data")
        response = self.post_path(self.folder)
        self.assertEqual(response.status_code, 200)
        self.assertIn(escape(name), response.get_data(as_text=True))

    def test_html_in_path_and_filename_is_escaped(self):
        # Windows cannot store angle brackets in filenames; mock only that metadata.
        payload = '\"><script>alert(1)</script>&'
        files = [{"name": payload, "extension": ".txt", "size": "1 B"}]
        with patch.object(neatnest, "scan_folder", return_value=files):
            response = self.post_path(payload)
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("<script>", html)
        self.assertNotIn(payload, html)
        self.assertIn('value="&', html)

    def test_stylesheet_is_served(self):
        response = self.client.get("/static/css/main.css")
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "text/css")
        self.assertIn(b".file-table", response.data)


class SuggestionRouteTests(TemporaryFolderTestCase):
    def setUp(self):
        super().setUp()
        configuration = patch.dict(neatnest.app.config, TESTING=True)
        configuration.start()
        self.addCleanup(configuration.stop)
        environment = patch.dict(os.environ, {
            "NEATNEST_OLLAMA_URL": "http://127.0.0.1:11434",
            "NEATNEST_OLLAMA_MODEL": "qwen2.5:3b",
        })
        environment.start()
        self.addCleanup(environment.stop)
        self.client = neatnest.app.test_client()

    def suggest(self, path=None):
        return self.client.post("/", data={"folder_path": str(self.folder if path is None else path), "action": "suggest"})

    def test_plain_scan_never_contacts_ollama_and_offers_separate_action(self):
        self.make_file("report.txt", b"text")
        with patch.object(neatnest, "suggest_organization") as ai:
            response = self.client.post("/", data={"folder_path": str(self.folder)})
            ai.assert_not_called()
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Suggest Organization", response.data)
        self.assertNotIn(b'<th scope="col">Suggested category</th>', response.data)

    def test_suggestions_are_displayed_beside_scanned_files(self):
        file = self.make_file("report.txt", b"unchanged")
        before = (file.read_bytes(), file.stat().st_mtime_ns)
        with patch.object(neatnest, "suggest_organization", return_value={"report.txt": "Documents"}) as ai:
            response = self.suggest()
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Suggested category", response.data)
        self.assertIn(b"Documents", response.data)
        self.assertEqual(ai.call_args.args[0], [{"name": "report.txt", "extension": ".txt", "size": "9 B"}])
        self.assertIn(f'value="{escape(str(self.folder), quote=True)}"', response.get_data(as_text=True))
        self.assertEqual((file.read_bytes(), file.stat().st_mtime_ns), before)

    def test_empty_or_invalid_folder_never_calls_ai(self):
        with patch.object(neatnest, "suggest_organization") as ai:
            for path in (self.folder, self.root / "missing", "   "):
                with self.subTest(path=path):
                    response = self.suggest(path)
                    self.assertEqual(response.status_code, 200)
            ai.assert_not_called()

    def test_suggestion_request_rescans_instead_of_trusting_posted_file_metadata(self):
        self.make_file("first.txt")
        self.client.post("/", data={"folder_path": str(self.folder)})
        self.make_file("second.txt")
        with patch.object(neatnest, "suggest_organization", return_value={"first.txt": "Documents", "second.txt": "Documents"}) as ai:
            response = self.client.post("/", data={"folder_path": str(self.folder), "action": "suggest", "files": "invented.txt"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([file["name"] for file in ai.call_args.args[0]], ["first.txt", "second.txt"])
        self.assertNotIn(b"invented.txt", response.data)

    def test_ollama_unavailable_preserves_scan_and_plain_scanning(self):
        from urllib.error import URLError
        self.make_file("report.txt", b"text")
        with patch("ollama_client.build_opener") as builder:
            builder.return_value.open.side_effect = URLError("PRIVATE_SERVER_DETAIL")
            response = self.suggest()
            calls = builder.return_value.open.call_count
            plain_scan = self.client.post("/", data={"folder_path": str(self.folder)})
            self.assertEqual(builder.return_value.open.call_count, calls)
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Could not reach local Ollama", html)
        self.assertIn('role="alert"', html)
        self.assertIn('class="file-table"', html)
        self.assertIn("report.txt", html)
        self.assertNotIn("PRIVATE_SERVER_DETAIL", html)
        self.assertNotIn('aria-invalid="true"', html)
        self.assertEqual(plain_scan.status_code, 200)
        self.assertNotIn(b'role="alert"', plain_scan.data)

    def test_invalid_model_output_is_rejected_without_losing_files(self):
        self.make_file("report.txt")
        invalid = {"done": True, "message": {"content": '{"suggestions":[{"filename":"invented.txt","category":"Documents"}]}'}}
        with patch("ollama_client._request_json", side_effect=[{"model_info": {"general.architecture": "qwen2"}}, invalid]):
            response = self.suggest()
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Ollama returned invalid suggestions", response.data)
        self.assertIn(b"report.txt", response.data)
        self.assertNotIn(b"invented.txt", response.data)
        self.assertIn(b'class="file-table"', response.data)
        self.assertNotIn(b'<th scope="col">Suggested category</th>', response.data)

if __name__ == "__main__":
    unittest.main()
