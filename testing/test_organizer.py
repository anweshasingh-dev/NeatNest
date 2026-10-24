from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import app as neatnest
from ollama_client import CATEGORIES
from organization import build_organization_preview
from organizer import OrganizationError, OrganizationStore, capture_plan, organize_selected, _lock_directory
from testing.test_app import TemporaryFolderTestCase
from testing.test_organization import PreviewMarkup


class OrganizerTests(TemporaryFolderTestCase):
    def plan(self, suggestions=None):
        files = neatnest.scan_folder(str(self.folder))
        suggestions = suggestions or {file["name"]: "Documents" for file in files}
        return capture_plan(build_organization_preview(str(self.folder), files, suggestions))

    @unittest.skipUnless(os.name == "nt", "Windows move implementation")
    def test_moves_all_categories_and_preserves_names_contents_and_mtime(self):
        names = ["report.pdf", "Screenshot.png", "movie.mp4", "Recording.m4a", "archive.zip", "script.py", "README"]
        contents = {}
        for index, name in enumerate(names):
            source = self.make_file(name, ("original " + str(index)).encode())
            contents[name] = source.read_bytes(), source.stat().st_mtime_ns
        plan = self.plan(dict(zip(names, CATEGORIES)))
        report = organize_selected(plan, names)
        self.assertEqual(len(report["moved"]), 7)
        self.assertEqual(report["failed"], [])
        for name, category in zip(names, CATEGORIES):
            destination = self.folder / category / name
            self.assertTrue(destination.resolve().is_relative_to(self.folder.resolve()))
            self.assertEqual((destination.read_bytes(), destination.stat().st_mtime_ns), contents[name])
            self.assertFalse((self.folder / name).exists())

    @unittest.skipUnless(os.name == "nt", "Windows move implementation")
    def test_only_selected_files_and_category_folders_are_changed(self):
        selected = self.make_file("caf\u00e9 & notes.txt", b"selected")
        untouched = self.make_file("Recording.m4a", b"untouched")
        before = untouched.read_bytes(), untouched.stat().st_mtime_ns
        plan = self.plan({selected.name: "Documents", untouched.name: "Audio"})
        report = organize_selected(plan, [selected.name])
        self.assertEqual(len(report["moved"]), 1)
        self.assertFalse(selected.exists())
        self.assertEqual((untouched.read_bytes(), untouched.stat().st_mtime_ns), before)
        self.assertFalse((self.folder / "Audio").exists())

    @unittest.skipUnless(os.name == "nt", "Windows move implementation")
    def test_existing_category_folder_is_reused(self):
        self.make_file("report.txt", b"original")
        (self.folder / "Documents").mkdir()
        existing = self.make_file("other.txt", b"keep", directory=self.folder / "Documents")
        report = organize_selected(self.plan(), ["report.txt"])
        self.assertEqual(len(report["moved"]), 1)
        self.assertEqual(existing.read_bytes(), b"keep")

    def test_unsupported_platform_fails_before_writes(self):
        self.make_file("report.txt")
        plan = self.plan()
        with patch("organizer.os.name", "posix"), self.assertRaises(OrganizationError):
            organize_selected(plan, ["report.txt"])
        self.assertFalse((self.folder / "Documents").exists())

    @unittest.skipUnless(os.name == "nt", "Windows move implementation")
    def test_empty_duplicate_unknown_and_traversal_selections_do_nothing(self):
        self.make_file("report.txt")
        plan = self.plan()
        for selected in ([], ["report.txt", "report.txt"], ["invented.txt"], ["../outside.txt"], ["C:\\outside.txt"]):
            with self.subTest(selected=selected), self.assertRaises(OrganizationError):
                organize_selected(plan, selected)
        self.assertEqual([file.name for file in self.folder.iterdir()], ["report.txt"])

    @unittest.skipUnless(os.name == "nt", "Windows move implementation")
    def test_preflight_checks_all_selected_files_before_creating_any_folder(self):
        self.make_file("first.txt", b"first")
        changed = self.make_file("second.txt", b"original")
        plan = self.plan()
        changed.write_bytes(b"changed after preview")
        with self.assertRaises(OrganizationError):
            organize_selected(plan, ["first.txt", "second.txt"])
        self.assertFalse((self.folder / "Documents").exists())
        self.assertTrue((self.folder / "first.txt").exists())

    @unittest.skipUnless(os.name == "nt", "Windows move implementation")
    def test_missing_and_replaced_source_are_rejected(self):
        source = self.make_file("report.txt", b"original")
        plan = self.plan()
        source.unlink()
        with self.assertRaises(OrganizationError):
            organize_selected(plan, ["report.txt"])
        self.make_file("report.txt", b"replacement")
        with self.assertRaises(OrganizationError):
            organize_selected(plan, ["report.txt"])
        self.assertFalse((self.folder / "Documents").exists())

    @unittest.skipUnless(os.name == "nt", "Windows move implementation")
    def test_replaced_root_is_rejected(self):
        self.make_file("report.txt")
        plan = self.plan()
        backup = self.root / "original folder"
        # Both resolved directory targets are explicitly inside this fixture.
        self.assertTrue(self.folder.resolve().is_relative_to(self.root.resolve()))
        self.assertTrue(backup.resolve().is_relative_to(self.root.resolve()))
        self.folder.rename(backup)
        self.folder.mkdir()
        self.make_file("report.txt", b"replacement")
        with self.assertRaises(OrganizationError):
            organize_selected(plan, ["report.txt"])
        self.assertFalse((self.folder / "Documents").exists())
        self.assertTrue((backup / "report.txt").exists())

    @unittest.skipUnless(os.name == "nt", "Windows move implementation")
    def test_conflict_added_after_preview_is_not_overwritten(self):
        self.make_file("report.txt", b"source")
        plan = self.plan()
        (self.folder / "Documents").mkdir()
        target = self.make_file("report.txt", b"existing", directory=self.folder / "Documents")
        with self.assertRaises(OrganizationError):
            organize_selected(plan, ["report.txt"])
        self.assertEqual(target.read_bytes(), b"existing")
        self.assertEqual((self.folder / "report.txt").read_bytes(), b"source")

    @unittest.skipUnless(os.name == "nt", "Windows move implementation")
    def test_final_move_cannot_overwrite_a_racing_destination(self):
        self.make_file("report.txt", b"source")
        plan = self.plan()
        original_rename = os.rename
        def conflict(source, destination):
            Path(destination).write_bytes(b"racing file")
            original_rename(source, destination)
        with patch("organizer.os.rename", side_effect=conflict):
            report = organize_selected(plan, ["report.txt"])
        self.assertEqual(report["moved"], [])
        self.assertEqual(len(report["failed"]), 1)
        self.assertIn("No file was overwritten", report["failed"][0]["reason"])
        self.assertEqual((self.folder / "report.txt").read_bytes(), b"source")
        self.assertEqual((self.folder / "Documents" / "report.txt").read_bytes(), b"racing file")

    @unittest.skipUnless(os.name == "nt", "Windows move implementation")
    def test_partial_failure_preserves_failed_source_and_reports_successes(self):
        self.make_file("first.txt", b"first")
        self.make_file("second.txt", b"second")
        plan = self.plan()
        original_rename = os.rename
        def move(source, destination):
            if Path(source).name == "second.txt":
                raise PermissionError("PRIVATE_DETAIL")
            return original_rename(source, destination)
        with patch("organizer.os.rename", side_effect=move):
            report = organize_selected(plan, ["first.txt", "second.txt"])
        self.assertEqual([row["name"] for row in report["moved"]], ["first.txt"])
        self.assertEqual([row["name"] for row in report["failed"]], ["second.txt"])
        self.assertNotIn("PRIVATE_DETAIL", str(report))
        self.assertEqual((self.folder / "second.txt").read_bytes(), b"second")
        self.assertEqual((self.folder / "Documents" / "first.txt").read_bytes(), b"first")

    @unittest.skipUnless(os.name == "nt", "Windows move implementation")
    def test_unselected_file_changes_do_not_prevent_selected_moves(self):
        self.make_file("first.txt")
        second = self.make_file("second.txt")
        plan = self.plan()
        second.write_bytes(b"unselected change")
        report = organize_selected(plan, ["first.txt"])
        self.assertEqual(len(report["moved"]), 1)
        self.assertEqual(second.read_bytes(), b"unselected change")

    @unittest.skipUnless(os.name == "nt", "Windows junction safety")
    def test_junction_created_after_preview_cannot_redirect_moves(self):
        self.make_file("report.txt", b"source")
        plan = self.plan()
        outside = self.root / "outside"
        outside.mkdir()
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(self.folder / "Documents"), str(outside)], capture_output=True)
        if result.returncode:
            self.skipTest("Creating a test junction is unavailable")
        with self.assertRaises(OrganizationError):
            organize_selected(plan, ["report.txt"])
        self.assertEqual(list(outside.iterdir()), [])
        self.assertTrue((self.folder / "report.txt").exists())

    @unittest.skipUnless(os.name == "nt", "Windows directory locking")
    def test_directory_lock_prevents_replacement_and_releases_afterward(self):
        category = self.folder / "Documents"
        category.mkdir()
        renamed = self.folder / "Renamed"
        with _lock_directory(category):
            with self.assertRaises(OSError):
                category.rename(renamed)
        category.rename(renamed)
        self.assertTrue(renamed.is_dir())


