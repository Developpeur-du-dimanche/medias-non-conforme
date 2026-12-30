"""Renommage par Radarr/Sonarr : faux serveurs qui renomment vraiment les fichiers de test."""
import os
import time
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import Qt
from test_app import TMP, make
from test_arr import FORMATS, event, movie, profile, serve
from medianc import arr, renamedialog
from medianc.renamedialog import RenameDialog
from medianc.ui import MainWindow, make_app

ROOT = Path(TMP.name, "renommage")
NAMES = {1: ("Ajout", "Ajout (2020).mkv", "Ajout (2020) [VFF].mkv"),
         2: ("Perte", "Perte (2020) [VFF].mkv", "Perte (2020).mkv"),
         3: ("Refus", "Refus (2020).mkv", "Refus (2020) [VFF].mkv"),
         4: ("Bon", "Bon (2020) [VFF].mkv", None)}
RADARR = {
    "system/status": {"appName": "Radarr", "version": "7.1"}, "tag": [], "customformat": FORMATS,
    "config/naming": {"renameMovies": True, "standardMovieFormat": "{Movie CleanTitle} ({Release Year}) {[Custom Formats]}"},
    "qualityprofile": [profile(1, "Tout", VFF=100)],
    "movie": [movie(i, t, old) for i, (t, old, _) in NAMES.items()],
    "grabbed": [event("grabbed", i, f"{t}.2020.VFF.1080p", f"d{i}", "2024-01-01T00:00:00Z", ["VFF"])
                for i, (t, _, _) in NAMES.items() if i != 2],
    "downloadFolderImported": [event("downloadFolderImported", i, "x", f"d{i}", "2024-01-02T00:00:00Z", file_id=100 + i)
                               for i in NAMES if i != 2],
    "renames": [{"movieId": i, "movieFileId": 100 + i, "existingPath": old, "newPath": new}
                for i, (_, old, new) in NAMES.items() if new],
    "paths": {100 + i: f"/movies/{t}/{old}" for i, (t, old, _) in NAMES.items()},
}


