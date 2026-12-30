"""Bibliothèques : passer d'un dossier à l'autre, tout afficher, tout scanner, sans relire ce qui est connu."""
import json
import os
import shutil
import time
import unittest
from pathlib import Path
from unittest import mock

from test_app import TMP, make
from medianc import scanner
from medianc.librarydialog import LibrariesDialog, new_library, scopes
from medianc.ui import ALL, MainWindow, make_app


class Libraries(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = make_app()
        cls.root = Path(TMP.name, "biblio")
        make(cls.root / "Films/a.mkv", [("fre", "default", "")])
        make(cls.root / "Films/sub/b.mkv", [("fre", "default", "")])
        make(cls.root / "Séries/c.mkv", [("eng", "default", "")])
        cls.clean()

    @staticmethod
    def clean():
        for name in ("config.json", "medias.sqlite"):
            Path(os.environ["MEDIANC_DATA"], name).unlink(missing_ok=True)

    def setUp(self):
        self.clean()
        self.w = MainWindow()

    tearDown = tearDownClass = classmethod(lambda cls: cls.clean())

    def scan(self, path=None):
        """Lance un scan ; renvoie les noms des fichiers réellement lus."""
        read, real = [], scanner.probe
        if path is not None:
            self.w.path.setText(str(path))
        with mock.patch.object(scanner, "probe", lambda p, *a: (read.append(Path(p).name), real(p, *a))[1]), \
                mock.patch("medianc.ui.QMessageBox.critical") as box:
            self.w.toggle_scan()
            end = time.time() + 60
            while self.w.thread and time.time() < end:
                self.app.processEvents()
                time.sleep(0.01)
        self.fatal = box.called
        return sorted(read)

    def names(self):
        return {m["name"] for m in self.w.medias.values()}

    def pick(self, text):
        i = self.w.library_box.findText(text)
        self.assertGreaterEqual(i, 0, text)
        self.w.library_box.setCurrentIndex(i)
        self.w.library_box.activated.emit(i)

    def test_switch(self):
        w = self.w
        self.assertEqual(self.scan(self.root / "Films"), ["a.mkv", "b.mkv"])
        self.assertEqual(self.scan(self.root / "Séries"), ["c.mkv"])
        self.assertEqual([x["name"] for x in w.config["libraries"]], ["Films", "Séries"])
        with mock.patch.object(w, "toggle_scan") as scan:
            self.pick("Films")
            self.assertEqual(self.names(), {"a.mkv", "b.mkv"})
            self.assertIn("Dernier scan le", w.status.text())
            self.pick("Toutes les bibliothèques")
            self.assertEqual((self.names(), w.path.text()), ({"a.mkv", "b.mkv", "c.mkv"}, ""))
            again = MainWindow()                                    # conservé à la fermeture
            self.assertEqual((len(again.medias), again.library_box.currentData()), (3, ALL))
            w.path.setText(str(self.root / "Séries"))               # Entrée : connu, pas de scan
            w.path.returnPressed.emit()
            self.assertEqual((self.names(), w.library_box.currentText()), ({"c.mkv"}, "Séries"))
            scan.assert_not_called()
            w.path.setText(str(self.root / "vide"))
            w.path.returnPressed.emit()
            scan.assert_called_once()
        self.assertEqual(w.library_box.currentText(), "Autre dossier")
        self.scan(self.root / "Films/sub")                          # déjà dans une bibliothèque : pas ajouté
        self.assertEqual(len(w.config["libraries"]), 2)

    def test_scan_all(self):
        self.scan(self.root / "Films")
        self.scan(self.root / "Séries")
        self.pick("Toutes les bibliothèques")
        self.assertEqual(self.scan(), [])
        extra = self.root / "Séries/d.mkv"
        shutil.copy(self.root / "Séries/c.mkv", extra)              # copy : autre date, donc à lire
        away = self.root.with_name("ailleurs")
        (self.root / "Films").rename(away)                          # dossier momentanément absent
        try:
            stamp = [x["scanned"] for x in self.w.config["libraries"]]
            self.w.config["libraries"][0]["scanned"] = self.w.config["libraries"][1]["scanned"] = "2020-01-01T00:00:00"
            self.assertEqual(self.scan(), ["d.mkv"])
            self.assertFalse(self.fatal)
            self.assertEqual(self.names(), {"a.mkv", "b.mkv", "c.mkv", "d.mkv"})
            self.assertEqual(len(self.w.last_scan["errors"]), 1)
            new = [x["scanned"] for x in self.w.config["libraries"]]
            self.assertTrue(all(stamp) and new[0].startswith("2020") and not new[1].startswith("2020"))
        finally:
            away.rename(self.root / "Films")
            extra.unlink()
        extra.unlink(missing_ok=True)
        self.scan()
        self.assertEqual(len(self.w.last_scan["removed"]), 1)

    def test_moved_folder(self):
        self.scan(self.root / "Séries")
        moved = self.root / "Séries 2"
        shutil.copytree(self.root / "Séries", moved)                # garde nom, taille et date
        try:
            self.assertEqual(self.scan(moved), [])
            m, = self.w.medias.values()
            self.assertEqual((m["path"], m["folder"], m["status"]), (str(moved / "c.mkv"), str(moved), "nouveau"))
            self.assertEqual(len(MainWindow().medias), 1)           # bien enregistré
        finally:
            shutil.rmtree(moved)

    def test_manage(self):
        w = self.w
        self.scan(self.root / "Films")
        self.scan(self.root / "Séries")
        d = LibrariesDialog(w, w.config["libraries"], {str(self.root / "Films"): 2, str(self.root / "Séries"): 1})
        d.table.item(0, 0).setText("Mes films")
        d.add(str(self.root))
        d.add(str(self.root))
        self.assertEqual([x["name"] for x in d.libraries], ["Mes films", "Séries", "biblio"])
        self.assertEqual(w.config["libraries"][0]["name"], "Films")     # rien avant validation
        self.assertEqual(scopes(d.libraries), [(str(self.root), True)])
        if os.environ.get("SHOT_LIB"):
            d.show()
            w.show()
            self.app.processEvents()
            d.grab().save(os.environ["SHOT_LIB"])
            w.grab().save(os.environ["SHOT_LIB"].replace(".png", "-main.png"))
        d.remove(1)
        w.set_libraries(d.libraries)
        self.assertEqual((w.library_box.currentText(), self.names()), ("Mes films", {"a.mkv", "b.mkv"}))
        self.pick("biblio")
        self.assertEqual(self.names(), {"a.mkv", "b.mkv", "c.mkv"})     # contenu par une autre : pas oublié
        w.set_libraries(w.config["libraries"][:1])
        self.assertEqual(self.names(), {"a.mkv", "b.mkv"})
        w.path.setText(str(self.root))
        w.load_library()
        self.assertEqual(self.names(), {"a.mkv", "b.mkv"})              # c.mkv oublié
        w.path.setText(str(self.root / "Films"))
        w.load_library()
        w.set_libraries([])
        self.assertEqual((self.names(), w.path.text(), w.library_box.currentText()), (set(), "", "Aucune bibliothèque"))

    def test_old_config(self):
        self.scan(self.root / "Films")
        path = Path(os.environ["MEDIANC_DATA"], "config.json")
        old = json.loads(path.read_text("utf-8"))
        del old["libraries"], old["all"]
        path.write_text(json.dumps(old), "utf-8")
        w = MainWindow()
        self.assertEqual((w.library_box.currentText(), len(w.medias)), ("Films", 2))

    def test_names(self):
        libs = []
        for p in (r"Z:\Films", r"Z:\Local\Films", r"Y:\Local\Films"):
            libs.append(new_library(libs, p))
        self.assertEqual([x["name"] for x in libs], ["Films", "Films (Local)", r"Y:\Local\Films"])


if __name__ == "__main__":
    unittest.main()