class StoreTests(TemporaryFolderTestCase):
    def setUp(self):
        super().setUp()
        self.make_file("report.txt")
        self.preview = build_organization_preview(str(self.folder), [{"name": "report.txt"}], {"report.txt": "Documents"})
        self.now = 0
        self.store = OrganizationStore(ttl=10, capacity=2, clock=lambda: self.now)

    def test_plan_is_browser_bound_and_single_use(self):
        token = self.store.save_plan(self.preview, "browser1")
        with self.assertRaises(OrganizationError):
            self.store.take_plan(token, "browser2")
        self.assertEqual(self.store.take_plan(token, "browser1")["folder"], self.preview["folder"])
        with self.assertRaises(OrganizationError):
            self.store.take_plan(token, "browser1")

    def test_expired_and_evicted_plans_are_rejected(self):
        token = self.store.save_plan(self.preview, "browser")
        self.now = 10
        with self.assertRaises(OrganizationError):
            self.store.take_plan(token, "browser")
        old = self.store.save_plan(self.preview, "browser")
        self.store.save_plan(self.preview, "browser")
        self.store.save_plan(self.preview, "browser")
        with self.assertRaises(OrganizationError):
            self.store.take_plan(old, "browser")

    def test_concurrent_submissions_can_take_plan_only_once(self):
        token = self.store.save_plan(self.preview, "browser")
        def take():
            try:
                self.store.take_plan(token, "browser")
                return True
            except OrganizationError:
                return False
        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sum(executor.map(lambda _: take(), range(2))), 1)

    def test_results_cannot_be_used_as_plans_or_read_by_another_browser(self):
        token = self.store.save_result({"folder": str(self.folder)}, "browser")
        with self.assertRaises(OrganizationError):
            self.store.take_plan(token, "browser")
        with self.assertRaises(OrganizationError):
            self.store.get_result(token, "another browser")
        self.assertEqual(self.store.get_result(token, "browser")["folder"], str(self.folder))


