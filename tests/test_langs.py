"""Validation et auto-complétion des langues."""
import os
import unittest
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLineEdit

from test_app import TMP, make
from medianc import languages as L
from medianc import rules
from medianc.fixdialogs import BatchFixDialog, EditDialog
from medianc.langedit import LangCompleter
from medianc.probe import find_tool, probe
from medianc.ui import ConditionRow, make_app


def focus(window, widget=None):
    window.activateWindow()
    QTest.qWaitForWindowActive(window)
    (widget or window).setFocus()


class Langs(unittest.TestCase):
    def test_codes(self):
        for ok in ("fr", "fre", "fra", "FR-ca", "fr_FR", "es-419", "zh-Hant-TW", "ger", "deu", "jav", "yue", "zxx"):
            self.assertTrue(L.is_known(ok), ok)
        for bad in ("", "und", "xx", "xyz", "fr-ZZ", "fr-", "zh-Abcd", "français", "f", "fr-CA-FR"):
            self.assertFalse(L.is_known(bad), bad)
        self.assertEqual([L.resolve(x) for x in ("Français", "german", "FRE", "fr_ca", "zh-hant", "xyzzy")],
                         ["fr", "de", "fr", "fr-CA", "zh-Hant", "xyzzy"])
        self.assertEqual([c for c, _ in L.search("fr")[:3]], ["fr", "fr-FR", "fr-CA"])
        self.assertEqual(L.search("en")[0][0], "en")
        self.assertEqual(L.search("neerl")[0][0], "nl")
        self.assertIn("fr-CA", [c for c, _ in L.search("vfq")])

    def test_unknown_rule(self):
        t = {"type": "audio", "n": 1, "codec": "aac", "title": "", "flags": [], "channels": 2}
        m = {"error": "", "tracks": [{**t, "lang": x} for x in ("xyz", "fre", "und", "fr-CA")]}
        self.assertEqual(len(rules._unknown_lang(m, {})), 1)

    def test_typing(self):
        app = make_app()
        e = QLineEdit()
        LangCompleter(e, multi=True)
        e.show()
        focus(e)
        QTest.keyClicks(e, "en;angl")
        popup = e.completer().popup()
        self.assertTrue(popup.isVisible())
        QTest.keyClick(popup, Qt.Key_Down)
        QTest.keyClick(popup, Qt.Key_Return)
        self.assertEqual(e.text(), "en;en")
        app.processEvents()

    def test_dialogs(self):
        app = make_app()
        f = Path(TMP.name, "langue.mkv")
        make(f, [("fre", "0", ""), ("und", "0", "")])
        media = probe(str(f), f.stat().st_size, find_tool("ffprobe"))
        d = EditDialog(None, media, [], True)
        d.show()
        self.assertFalse(d.ok.isEnabled())
        d.table.item(0, 4).setText("xyz")
        self.assertFalse(d.ok.isEnabled())
        self.assertIn("inconnue", d.message.text())
        d.table.item(0, 4).setText("und")                 # effacer une langue existante
        self.assertFalse(d.ok.isEnabled())
        d.table.item(0, 4).setText("fr")                  # équivalent à fre : rien à faire
        self.assertEqual(d.change()["edits"], {})
        d.table.setCurrentCell(1, 4)
        d.table.editItem(d.table.item(1, 4))
        editor = d.table.findChild(QLineEdit)
        focus(d, editor)
        editor.clear()
        QTest.keyClicks(editor, "vfq")
        popup = editor.completer().popup()
        self.assertTrue(popup.isVisible())
        if os.environ.get("SHOT_LANG"):
            app.processEvents()
            d.grab().save(os.environ["SHOT_LANG"])
            popup.grab().save(os.environ["SHOT_LANG"].replace(".png", "-popup.png"))
        QTest.mouseClick(popup.viewport(), Qt.LeftButton, pos=popup.visualRect(popup.model().index(0, 0)).center())
        app.processEvents()
        if d.table.state() == d.table.State.EditingState:
            QTest.keyClick(editor, Qt.Key_Return)
        app.processEvents()
        self.assertEqual(d.table.item(1, 4).text(), "fr-CA")
        self.assertTrue(d.ok.isEnabled())
        d.close()

        b = BatchFixDialog(None, [media, media], "[]", True)
        box, edit = b.opts["audio_lang"]
        box.setChecked(True)
        for text, ok in (("", False), ("xyz", False), ("fr", True)):
            edit.setText(text)
            b.update_preview()
            self.assertEqual(b.ok.isEnabled(), ok, text)

        c = ConditionRow("audio", {"field": "lang", "op": "eq", "value": "xyz"})
        self.assertTrue(c.problem())
        c.value.setText("français")
        self.assertEqual(c.get()["value"], "fr")
        c.op.setCurrentIndex(c.op.findData("contains"))
        self.assertIsNone(c.value.completer())


if __name__ == "__main__":
    unittest.main()
