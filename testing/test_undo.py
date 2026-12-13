from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import app as neatnest
from journal import JournalError, OperationJournal
from organization import build_organization_preview
from organizer import (OrganizationError, OrganizationStore, _directory_identity,
                       capture_plan, organize_selected, undo_organization)
from testing.test_app import TemporaryFolderTestCase
from testing.test_organization import PreviewMarkup


class JournalFixture(TemporaryFolderTestCase):
    def setUp(self):
        super().setUp()
        self.journal = neatnest.operation_journal
        self.owner = 'test-browser'

    def begin(self, names=('report.txt',), selected=None):
        for name in names:
            self.make_file(name, ('original ' + name).encode())
        files = neatnest.scan_folder(str(self.folder))
        preview = build_organization_preview(str(self.folder), files, {row['name']: 'Documents' for row in files})
        self.plan = capture_plan(preview)
        self.token = self.journal.begin(self.plan, list(selected or names), self.owner)
        return self.token

    def organize(self, names=('report.txt',), selected=None):
        token = self.begin(names, selected)
        organize_selected(self.plan, list(selected or names), self.journal, token)
        self.journal.finish(token)
        return token

    def undo(self):
        undo_organization(self.journal.claim_undo(self.token, self.owner), self.journal)
        return self.journal.get_result(self.token, self.owner)


class JournalTests(JournalFixture):
    def test_receipts_and_session_secret_survive_reopening(self):
        token = self.begin()
        secret = self.journal.session_secret()
        reopened = OperationJournal(self.journal.path)
        self.assertEqual(reopened.session_secret(), secret)
        result = reopened.get_result(token, self.owner)
        self.assertEqual(result['folder'], str(self.folder.resolve()))
        self.assertTrue(result['interrupted'])
        self.assertTrue(result['can_undo'])
        self.assertEqual(len(reopened.recent(self.owner)), 1)

    def test_owner_is_required_for_receipts_history_and_undo(self):
        token = self.begin()
        self.journal.finish(token)
        for owner in (None, '', 'another-browser'):
            with self.assertRaises(JournalError):
                self.journal.get_result(token, owner)
            with self.assertRaises(JournalError):
                self.journal.claim_undo(token, owner)
            self.assertEqual(self.journal.recent(owner), [])

    def test_completed_files_can_finalize_an_interrupted_undo(self):
        token = self.begin()
        self.journal.checkpoint(token, 'report.txt', 'moved')
        self.journal.finish(token)
        self.journal.claim_undo(token, self.owner)
        self.journal.checkpoint(token, 'report.txt', 'restored')
        reopened = OperationJournal(self.journal.path)
        reopened.claim_undo(token, self.owner)
        reopened.finish_undo(token)
        self.assertEqual(reopened.get_result(token, self.owner)['state'], 'undone')

    def test_unknown_receipt_cannot_be_claimed(self):
        with self.assertRaises(JournalError):
            self.journal.claim_undo('forged', self.owner)

    def test_active_sort_cannot_be_undone(self):
        token = self.begin()
        with self.assertRaises(JournalError):
            self.journal.claim_undo(token, self.owner)

    def test_concurrent_claims_and_completed_undo_are_single_use(self):
        token = self.begin()
        self.journal.checkpoint(token, 'report.txt', 'moved')
        self.journal.finish(token)
        def claim(_):
            try:
                self.journal.claim_undo(token, self.owner)
                return True
            except JournalError:
                return False
        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sum(executor.map(claim, range(2))), 1)
        self.journal.finish_undo(token)
        with self.assertRaises(JournalError):
            self.journal.claim_undo(token, self.owner)
        self.assertFalse(self.journal.get_result(token, self.owner)['can_undo'])

    def test_invalid_selections_do_not_create_records(self):
        self.begin()
        for selection in ([], ['unknown'], ['../report.txt'], ['report.txt', 'report.txt']):
            with self.assertRaises(JournalError):
                self.journal.begin(self.plan, selection, self.owner)
        self.assertEqual(len(self.journal.recent(self.owner)), 1)

    def test_preflight_error_is_recorded_without_offering_undo(self):
        token = self.begin()
        self.journal.finish(token, 'Nothing was moved.')
        result = self.journal.get_result(token, self.owner)
        self.assertEqual(len(result['failed']), 1)
        self.assertFalse(result['can_undo'])