class OrganizationRouteTests(TemporaryFolderTestCase):
    def setUp(self):
        super().setUp()
        self.client = neatnest.app.test_client()
        store = patch.object(neatnest, "organization_store", OrganizationStore())
        store.start()
        self.addCleanup(store.stop)
        configuration = patch.dict(neatnest.app.config, TESTING=True)
        configuration.start()
        self.addCleanup(configuration.stop)

    def suggestion_token(self, suggestions):
        with patch.object(neatnest, "suggest_organization", return_value=suggestions):
            response = self.client.post("/", data={"folder_path": str(self.folder), "action": "suggest"})
        self.assertEqual(response.status_code, 200)
        tokens = [item["value"] for item in PreviewMarkup(response.get_data(as_text=True)).inputs if item.get("name") == "plan_id"]
        self.assertEqual(len(tokens), 1)
        return tokens[0]

    def test_sorting_action_is_open_and_above_the_file_list_for_long_scans(self):
        suggestions = {}
        for index in range(26):
            name = f"report-{index:02}.txt"
            self.make_file(name)
            suggestions[name] = "Documents"
        with patch.object(neatnest, "suggest_organization", return_value=suggestions):
            response = self.client.post("/", data={"folder_path": str(self.folder), "action": "suggest"})
        html = response.get_data(as_text=True)
        self.assertIn('id="organization-preview" open', html)
        self.assertLess(html.index('id="organize-selected"'), html.index('<table'))
        self.assertLess(html.index('id="organization-preview"'), html.index('Scanned file details'))
        self.assertIn("Refresh Suggestions", html)
        inputs = PreviewMarkup(html).inputs
        self.assertEqual(len([item for item in inputs if item.get("name") == "selected_files"]), 26)

    def test_blocked_plan_reason_is_shown_above_the_file_list(self):
        self.make_file("report.txt")
        self.make_file("Documents")
        with patch.object(neatnest, "suggest_organization", return_value={"report.txt": "Documents", "Documents": "Miscellaneous"}):
            response = self.client.post("/", data={"folder_path": str(self.folder), "action": "suggest"})
        html = response.get_data(as_text=True)
        self.assertLess(html.index("destination already exists"), html.index('<table'))
        self.assertNotIn('id="organize-selected"', html)

    @unittest.skipUnless(os.name == "nt", "Windows move implementation")
    def test_apply_moves_selected_files_ignores_posted_paths_and_redirects_to_receipt(self):
        self.make_file("report.txt", b"source")
        self.make_file("Recording.m4a", b"keep")
        token = self.suggestion_token({"report.txt": "Documents", "Recording.m4a": "Audio"})
        with patch.object(neatnest, "suggest_organization") as ai:
            response = self.client.post("/organize", data={"plan_id": token, "selected_files": ["report.txt"], "folder_path": str(self.root), "destination": "../outside", "category": "Audio"})
            self.assertEqual(response.status_code, 303)
            result = self.client.get(response.headers["Location"])
            ai.assert_not_called()
        self.assertEqual(result.status_code, 200)
        self.assertIn(b"1 of 1 selected files organized", result.data)
        self.assertIn(b"Documents/report.txt", result.data)
        self.assertEqual((self.folder / "Documents" / "report.txt").read_bytes(), b"source")
        self.assertEqual((self.folder / "Recording.m4a").read_bytes(), b"keep")
        with patch.object(neatnest, "organize_selected") as mover:
            self.client.get(response.headers["Location"])
            replay = self.client.post("/organize", data={"plan_id": token, "selected_files": ["report.txt"]}, follow_redirects=True)
            mover.assert_not_called()
        self.assertIn(b"expired or was already used", replay.data)

    def test_get_invalid_missing_and_other_browser_plans_cannot_move_files(self):
        self.make_file("report.txt", b"source")
        token = self.suggestion_token({"report.txt": "Documents"})
        other_client = neatnest.app.test_client()
        with patch.object(neatnest, "organize_selected") as mover:
            self.assertEqual(self.client.get("/organize").status_code, 405)
            for client, data in ((self.client, {}), (self.client, {"plan_id": "forged"}), (other_client, {"plan_id": token, "selected_files": ["report.txt"]})):
                response = client.post("/organize", data=data, follow_redirects=True)
                self.assertIn(b"expired or was already used", response.data)
            mover.assert_not_called()
        self.assertEqual((self.folder / "report.txt").read_bytes(), b"source")

    @unittest.skipUnless(os.name == "nt", "Windows move implementation")
    def test_zero_or_invented_selections_show_error_without_mutation(self):
        self.make_file("report.txt")
        for names in ([], ["../outside.txt"]):
            token = self.suggestion_token({"report.txt": "Documents"})
            response = self.client.post("/organize", data={"plan_id": token, "selected_files": names}, follow_redirects=True)
            self.assertIn(b"No files were moved", response.data)
            self.assertFalse((self.folder / "Documents").exists())

    @unittest.skipUnless(os.name == "nt", "Windows move implementation")
    def test_changed_source_and_conflicts_return_friendly_receipts(self):
        source = self.make_file("report.txt", b"old")
        token = self.suggestion_token({"report.txt": "Documents"})
        source.write_bytes(b"changed")
        response = self.client.post("/organize", data={"plan_id": token, "selected_files": ["report.txt"]}, follow_redirects=True)
        self.assertIn(b"Nothing was moved", response.data)
        self.assertNotIn(b"Traceback", response.data)
        self.assertFalse((self.folder / "Documents").exists())

    @unittest.skipUnless(os.name == "nt", "Windows move implementation")
    def test_full_success_still_shows_results_when_scanned_root_has_no_files(self):
        self.make_file("README", b"notes")
        token = self.suggestion_token({"README": "Miscellaneous"})
        response = self.client.post("/organize", data={"plan_id": token, "selected_files": ["README"]}, follow_redirects=True)
        self.assertIn(b"Organization results", response.data)
        self.assertIn(b"Miscellaneous/README", response.data)
        self.assertIn(b"0 files in this folder", response.data)
        self.assertEqual((self.folder / "Miscellaneous" / "README").read_bytes(), b"notes")

    @unittest.skipUnless(os.name == "nt", "Windows move implementation")
    def test_receipt_is_not_visible_to_another_browser(self):
        self.make_file("report.txt")
        token = self.suggestion_token({"report.txt": "Documents"})
        response = self.client.post("/organize", data={"plan_id": token, "selected_files": ["report.txt"]})
        other = neatnest.app.test_client().get(response.headers["Location"])
        self.assertNotIn(str(self.folder), other.get_data(as_text=True))
        self.assertNotIn(b"Documents/report.txt", other.data)


if __name__ == "__main__":
    unittest.main()
