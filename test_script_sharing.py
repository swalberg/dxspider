import json
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from tkinter import ttk
from unittest.mock import patch

from dxspider import App, ScriptImport, Settings
from library import defaults, export_scripts, read_scripts, save


class ScriptFileTests(unittest.TestCase):
    def test_round_trip_and_starter_format(self):
        scripts = {'CQ "test" — CW': '\nset/seeme\n\nacc/spot 0 call $OPERATOR\n', 'Empty': ''}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'scripts.json'
            export_scripts(scripts, path)
            self.assertEqual(read_scripts(path), scripts)
            self.assertEqual(set(json.loads(path.read_text(encoding='utf-8'))),
                             {'format', 'version', 'scripts'})
            export_scripts({}, path)
            self.assertEqual(read_scripts(path), {})
        self.assertEqual(read_scripts(Path(__file__).with_name('samplescripts.json')),
                         defaults()['scripts'])

    def test_export_can_replace_release_starters_without_rewriting_commands(self):
        scripts = {'Custom': 'unset/seeme\n\nacc/spot 0 call N3RTW\n', 'Blank': ''}
        with tempfile.TemporaryDirectory() as folder:
            export_scripts(scripts, Path(folder) / 'samplescripts.json')
            with patch('library.__file__', str(Path(folder) / 'library.py')):
                self.assertEqual(defaults()['scripts'], scripts)

    def test_invalid_files(self):
        valid = dict(format='dxspider-scripts', version=1, scripts={'Good': 'set/seeme'})
        invalid = [[], {}, {**valid, 'version': 2}, {**valid, 'version': True},
                   {**valid, 'scripts': []}, {**valid, 'scripts': {' ': 'text'}},
                   {**valid, 'scripts': {'Good': 'text', 'Bad': 12}}]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'scripts.json'
            for data in invalid:
                with self.subTest(data=data):
                    path.write_text(json.dumps(data), encoding='utf-8')
                    with self.assertRaises(ValueError):
                        read_scripts(path)
            path.write_text('not JSON', encoding='utf-8')
            with self.assertRaises(ValueError):
                read_scripts(path)
            path.write_text(json.dumps(valid), encoding='utf-8-sig')
            self.assertEqual(read_scripts(path), valid['scripts'])


class ScriptSharingTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f'Tk display unavailable: {exc}')
        self.addCleanup(self.root.destroy)
        self.root.withdraw()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'settings.json'
        config = {**defaults(), 'scripts': {'Existing': 'old', 'Keep': 'untouched'}}
        save(config, self.path)
        self.app = App(self.root, config, self.path)
        self.settings = Settings(self.app)
        info = patch('dxspider.messagebox.showinfo')
        self.info = info.start()
        self.addCleanup(info.stop)

    def dialog(self):
        return ScriptImport(self.settings, {'Existing': 'replacement', 'New': 'new script'})

    def test_selection_overwrite_marker_and_persistence(self):
        dialog = self.dialog()
        self.assertTrue(all(v.get() for v in dialog.selected.values()))
        def labels(widget):
            result = []
            for child in widget.winfo_children():
                if isinstance(child, ttk.Checkbutton):
                    result.append(child['text'])
                result.extend(labels(child))
            return result
        self.assertIn('Existing *', labels(dialog.window))
        self.assertIn('New', labels(dialog.window))
        dialog.selected['New'].set(False)
        dialog.commit()
        self.assertEqual(self.app.config['scripts'], {'Existing': 'replacement', 'Keep': 'untouched'})
        self.assertEqual(self.app.content(), 'replacement')
        self.assertEqual(json.loads(self.path.read_text(encoding='utf-8')), self.app.config)
        self.assertEqual(self.settings.window.grab_current(), self.settings.window)
        self.info.assert_called_once_with('Scripts imported', 'Imported 1 script.',
                                          parent=self.settings.window)

    def test_dirty_editor_preserved_and_later_save(self):
        self.app.editor.insert('end', ' edited')
        dialog = self.dialog()
        dialog.commit()
        self.assertEqual(self.app.content(), 'old edited')
        self.info.assert_called_once_with('Scripts imported', 'Imported 2 scripts.',
                                          parent=self.settings.window)
        self.assertEqual(self.app.original, 'replacement')
        self.assertEqual(self.app.config['scripts']['New'], 'new script')
        self.app.save_script()
        self.assertEqual(self.app.config['scripts']['Existing'], 'old edited')

    def test_cancel_and_deselect_all_leave_library_unchanged(self):
        before = self.path.read_bytes()
        dialog = self.dialog()
        dialog.select_all(False)
        self.assertTrue(dialog.import_button.instate(['disabled']))
        dialog.commit()
        self.assertTrue(dialog.window.winfo_exists())
        dialog.select_all(True)
        self.assertFalse(dialog.import_button.instate(['disabled']))
        dialog.close()
        self.assertEqual(self.path.read_bytes(), before)
        self.info.assert_not_called()

    def test_save_failure_keeps_selection_and_draft(self):
        self.app.editor.insert('end', ' draft')
        before = self.app.config.copy()
        dialog = self.dialog()
        with patch('dxspider.save', side_effect=OSError('disk full')), \
                patch('dxspider.messagebox.showerror') as error:
            dialog.commit()
        error.assert_called_once()
        self.assertTrue(dialog.window.winfo_exists())
        self.assertEqual(self.app.config, before)
        self.assertEqual(self.app.content(), 'old draft')
        self.info.assert_not_called()

    def test_settings_export_import_and_cancelled_file_dialogs(self):
        path = self.path.with_name('shared.json')
        self.app.editor.insert('end', ' unsaved')
        with patch('dxspider.filedialog.asksaveasfilename', return_value=str(path)), \
                patch('dxspider.messagebox.showinfo'):
            self.settings.export_scripts()
        self.assertEqual(read_scripts(path), self.app.config['scripts'])
        with patch('dxspider.filedialog.askopenfilename', return_value=str(path)), \
                patch('dxspider.ScriptImport') as dialog:
            self.settings.import_scripts()
        dialog.assert_called_once_with(self.settings, self.app.config['scripts'])
        with patch('dxspider.filedialog.askopenfilename', return_value=''), \
                patch('dxspider.filedialog.asksaveasfilename', return_value=''), \
                patch('dxspider.ScriptImport') as dialog:
            self.settings.import_scripts()
            self.settings.export_scripts()
        dialog.assert_not_called()

    def test_invalid_import_does_not_open_selection(self):
        with patch('dxspider.filedialog.askopenfilename', return_value=str(self.path)), \
                patch('dxspider.ScriptImport') as dialog, \
                patch('dxspider.messagebox.showerror') as error:
            self.settings.import_scripts()
        dialog.assert_not_called()
        error.assert_called_once()

    def test_long_library_is_scrollable(self):
        dialog = ScriptImport(self.settings, {f'{n:03} ' + 'Long name ' * 15: 'set/seeme'
                                              for n in range(80)})
        self.settings.window.deiconify()
        dialog.window.deiconify()
        self.root.update()
        def find_canvas(widget):
            for child in widget.winfo_children():
                if isinstance(child, tk.Canvas):
                    return child
                found = find_canvas(child)
                if found is not None:
                    return found
        canvas = find_canvas(dialog.window)
        self.assertLess(canvas.yview()[1], 1)
        self.assertLess(canvas.xview()[1], 1)
        canvas.yview_moveto(1)
        self.assertEqual(canvas.yview()[1], 1)
        dialog.close()


if __name__ == '__main__':
    unittest.main()
