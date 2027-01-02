"""Filtre par script Python."""
import os
import time
import unittest
from pathlib import Path
from unittest import mock

import test_app  # noqa: F401  (dossier de données temporaire)
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from medianc import scriptfilter
from medianc.scriptfilter import ScriptRun, ScriptsDialog, syntax_error, view
from medianc.scriptrun import OUTPUT_MAX, run
from medianc.ui import MANAGE, MainWindow, make_app


def media(name, size=1 << 30, langs=("fre",), **more):
    return {"path": f"C:/films/{name}", "name": name, "folder": "C:/films", "ext": ".mkv", "size": size, "duration": 60,
            "container": "matroska,webm", "error": "", "mtime": 1_700_000_000 * 10 ** 9, "tracks": [
                {"type": "audio", "n": i + 1, "codec": "ac3", "lang": x, "title": "", "flags": [], "channels": 6,
                 "width": 0, "height": 0} for i, x in enumerate(langs)], **more}


def wait(test, seconds=20):
    end = time.monotonic() + seconds
    while not test():
        if time.monotonic() > end:
            raise AssertionError("délai dépassé")
        make_app().processEvents()
        time.sleep(0.01)


class Script(unittest.TestCase):
    def setUp(self):
        self.app = make_app()
        Path(os.environ["MEDIANC_DATA"], "config.json").unlink(missing_ok=True)
        self.views = [view(media("é.mkv"), []), view(media("gros.mkv", 30 << 30, ("eng", "und")), [("x", "Sans langue", "d")])]

    def execute(self, code, views=None):
        got = []
        r = ScriptRun(None, code, self.views if views is None else views)
        r.done.connect(got.append)
        wait(lambda: got)
        return got[0]

    def test_view(self):
        v = self.views[1]
        self.assertEqual([t["lang"] for t in v["tracks"]], ["en", ""])
        self.assertEqual((v["problems"], v["tags"], v["release"], v["mtime"]), (["Sans langue"], [], "", 1_700_000_000))
        self.assertEqual((v["tracks"][0]["bitrate"], v["tracks"][0]["lines"]), (0, None))

    def test_run(self):
        self.assertEqual(run(scriptfilter.TEMPLATE, self.views)["kept"], [1])
        r = run("def garder(m):\n    return m['abs']", self.views)
        self.assertEqual((r["kept"], r["errors"], r["error"]), ([], 2, "ligne 2 : KeyError: 'abs' (é.mkv)"))
        for code, text in (("x = (", "ligne 1 : "), ("x = 1", "garder(media)"), ("\n1/0", "ligne 2 : ZeroDivisionError"),
                           ("import sys\nsys.exit()", "ligne 2 : SystemExit"), ("import absent_ici", "ModuleNotFoundError")):
            self.assertIn(text, run(code, self.views)["fatal"])
        self.assertTrue(syntax_error("def"))
        self.assertEqual(syntax_error(scriptfilter.TEMPLATE), "")

    def test_process(self):
        r = self.execute("import os\nos.system('echo parasite')\nos.write(1, b'parasite')\nprint('été', len(medias))\n"
                         "def garder(m): return m['name'] == 'é.mkv'")
        self.assertEqual((r["kept"], r["output"], r["fatal"]), ({"C:/films/é.mkv"}, "été 2\n", ""))
        r = self.execute("while len('x'): print('x' * 1000) if medias.append(0) or len(medias) < 50 else garder\n")
        self.assertIn("NameError", r["fatal"])
        self.assertLess(len(r["output"]), OUTPUT_MAX + 50)
        self.assertIn("brutalement", self.execute("import os\nos._exit(3)")["fatal"])
        many = [{**self.views[0], "path": str(i)} for i in range(20000)]    # bien plus que le tampon d'un tube
        self.assertEqual(len(self.execute("def garder(m): return True", many)["kept"]), 20000)

    def test_endless(self):
        with mock.patch.object(scriptfilter, "TIMEOUT", 1):
            self.assertIn("arrêté après 1 s", self.execute("while True: pass")["fatal"])
        with mock.patch.object(scriptfilter.sys, "executable", "absent.exe"):
            self.assertIn("impossible de lancer", self.execute("")["fatal"])

    def window(self):
        w = MainWindow()
        w.medias = {m["path"]: m for m in (media("a.mkv"), media("b.mkv", 30 << 30, ("eng",)), media("c.mkv", 5, ("und",)))}
        w.view_filter.setCurrentIndex(w.view_filter.findData("bad"))
        w.reevaluate()
        return w

    def names(self, w):
        wait(lambda: not w.script_run)
        return {m["name"] for m, _ in w.model.rows}

    def choose(self, w, key):
        i = w.script_filter.findData(key)
        w.script_filter.setCurrentIndex(i)
        w.script_filter.activated.emit(i)

    def test_filter(self):
        w = self.window()
        w.config["scripts"] = [{"id": "g", "name": "Gros", "code": scriptfilter.TEMPLATE},
                               {"id": "p", "name": "Problème", "code": "def garder(m): return m['problems']"},
                               {"id": "e", "name": "Erreur", "code": "def garder(m): return m['size'] / (m['size'] - 5)"},
                               {"id": "b", "name": "Boucle", "code": "while True: pass"}]
        w.set_script("")
        self.choose(w, "g")
        self.assertEqual(w.view_filter.currentData(), "all")
        self.assertIn("Script en cours", w.status.text())
        self.assertEqual(self.names(w), {"b.mkv"})
        w.search.setText("absent")
        w.refresh()
        self.assertFalse(w.script_run)                      # rien n'a changé : pas relancé
        self.assertEqual(self.names(w), set())
        w.search.clear()
        m = media("d.mkv", 40 << 30, ())                    # nouveau fichier : relancé seul
        w.medias[m["path"]] = m
        w.evaluate(m)
        w.refresh()
        self.assertEqual(self.names(w), {"b.mkv", "d.mkv"})
        self.choose(w, "p")
        self.assertEqual(self.names(w), {"c.mkv", "d.mkv"})
        self.choose(w, "e")
        self.assertEqual(self.names(w), {"a.mkv", "b.mkv", "d.mkv"})
        self.assertIn("1 en erreur", w.status.text())
        self.choose(w, "b")
        process = w.script_run.process
        self.choose(w, "g")                                 # changer de script arrête le précédent
        self.assertEqual(process.state(), process.ProcessState.NotRunning)
        self.assertEqual(self.names(w), {"b.mkv", "d.mkv"})
        w.close()
        again = MainWindow()                                # conservé à la fermeture
        self.assertEqual((again.script_id, again.script_filter.currentText()), ("g", "Gros"))
        again.config["scripts"] = []
        again.set_script("g")
        self.assertEqual(again.script_id, "")
        again.close()

    def test_dialog(self):
        w = self.window()
        d = ScriptsDialog(w, [], "", w.script_views)
        d.show()
        self.assertEqual(len(d.scripts), 1)                 # un premier script est proposé
        d.name.clear()
        QTest.keyClicks(d.name, "Gros sans VF")
        QTest.keyClick(d.name, Qt.Key_Return)
        self.assertTrue(d.isVisible())
        self.assertEqual((d.scripts[0]["name"], d.list.item(0).text()), ("Gros sans VF", "Gros sans VF"))
        d.test()
        wait(lambda: not d.running)
        self.assertEqual(d.result.text(), "1 fichier(s) gardé(s) sur 3")
        d.code.clear()
        for key in ("def garder(m):", "if m:", "print(m['name'])"):
            QTest.keyClicks(d.code, key)
            QTest.keyClick(d.code, Qt.Key_Return)
        QTest.keyClick(d.code, Qt.Key_Backspace)
        QTest.keyClicks(d.code, "return 1")
        self.assertEqual(d.scripts[0]["code"], "def garder(m):\n    if m:\n        print(m['name'])\n    return 1")
        d.test()
        wait(lambda: not d.running)
        self.assertEqual(d.output.toPlainText(), "a.mkv\nb.mkv\nc.mkv")
        if os.environ.get("SHOT_SCRIPT"):
            self.app.processEvents()
            d.grab().save(os.environ["SHOT_SCRIPT"])
        d.code.setPlainText("while True: pass")
        d.test()
        d.test()                                            # le même bouton arrête
        self.assertEqual((d.running, d.result.text(), d.test_btn.text()), (None, "Test arrêté", "Tester"))
        d.code.setPlainText("def garder(")
        d.apply()
        self.assertTrue(d.isVisible())
        self.assertIn("ligne 1", d.result.text())
        d.add()
        self.assertEqual(d.list.count(), 2)
        d.list.setCurrentRow(0)
        d.remove()
        self.assertEqual((d.name.text(), d.code.toPlainText()), ("Script 1", scriptfilter.TEMPLATE))
        d.apply()
        self.assertFalse(d.isVisible())
        self.assertEqual(d.chosen, d.scripts[0]["id"])
        d.remove()
        self.assertFalse(d.apply_btn.isEnabled())

        def fake(dialog):
            dialog.apply()
            return True
        with mock.patch.object(ScriptsDialog, "exec", fake):
            self.choose(w, MANAGE)
        self.assertEqual(w.script_filter.currentText(), "Script 1")
        self.assertEqual(self.names(w), {"b.mkv"})
        w.close()


if __name__ == "__main__":
    unittest.main()