@unittest.skipUnless(os.name == 'nt', 'Windows file moves')
class UndoTests(JournalFixture):
    def test_restores_selected_files_and_preserves_contents_and_metadata(self):
        self.organize(('report.txt', 'keep.txt'), selected=['report.txt'])
        source = self.folder / 'Documents' / 'report.txt'
        before = source.read_bytes(), source.stat().st_mtime_ns
        result = self.undo()
        restored = self.folder / 'report.txt'
        self.assertEqual((restored.read_bytes(), restored.stat().st_mtime_ns), before)
        self.assertFalse(source.exists())
        self.assertTrue((self.folder / 'keep.txt').exists())
        self.assertTrue((self.folder / 'Documents').is_dir())
        self.assertEqual([row['name'] for row in result['restored']], ['report.txt'])
        self.assertEqual(result['undo_failed'], [])

    def test_original_path_conflict_is_preserved_while_other_files_restore(self):
        self.organize(('first.txt', 'second.txt'))
        conflict = self.make_file('first.txt', b'new original')
        result = self.undo()
        self.assertEqual(conflict.read_bytes(), b'new original')
        self.assertTrue((self.folder / 'Documents' / 'first.txt').exists())
        self.assertTrue((self.folder / 'second.txt').exists())
        self.assertEqual(len(result['restored']), 1)
        self.assertEqual(len(result['undo_failed']), 1)
        self.assertFalse(result['can_undo'])

    def test_changed_and_replaced_files_are_skipped(self):
        self.organize(('changed.txt', 'replaced.txt', 'untouched.txt'))
        changed = self.folder / 'Documents' / 'changed.txt'
        changed.write_bytes(b'edited after organization')
        replaced = self.folder / 'Documents' / 'replaced.txt'
        replaced.rename(replaced.with_suffix('.backup'))
        replaced.write_bytes(b'replacement')
        result = self.undo()
        self.assertEqual(len(result['undo_failed']), 2)
        self.assertEqual([row['name'] for row in result['restored']], ['untouched.txt'])
        self.assertEqual(changed.read_bytes(), b'edited after organization')
        self.assertEqual(replaced.read_bytes(), b'replacement')

    def test_missing_and_locked_files_do_not_stop_other_restores(self):
        self.organize(('missing.txt', 'locked.txt', 'safe.txt'))
        (self.folder / 'Documents' / 'missing.txt').unlink()
        rename = os.rename
        def move(source, destination):
            if Path(source).name == 'locked.txt':
                raise PermissionError('PRIVATE_DETAIL')
            return rename(source, destination)
        with patch('organizer.os.rename', side_effect=move):
            result = self.undo()
        self.assertEqual(len(result['restored']), 1)
        self.assertEqual(len(result['undo_failed']), 2)
        self.assertNotIn('PRIVATE_DETAIL', str(result))

    def test_replaced_root_is_rejected(self):
        self.organize()
        backup = self.root / 'original-folder'
        self.folder.rename(backup)
        self.folder.mkdir()
        result = self.undo()
        self.assertEqual(len(result['undo_failed']), 1)
        self.assertEqual(list(self.folder.iterdir()), [])
        self.assertTrue((backup / 'Documents' / 'report.txt').exists())

    def test_replaced_category_is_rejected(self):
        self.organize()
        category = self.folder / 'Documents'
        backup = self.folder / 'Saved'
        category.rename(backup)
        category.mkdir()
        (backup / 'report.txt').rename(category / 'report.txt')
        result = self.undo()
        self.assertEqual(len(result['undo_failed']), 1)
        self.assertFalse((self.folder / 'report.txt').exists())

    def test_category_junction_cannot_redirect_undo(self):
        self.organize()
        category = self.folder / 'Documents'
        outside = self.root / 'outside'
        category.rename(outside)
        linked = subprocess.run(['cmd', '/c', 'mklink', '/J', str(category), str(outside)], capture_output=True)
        if linked.returncode:
            self.skipTest('Creating a test junction is unavailable')
        result = self.undo()
        self.assertEqual(len(result['undo_failed']), 1)
        self.assertTrue((outside / 'report.txt').exists())
        self.assertFalse((self.folder / 'report.txt').exists())

    def test_conflict_created_at_final_rename_is_not_overwritten(self):
        self.organize()
        rename = os.rename
        def move(source, destination):
            Path(destination).write_bytes(b'racing file')
            return rename(source, destination)
        with patch('organizer.os.rename', side_effect=move):
            result = self.undo()
        self.assertEqual((self.folder / 'report.txt').read_bytes(), b'racing file')
        self.assertTrue((self.folder / 'Documents' / 'report.txt').exists())
        self.assertEqual(len(result['undo_failed']), 1)

    def test_only_successful_forward_moves_are_restored(self):
        token = self.begin(('first.txt', 'second.txt'))
        rename = os.rename
        def move(source, destination):
            if Path(source).name == 'second.txt':
                raise PermissionError('locked')
            return rename(source, destination)
        with patch('organizer.os.rename', side_effect=move):
            organize_selected(self.plan, ['first.txt', 'second.txt'], self.journal, token)
        self.journal.finish(token)
        result = self.undo()
        self.assertEqual([row['name'] for row in result['restored']], ['first.txt'])
        self.assertEqual([row['name'] for row in result['failed']], ['second.txt'])
        self.assertTrue((self.folder / 'second.txt').exists())

    def test_unconfirmed_moves_are_not_reported_as_completed_on_failed_recovery(self):
        self.begin()
        (self.folder / 'report.txt').write_bytes(b'changed before sorting')
        self.journal = OperationJournal(self.journal.path)
        result = self.undo()
        self.assertEqual(result['moved'], [])
        self.assertEqual(len(result['undo_failed']), 1)
        self.assertEqual((self.folder / 'report.txt').read_bytes(), b'changed before sorting')

    def test_all_categories_and_unicode_names_can_be_restored(self):
        names = ['caf\u00e9.txt', 'photo.png', 'movie.mp4', 'sound.m4a', 'bundle.zip', 'script.py', 'README']
        from ollama_client import CATEGORIES
        for name in names:
            self.make_file(name, name.encode())
        preview = build_organization_preview(str(self.folder), neatnest.scan_folder(str(self.folder)), dict(zip(names, CATEGORIES)))
        plan = capture_plan(preview)
        self.token = self.journal.begin(plan, names, self.owner)
        organize_selected(plan, names, self.journal, self.token)
        self.journal.finish(self.token)
        result = self.undo()
        self.assertEqual(len(result['restored']), 7)
        for name in names:
            self.assertEqual((self.folder / name).read_bytes(), name.encode())

    def test_changed_file_during_journal_checkpoint_is_not_restored(self):
        self.organize()
        checkpoint = self.journal.checkpoint
        def save(token, name, state=None, reason=None, **metadata):
            checkpoint(token, name, state, reason, **metadata)
            if state == 'restore_pending':
                (self.folder / 'Documents' / name).write_bytes(b'changed during undo')
        with patch.object(self.journal, 'checkpoint', side_effect=save):
            result = self.undo()
        self.assertEqual(len(result['undo_failed']), 1)
        self.assertFalse((self.folder / 'report.txt').exists())

    def test_write_ahead_failure_prevents_move(self):
        token = self.begin()
        with patch.object(self.journal, 'checkpoint', side_effect=JournalError('journal unavailable')):
            with self.assertRaises(JournalError):
                organize_selected(self.plan, ['report.txt'], self.journal, token)
        self.assertTrue((self.folder / 'report.txt').exists())

    def test_interrupted_forward_move_can_be_recovered(self):
        token = self.begin(('moved.txt', 'pending.txt'))
        category = self.folder / 'Documents'
        category.mkdir()
        self.journal.checkpoint(token, 'moved.txt', category_identity=_directory_identity(category))
        (self.folder / 'moved.txt').rename(category / 'moved.txt')
        self.journal = OperationJournal(self.journal.path)
        result = self.undo()
        self.assertEqual([row['name'] for row in result['restored']], ['moved.txt'])
        self.assertEqual([row['name'] for row in result['failed']], ['pending.txt'])
        self.assertTrue((self.folder / 'pending.txt').exists())

    def test_interrupted_undo_does_not_restore_a_file_twice(self):
        token = self.organize(('first.txt', 'second.txt'))
        self.journal.claim_undo(token, self.owner)
        self.journal.checkpoint(token, 'first.txt', 'restore_pending')
        (self.folder / 'Documents' / 'first.txt').rename(self.folder / 'first.txt')
        self.journal = OperationJournal(self.journal.path)
        result = self.undo()
        self.assertEqual(len(result['restored']), 2)
        self.assertEqual(result['undo_failed'], [])
        with self.assertRaises(JournalError):
            self.journal.claim_undo(token, self.owner)