class Rename(unittest.TestCase):
    @classmethod
    def tearDownClass(cls):
        for name in ("config.json", "arr.json"):
            Path(os.environ["MEDIANC_DATA"], name).unlink(missing_ok=True)

    def wait(self, busy):
        end = time.time() + 60
        while busy() and time.time() < end:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertFalse(busy())

    def dialog(self, win, medias):
        d = RenameDialog(win, medias, win.config["arr"])
        self.wait(d.thread.isRunning)
        self.app.processEvents()
        return d

    def test_paths(self):
        r = {"old": "Season 1\\a.mkv", "new": "Season 01/b.mkv"}
        self.assertEqual(arr.local_path(os.path.join("X:", "tv", "S", "season 1", "a.mkv"), r),
                         os.path.join("X:", "tv", "S", "Season 01", "b.mkv"))

    def test_rename(self):
        self.app = make_app()
        for t, old, _ in NAMES.values():
            make(ROOT / t / old, [("fre", "default", "")])
        make(ROOT / "Seul.mkv", [("fre", "default", "")])
        server, url = serve(RADARR)
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))

        def rename():       # Radarr annonce « completed » même pour le fichier refusé
            ids = server.writes[-1][2]["files"]
            for r in server.api["renames"]:
                if r["movieFileId"] in ids and r["movieId"] != 3:
                    folder = ROOT / NAMES[r["movieId"]][0]
                    (folder / r["existingPath"]).rename(folder / r["newPath"])
                    server.api["paths"][r["movieFileId"]] = f"/movies/{folder.name}/{r['newPath']}"
        server.rename = rename
        win = MainWindow()
        win.config["arr"] = [{"id": "r", "name": "Radarr", "url": url, "key": "cle"}]
        win.path.setText(str(ROOT))
        win.toggle_scan()
        self.wait(lambda: win.thread)
        self.assertTrue(win.arr.contexts)
        old = str(ROOT / "Ajout" / NAMES[1][1])
        win.ignored.set(old, ["audio_dup"], True)

        d = self.dialog(win, list(win.medias.values()))
        rows = {m["arr"]["file"]["owner"]: r for r, (m, _) in enumerate(d.rows)}
        self.assertEqual(set(rows), {1, 2, 3})
        self.assertEqual([d.table.item(rows[i], 2).text() for i in (1, 2)], ["ajoute VFF", "perd VFF"])
        self.assertEqual(d.table.item(rows[2], 0).checkState(), Qt.Unchecked)   # release inconnue, mais VFF disparaîtrait
        self.assertIn("1 fichier(s) ont déjà", d.message.text())
        self.assertIn("1 fichier(s) inconnus", d.message.text())
        self.assertEqual(server.writes, [])         # l'aperçu n'écrit rien
        if os.environ.get("SHOT_RENAME"):
            d.show(); self.app.processEvents(); d.grab().save(os.environ["SHOT_RENAME"])
        jobs = d.jobs()
        d.accept()
        win.start_rename(jobs)
        self.wait(lambda: win.thread)
        self.assertEqual([w[2] for w in server.writes],
                         [{"name": "RenameFiles", "movieId": i, "files": [100 + i]} for i in (1, 3)])
        new = str(ROOT / "Ajout" / NAMES[1][2])
        self.assertIn(new, win.medias)
        self.assertNotIn(old, win.medias)
        media = win.medias[new]
        self.assertFalse(media["arr"]["folder"])    # toujours relié par son nom
        self.assertFalse([i for i in win.issues[new] if i[0] == "custom_formats"])
        self.assertIn(new, win.ignored.data)
        self.assertIn("1 fichier(s) renommé(s)", win.status.text())
        box = next(w for w in self.app.topLevelWidgets() if w.metaObject().className() == "QMessageBox" and w.isVisible())
        self.assertIn("n'a pas renommé", box.text())
        box.close()
        self.assertTrue((ROOT / "Refus" / NAMES[3][1]).exists())
        # Le scan suivant n'y voit aucun changement.
        win.toggle_scan()
        self.wait(lambda: win.thread)
        self.assertEqual([win.last_scan[k] for k in ("new", "modified", "removed")], [0, 0, []])

        # Renommé chez Radarr mais invisible d'ici : signalé, la bibliothèque ne bouge pas.
        d = self.dialog(win, [m for m in win.medias.values() if m["name"].startswith("Perte")])
        d.table.item(0, 0).setCheckState(Qt.Checked)
        server.rename = lambda: server.api["paths"].update({102: "/movies/Perte/Perte (2020).mkv"})
        jobs = d.jobs()
        d.accept()
        with mock.patch.object(renamedialog, "VISIBLE_WAIT", 0):
            win.start_rename(jobs)
            self.wait(lambda: win.thread)
        for w in self.app.topLevelWidgets():
            if w.metaObject().className() == "QMessageBox" and w.isVisible():
                self.assertIn("pas visible d'ici", w.text())
                w.close()
        self.assertIn(str(ROOT / "Perte" / NAMES[2][1]), win.medias)

        # Renommage désactivé dans Radarr : expliqué, rien de proposé.
        server.api["config/naming"]["renameMovies"] = False
        d = self.dialog(win, list(win.medias.values()))
        self.assertIn("désactivé", d.message.text())
        self.assertFalse(d.ok.isEnabled())
        d.reject()

    def test_sonarr(self):
        api = {"system/status": {"appName": "Sonarr", "version": "4.0"}, "config/naming": {"renameEpisodes": True},
               "renames": [{"seriesId": 7, "episodeFileId": 9, "existingPath": "Season 1/a.mkv", "newPath": "Season 01/b.mkv"}],
               "paths": {9: "/tv/S/Season 1/a.mkv"}}
        server, url = serve(api)
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))
        server.rename = lambda: server.api["paths"].update({9: "/tv/S/Season 01/b.mkv"})
        client, media = arr.Client(url, "cle"), {"path": os.path.join("X:", "S", "Season 1", "a.mkv")}
        [(m, r)] = arr.rename_preview(client, {7: [media]})
        self.assertEqual((m, r["id"]), (media, 9))
        self.assertEqual([x for _, x in arr.rename_preview(client, {7: [{"path": os.path.join("X:", "Autre", "a.mkv")}]})], [None])
        self.assertEqual(arr.rename_files(client, 7, [r]), [("/tv/S/Season 01/b.mkv", "")])
        self.assertEqual(server.writes[-1][2], {"name": "RenameFiles", "seriesId": 7, "files": [9]})


if __name__ == "__main__":
    unittest.main()