class UndoRouteTests(TemporaryFolderTestCase):
    def setUp(self):
        super().setUp()
        self.client = neatnest.app.test_client()
        store = patch.object(neatnest, 'organization_store', OrganizationStore())
        store.start()
        self.addCleanup(store.stop)

    def suggest(self):
        self.make_file('report.txt', b'original')
        with patch.object(neatnest, 'suggest_organization', return_value={'report.txt': 'Documents'}):
            response = self.client.post('/', data={'folder_path': str(self.folder), 'action': 'suggest'})
        return next(row['value'] for row in PreviewMarkup(response.get_data(as_text=True)).inputs if row.get('name') == 'plan_id')

    def test_journal_failure_prevents_any_move(self):
        token = self.suggest()
        with patch.object(neatnest.operation_journal, 'begin', side_effect=JournalError('Journal unavailable')):
            with patch.object(neatnest, 'organize_selected') as mover:
                response = self.client.post('/organize', data={'plan_id': token, 'selected_files': ['report.txt']}, follow_redirects=True)
                mover.assert_not_called()
        self.assertIn(b'Journal unavailable', response.data)
        self.assertTrue((self.folder / 'report.txt').exists())

    def test_invalid_undo_and_get_do_not_touch_files(self):
        self.assertEqual(self.client.get('/organization/forged/undo').status_code, 405)
        with patch.object(neatnest, 'undo_organization') as mover:
            self.client.post('/organization/forged/undo', follow_redirects=True)
            mover.assert_not_called()

    @unittest.skipUnless(os.name == 'nt', 'Windows file moves')
    def test_receipt_undo_history_and_session_survive_restart(self):
        neatnest.app.secret_key = None
        token = self.suggest()
        response = self.client.post('/organize', data={'plan_id': token, 'selected_files': ['report.txt']})
        receipt_url = response.headers['Location']
        undo_url = receipt_url.split('#')[0] + '/undo'
        result = self.client.get(receipt_url)
        self.assertIn(b'Undo organization', result.data)
        neatnest.operation_journal = OperationJournal(neatnest.operation_journal.path)
        neatnest.organization_store = OrganizationStore()
        neatnest.app.secret_key = None
        self.assertIn(b'Undo organization', self.client.get(receipt_url).data)
        self.assertIn(receipt_url.split('#')[0].encode(), self.client.get('/').data)
        with patch.object(neatnest, 'suggest_organization') as ai:
            response = self.client.post(undo_url, data={'folder_path': str(self.root), 'destination': '../outside'}, follow_redirects=True)
            ai.assert_not_called()
        self.assertIn(b'1 file restored', response.data)
        self.assertNotIn(b'>Undo organization</span>', response.data)
        self.assertEqual((self.folder / 'report.txt').read_bytes(), b'original')
        with patch.object(neatnest, 'undo_organization') as mover:
            replay = self.client.post(undo_url, follow_redirects=True)
            mover.assert_not_called()
        self.assertIn(b'already attempted', replay.data)
        self.assertEqual((self.folder / 'report.txt').read_bytes(), b'original')

    @unittest.skipUnless(os.name == 'nt', 'Windows file moves')
    def test_other_browser_cannot_see_or_undo_receipt(self):
        token = self.suggest()
        response = self.client.post('/organize', data={'plan_id': token, 'selected_files': ['report.txt']})
        url = response.headers['Location'].split('#')[0]
        other = neatnest.app.test_client()
        with patch.object(neatnest, 'undo_organization') as mover:
            result = other.post(url + '/undo', follow_redirects=True)
            mover.assert_not_called()
        self.assertNotIn(str(self.folder).encode(), result.data)
        self.assertNotIn(b'Documents/report.txt', result.data)
        self.assertNotIn(str(self.folder).encode(), other.get('/').data)
        self.assertTrue((self.folder / 'Documents' / 'report.txt').exists())


if __name__ == '__main__':
    unittest.main()
