"""Corrections appliquées à de vrais MKV générés dans un dossier temporaire."""
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from test_app import TMP, make
from test_subs import pgs
from medianc import fixdialogs, fixer, subtitles
from medianc.fixdialogs import BatchFixDialog, EditDialog
from medianc.probe import find_tool
from medianc.subviewer import SubtitleDialog
from medianc.ui import MainWindow, make_app, remaining
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMenu, QMessageBox

TOOLS = {k: find_tool(k) for k in ("ffprobe", "mkvmerge", "mkvpropedit")}


@unittest.skipUnless(all(TOOLS.values()), "MKVToolNix absent")
class Fix(unittest.TestCase):
    def setUp(self):
        self.app = make_app()
        self.root = Path(TMP.name, "fix-" + self._testMethodName)
        self.root.mkdir()

    def open(self):
        self.win = MainWindow()
        self.win.path.setText(str(self.root))
        self.win.toggle_scan()
        self.wait()

    def wait(self):
        end = time.time() + 60
        while self.win.thread and time.time() < end:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertIsNone(self.win.thread)

    def media(self, name):
        return self.win.medias[str(self.root / name)]

    def run_fix(self, dialog):
        self.win.start_fix(dialog.jobs(), TOOLS, dialog.keep_backup(), dialog.skip_hardlinks())
        self.wait()
        for w in self.app.topLevelWidgets():
            if w.metaObject().className() == "QMessageBox":
                w.close()
        return self.win.last_fix

    def test_batch(self):
        make(self.root / "A [].mkv", [("und", "0", "")], [("fre", "0", "Forcé"), ("fre", "0", "")])
        make(self.root / "B.mkv", [("fre", "default", "VFF"), ("fre", "default", "VFQ")])
        make(self.root / "C [].mp4", [("fre", "default", "")])
        for n in ("A [].fr.srt", "A [].nfo", "autre.nfo"):
            (self.root / n).write_text("x")
        self.open()
        d = BatchFixDialog(self.win, list(self.win.medias.values()), "[]", True)
        for k, (box, edit) in d.opts.items():
            box.setChecked(k != "convert")
            if edit and k != "name_texts":
                edit.setText("en")
        d.update_preview()
        if os.environ.get("SHOT_BATCH"):
            d.show(); self.app.processEvents(); d.grab().save(os.environ["SHOT_BATCH"])
        r = self.run_fix(d)
        self.assertEqual((r["ok"], r["errors"], r["skipped"], r["fatal"]), (3, [], [], ""))
        self.assertEqual({p.name for p in self.root.iterdir()},
                         {"A.mkv", "A.fr.srt", "A.nfo", "autre.nfo", "B.mkv", "C.mp4"})
        a = self.media("A.mkv")["tracks"]
        self.assertEqual([(t["lang"], t["flags"]) for t in a if t["type"] != "video"],
                         [("en", ["default"]), ("fre", ["forced"]), ("fre", [])])
        b = self.media("B.mkv")["tracks"]
        self.assertEqual([(t["lang"], t["flags"]) for t in b if t["type"] == "audio"],
                         [("fr-FR", ["default"]), ("fr-CA", [])])
        self.assertFalse(any(self.win.issues.values()), self.win.issues)
        # Le scan suivant ne voit pas nos corrections comme des changements externes.
        self.win.toggle_scan()
        self.wait()
        s = self.win.last_scan
        self.assertEqual((s["new"], s["modified"], s["removed"]), (0, 0, []))

    def test_edit_and_remove(self):
        make(self.root / "D.mkv", [("fre", "default", "un"), ("fre", "0", "deux"), ("eng", "0", "trois")],
             [("fre", "0", ""), ("fre", "0", "")])
        self.open()
        original = (self.root / "D.mkv").read_bytes()
        d = EditDialog(self.win, self.media("D.mkv"), self.win.issues[str(self.root / "D.mkv")], True)
        d.table.item(0, 0).setCheckState(Qt.Checked)      # supprime l'audio 1
        d.table.item(2, 5).setText("Commentaire")          # audio 3 : titre
        d.table.item(2, 6 + d.FLAG_COLS.index("comment")).setCheckState(Qt.Checked)
        d.table.item(3, 0).setCheckState(Qt.Checked)      # supprime le sous-titre 1
        if os.environ.get("SHOT_EDIT"):
            d.show(); self.app.processEvents(); d.grab().save(os.environ["SHOT_EDIT"])
        r = self.run_fix(d)
        self.assertEqual((r["ok"], r["errors"], r["fatal"]), (1, [], ""))
        got = [(t["title"], t["flags"]) for t in self.media("D.mkv")["tracks"] if t["type"] == "audio"]
        self.assertEqual(got, [("deux", []), ("Commentaire", ["comment"])])
        self.assertEqual((self.root / "D.mkv.bak").read_bytes(), original)
        self.assertEqual({p.name for p in self.root.iterdir()}, {"D.mkv", "D.mkv.bak"})

    def test_add_subtitles(self):
        make(self.root / "J.mkv", [("fre", "default", "")], [("eng", "default", ""), ("fre", "0", "")])
        cue = "1\n00:00:00,000 --> 00:00:00,400\n{}\n"
        (self.root / "J.fr.forced.srt").write_bytes(cue.format("Été forcé à Noël").encode("cp1252"))
        (self.root / "J.ru.srt").write_bytes(cue.format("Привет").encode("cp1251"))
        (self.root / "J.srt").write_text(cue.format("œuvre ✓"), "utf-8")
        (self.root / "J.sup").write_bytes(pgs())
        (self.root / "faux.srt").write_bytes(b"\x00\x01rien")
        self.open()
        original = (self.root / "J.mkv").read_bytes()
        d = EditDialog(self.win, self.media("J.mkv"), [], True)
        names = ("J.fr.forced.srt", "J.ru.srt", "J.srt", "J.sup", "faux.srt")
        d.add_subtitles([str(self.root / n) for n in names])
        self.assertEqual(d.table.rowCount(), 3 + 4)       # faux.srt refusé
        for w in self.app.topLevelWidgets():
            if w.metaObject().className() == "QMessageBox":
                w.close()
        self.assertFalse(d.ok.isEnabled())                # J.srt : langue à choisir
        shown = []                                        # aperçu avant ajout, encodage compris
        real, fixdialogs.show_subtitles = fixdialogs.show_subtitles, lambda _p, m, n=1: shown.append(m)
        try:
            d.table.setCurrentCell(4, 1)
            d.view_subtitles()
        finally:
            fixdialogs.show_subtitles = real
        viewer = SubtitleDialog(None, shown[0], find_tool("ffmpeg"))
        end = time.time() + 20
        while "Lecture" in viewer.left.info.text() and time.time() < end:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertEqual([c["text"] for c in viewer.left.model.rows], ["Привет"])
        viewer.close()
        d.table.item(5, 4).setText("en")
        d.table.item(5, 5).setText("Ajouté")
        d.table.item(6, 4).setText("fr-CA")
        d.table.item(1, 0).setCheckState(Qt.Checked)      # supprime l'ancien sous-titre 1
        d.table.item(2, 5).setText("Ancien")              # modifie l'ancien sous-titre 2
        self.assertTrue(d.ok.isEnabled(), d.message.text())
        if os.environ.get("SHOT_ADD"):
            d.show(); self.app.processEvents(); d.grab().save(os.environ["SHOT_ADD"])
        r = self.run_fix(d)
        self.assertEqual((r["ok"], r["errors"], r["fatal"]), (1, [], ""))
        media = self.media("J.mkv")
        subs = [t for t in media["tracks"] if t["type"] == "subtitle"]
        self.assertEqual([(t["lang"], t["title"], t["flags"]) for t in subs],
                         [("fr", "Ancien", []), ("fr", "", ["forced"]), ("ru", "", []),
                          ("en", "Ajouté", []), ("fr-CA", "", [])])
        for n, text in ((2, "Été forcé à Noël"), (3, "Привет"), (4, "œuvre ✓")):
            cmd = subtitles.command(find_tool("ffmpeg"), media["path"], n, "subrip")
            p = subtitles.SrtParser()
            cues = p.feed(subprocess.run(cmd, capture_output=True, check=True).stdout) + p.finish()
            self.assertEqual([c["text"] for c in cues], [text])
        self.assertEqual((self.root / "J.mkv.bak").read_bytes(), original)
        self.assertTrue((self.root / "J.srt").exists())   # les fichiers source restent

    def mp4(self, name):
        """MP4 piégeux : piste par défaut, sous-titre forcé, titre, chapitres et pochette."""
        srt, meta, cover = (Path(TMP.name, n) for n in ("m.srt", "m.txt", "m.png"))
        srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nÉté\n", "utf-8")
        meta.write_text(";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=1000\ntitle=Un\n", "utf-8")
        run = lambda *a: subprocess.run([find_tool("ffmpeg"), "-v", "error", "-y", *map(str, a)], check=True)
        run("-f", "lavfi", "-i", "color=s=64x64:d=1", "-frames:v", 1, cover)
        run("-f", "lavfi", "-i", "color=s=64x64:d=2", "-f", "lavfi", "-i", "anullsrc=d=2", "-i", srt, "-i", meta, "-i", cover,
            "-map", "0:v", "-map", "1:a", "-map", "1:a", "-map", 2, "-map", 2, "-map", 4, "-map_metadata", 3,
            "-c:v:0", "mpeg4", "-c:v:1", "png", "-c:a:0", "aac", "-c:a:1", "ac3", "-c:s", "mov_text",
            "-disposition:v:1", "attached_pic", "-metadata:s:a:0", "language=und", "-metadata:s:a:1", "language=eng",
            "-metadata:s:a:1", "title=Commentaire", "-metadata:s:s:0", "language=fre", "-metadata:s:s:1", "language=eng",
            "-disposition:s:0", "forced", self.root / name)

    def state(self, name):
        return [(t["type"], t["codec"], t["lang"], t["title"], t["flags"]) for t in self.media(name)["tracks"]]

    def test_convert_mp4(self):
        self.mp4("S.mp4")
        (self.root / "S.fr.srt").write_text("x")
        torrent, data, _ = self.linked("S.mp4")
        self.open()
        self.win.ignored.set(str(self.root / "S.mp4"), ["sub_no_lang"], True)
        d = EditDialog(self.win, self.media("S.mp4"), [], True)
        self.assertFalse(d.table.isEnabled() or d.ok.isEnabled())
        self.assertIn("Cochez", d.message.text())
        d.convert.setChecked(True)
        self.assertTrue(d.table.isEnabled() and d.ok.isEnabled())
        d.convert.setChecked(False)                             # renommer sans convertir reste possible
        d.name.setText("T")
        self.assertEqual(d.change()["name"], "T.mp4")
        d.convert.setChecked(True)
        d.table.item(0, 4).setText("fr-FR")
        self.assertIn("Convertir en MKV, sans réencodage : « T.mkv »", d.message.text())
        if os.environ.get("SHOT_MP4"):
            d.show(); self.app.processEvents(); d.grab().save(os.environ["SHOT_MP4"])
        r = self.run_fix(d)
        self.assertEqual((r["ok"], r["errors"], r["skipped"], r["fatal"]), (1, [], [], ""))
        self.assertEqual({p.name for p in self.root.iterdir()}, {"T.mkv", "S.mp4.bak", "T.fr.srt"})
        self.assertEqual((torrent.read_bytes(), (self.root / "S.mp4.bak").read_bytes()), (data, data))
        self.assertEqual(self.state("T.mkv"), [
            ("video", "mpeg4", "", "", ["default"]), ("audio", "aac", "fr-FR", "", ["default"]),
            ("audio", "ac3", "en", "Commentaire", []), ("subtitle", "subrip", "fr", "", ["default", "forced"]),
            ("subtitle", "subrip", "en", "", [])])
        _, info, _ = fixer._run_json([TOOLS["mkvmerge"], "-J", str(self.root / "T.mkv")])
        self.assertEqual((len(info["chapters"]), len(info["attachments"])), (1, 1))
        self.assertIn(str(self.root / "T.mkv"), self.win.ignored.data)       # le choix suit la conversion

    def test_convert_batch(self):
        self.mp4("U [].mp4")
        make(self.root / "V.mp4", [("und", "default", "")])
        make(self.root / "V.mkv", [("fre", "default", "")])     # le MKV existe déjà : V.mp4 est refusé
        make(self.root / "W.mkv", [("und", "default", "")])
        self.open()
        v = {n: (self.root / n).read_bytes() for n in ("V.mp4", "V.mkv")}
        d = BatchFixDialog(self.win, list(self.win.medias.values()), "[]", True)
        self.assertTrue(d.backup.isHidden())
        d.opts["audio_lang"][0].setChecked(True)
        d.opts["audio_lang"][1].setText("fr")
        d.update_preview()
        self.assertFalse(any(c.get("convert") for _, c in d.jobs()))
        d.opts["convert"][0].setChecked(True)
        self.assertFalse(d.backup.isHidden())
        d.backup.setChecked(False)
        d.update_preview()
        self.assertIn("2 conversion(s)", d.message.text())
        r = self.run_fix(d)
        self.assertEqual((r["ok"], [Path(p).name for p, _ in r["errors"]]), (2, ["V.mp4"]))
        self.assertIn("Existe déjà", r["errors"][0][1])
        self.assertEqual({p.name for p in self.root.iterdir()}, {"U.mkv", "V.mp4", "V.mkv", "W.mkv"})
        self.assertEqual({n: (self.root / n).read_bytes() for n in v}, v)
        self.assertEqual(self.state("U.mkv")[1][2], "fr")

    def test_convert_failures(self):
        self.mp4("X.mp4")
        (self.root / "X.srt").write_text("x")
        self.open()
        m, before = self.media("X.mp4"), {p.name: p.read_bytes() for p in self.root.iterdir()}
        change = {"name": "Y.mkv", "edits": {}, "remove": set(), "add": [], "convert": True}
        intact = lambda: self.assertEqual({p.name: p.read_bytes() for p in self.root.iterdir()}, before)
        with self.assertRaises(fixer.FixError):
            fixer.Fixer(TOOLS).apply(m, {**change, "name": "Y.mp4"})
        for keep in (True, False):
            with open(self.root / "X.mp4", "rb"):               # original verrouillé (lecture en cours)
                with self.assertRaises(OSError):
                    fixer.Fixer(TOOLS, keep_backup=keep).apply(m, change)
            intact()
        real_run, real_disk = fixer._run, fixer.shutil.disk_usage
        try:
            fixer._run = lambda cmd, *_: (real_run(cmd), (2, "disque plein"))[1]
            with self.assertRaisesRegex(fixer.FixError, "disque plein"):
                fixer.Fixer(TOOLS).apply(m, change)
            fixer._run = lambda cmd, *_: real_run(
                ["3:0" if cmd[i - 1] == "--forced-display-flag" else x for i, x in enumerate(cmd)])
            with self.assertRaisesRegex(fixer.FixError, "ne correspond pas"):      # résultat inexact : refusé
                fixer.Fixer(TOOLS).apply(m, change)
            fixer._run = real_run
            fixer.shutil.disk_usage = lambda _p: type("U", (), {"free": 1000})
            with self.assertRaisesRegex(fixer.FixError, "Espace disque"):
                fixer.Fixer(TOOLS).apply(m, change)
        finally:
            fixer._run, fixer.shutil.disk_usage = real_run, real_disk
        intact()

    def test_guess(self):
        g = subtitles.guess_from_name
        self.assertEqual(g("Film.fr.forced.srt", "Film"), ("fr", ["forced"]))
        self.assertEqual(g("Film.French.SDH.srt"), ("fr", ["hearing_impaired"]))
        self.assertEqual(g("Film.VFQ.srt", "Film"), ("fr-CA", []))
        self.assertEqual(g("Into.The.srt"), ("", []))
        self.assertEqual(g("Film.en.srt", "Film.en"), ("", []))

    def test_refusals(self):
        make(self.root / "E.mkv", [("und", "0", "")])
        make(self.root / "F [].mkv", [("fre", "0", "")])
        make(self.root / "F.mkv", [("fre", "0", "")])
        make(self.root / "G.mkv", [("und", "0", "")])
        os.link(self.root / "E.mkv", Path(TMP.name, "lien.mkv"))
        self.open()
        make(self.root / "G.mkv", [("eng", "0", "")])     # modifié après le scan
        before = {p.name: p.read_bytes() for p in self.root.iterdir()}
        d = BatchFixDialog(self.win, list(self.win.medias.values()), "[]", True)
        d.opts["audio_lang"][0].setChecked(True)
        d.opts["audio_lang"][1].setText("fr")
        d.hardlinks.setChecked(True)
        d.update_preview()
        r = self.run_fix(d)
        self.assertEqual((r["ok"], len(r["errors"]), len(r["skipped"])), (0, 2, 1))
        self.assertEqual({p.name: p.read_bytes() for p in self.root.iterdir()}, before)
        d = EditDialog(self.win, self.media("E.mkv"), [], True)
        d.table.item(0, 0).setCheckState(Qt.Checked)
        self.assertFalse(d.ok.isEnabled())                # dernière piste audio
        d.table.item(0, 0).setCheckState(Qt.Unchecked)
        d.name.setText("a:b")
        self.assertFalse(d.ok.isEnabled())

    def linked(self, name):
        """(dossier « torrent », chemin du lien, contenu d'origine)"""
        torrent = Path(TMP.name, "torrent-" + name)
        os.link(self.root / name, torrent)
        return torrent, torrent.read_bytes(), torrent.stat().st_mtime_ns

    def test_hardlink_is_broken(self):
        make(self.root / "K.mkv", [("und", "default", "")], [("fre", "0", "")])
        make(self.root / "L.mkv", [("und", "0", "")])
        torrent, data, mtime = self.linked("K.mkv")
        self.open()
        d = EditDialog(self.win, self.media("K.mkv"), [], True)
        self.assertNotIn("Fichier lié", d.message.text())
        d.table.item(0, 4).setText("fr-CA")
        d.table.item(1, 6 + d.FLAG_COLS.index("forced")).setCheckState(Qt.Checked)
        self.assertIn("lien sera rompu", d.message.text())
        d.name.setText("K2")
        r = self.run_fix(d)
        self.assertEqual((r["ok"], r["errors"], r["skipped"], r["unlinked"], r["fatal"]), (1, [], [], 1, ""))
        self.assertEqual((torrent.read_bytes(), torrent.stat().st_mtime_ns), (data, mtime))
        self.assertEqual((torrent.stat().st_nlink, (self.root / "K2.mkv").stat().st_nlink), (1, 1))
        got = [(t["lang"], t["flags"]) for t in self.media("K2.mkv")["tracks"] if t["type"] != "video"]
        self.assertEqual(got, [("fr-CA", ["default"]), ("fre", ["forced"])])
        self.assertEqual({p.name for p in self.root.iterdir()}, {"K2.mkv", "L.mkv"})   # ni .bak ni temporaire
        d = EditDialog(self.win, self.media("L.mkv"), [], True)       # non lié : modifié sur place
        d.table.item(0, 4).setText("en")
        self.assertEqual(self.run_fix(d)["unlinked"], 0)

    def test_network_copy(self):
        """Partage qui annonce toujours un seul lien : le torrent doit rester intact."""
        for n in ("N.mkv", "O.mkv"):
            make(self.root / n, [("und", "0", "")])
        links = {n: self.linked(n) for n in ("N.mkv", "O.mkv")}
        self.open()
        real_stat, real_net = os.stat, fixer.is_network

        class Hidden:
            def __init__(self, s): self.s = s
            st_nlink = 1
            def __getattr__(self, k): return getattr(self.s, k)
        try:
            fixer.is_network = lambda p: True
            fixer.os.stat = lambda p, *a, **k: Hidden(real_stat(p, *a, **k))
            for name, copy in (("N.mkv", True), ("O.mkv", False)):
                d = EditDialog(self.win, self.media(name), [], True)
                self.assertFalse(d.network.isHidden())
                d.network.setChecked(copy)
                d.table.item(0, 4).setText("fr")
                self.assertEqual("modifié sur une copie" in d.message.text(), copy)
                b = BatchFixDialog(self.win, [self.media(name)] * 2, "[]", True)
                b.opts["audio_lang"][0].setChecked(True)
                b.opts["audio_lang"][1].setText("fr")
                b.update_preview()
                self.assertEqual("à copier" in b.message.text(), copy)
                r = self.run_fix(d)
                self.assertEqual((r["ok"], r["errors"]), (1, []))
                torrent, data, _ = links[name]
                self.assertEqual(torrent.read_bytes() == data, copy)   # sans copie, le torrent est modifié
            self.assertFalse(MainWindow().config["network_copy"])      # choix conservé
        finally:
            fixer.is_network, fixer.os.stat = real_net, real_stat
            fixdialogs._FixDialog.network_copy = True
        self.assertEqual({p.name for p in self.root.iterdir()}, {"N.mkv", "O.mkv"})
        self.assertFalse(fixer.is_network(str(self.root)))

    def test_progress(self):
        make(self.root / "P.mkv", [("und", "0", "")])
        make(self.root / "Q.mkv", [("fre", "0", ""), ("fre", "0", "")])
        make(self.root / "R.mkv", [("und", "0", "")])
        for n in ("P.mkv", "Q.mkv"):                       # bourrage : pour avoir plusieurs étapes
            big = self.root / "bruit.mkv"
            subprocess.run([find_tool("ffmpeg"), "-v", "error", "-y", "-i", str(self.root / n), "-f", "lavfi", "-t", "60",
                            "-i", "anoisesrc=r=48000", "-map", "0", "-map", "1", "-c", "copy", "-c:a:%d" % (1 if n[0] == "P" else 2),
                            "pcm_s24le", str(big)], check=True)
            os.replace(big, self.root / n)
        self.linked("P.mkv")
        self.open()
        jobs = [(self.media("P.mkv"), {"name": None, "edits": {("audio", 1): {"lang": "fr"}}, "remove": set(), "add": []}),
                (self.media("Q.mkv"), {"name": None, "edits": {}, "remove": {("audio", 2)}, "add": []}),
                (self.media("R.mkv"), {"name": None, "edits": {("audio", 1): {"lang": "fr"}}, "remove": set(), "add": []})]
        seen, bars, start = [], [], self.win.on_fix_progress
        self.win.on_fix_progress = lambda *a: (seen.append(a), start(*a), bars.append(self.win.progress.value()))
        self.win.start_fix(jobs, TOOLS, False, False)
        self.wait()
        self.assertEqual(self.win.last_fix["ok"], 3, self.win.last_fix)
        overall = [a[4] for a in seen]
        self.assertEqual(overall, sorted(overall))
        self.assertEqual([a[0] for a in seen if a[3] == ""], [0, 1, 2])
        self.assertTrue(any(a[0] == 0 and a[3] == "copie" for a in seen), seen)
        self.assertTrue(any(a[0] == 1 and a[3] == "vérification" for a in seen), seen)
        self.assertGreater(overall[-1], 0.7)
        self.assertEqual(bars, [int(x * 1000) for x in overall])
        # Avancement transmis par mkvmerge lui-même
        steps = []
        code, out = fixer._run([sys.executable, "-c", "import time\nfor i in (10, 60):\n print(f'#GUI#progress {i}%', flush=True); "
                                "time.sleep(.5)\nprint('#GUI#error Disque plein')"], None, steps.append)
        self.assertEqual((code, out, sorted(set(steps))), (0, "Disque plein", [0.1, 0.6]))
        with self.assertRaises(fixer.Skipped):
            fixer._run([sys.executable, "-c", "import time; time.sleep(30)"], lambda: True)

    def test_queue(self):
        names = ["1.mkv", "2.mkv", "3.mkv", "4.mkv"]
        for n in names:
            make(self.root / n, [("und", "0", "")])
        self.open()
        win = self.win
        lang = lambda n, code: [(self.media(n), {"name": n.replace(".mkv", "b.mkv"), "edits": {("audio", 1): {"lang": code}},
                                                 "remove": set(), "add": []})]
        go = lambda n, code: win.start_fix(lang(n, code), TOOLS, True, False)

        def menu():
            m = QMenu()
            win.fill_queue_menu(m)
            return m, {a.text(): a for a in m.actions()}
        win.view_filter.setCurrentIndex(win.view_filter.findData("all"))
        go("1.mkv", "fr")
        self.assertTrue(win.queue_btn.isHidden())
        go("2.mkv", "en")
        go("3.mkv", "de")
        go("4.mkv", "es")
        self.assertEqual((win.queue_btn.text(), win.queue_btn.isHidden()), ("3 en attente", False))
        self.assertEqual({Path(p).name for p in win.fix_pending()}, set(names))
        win.table.selectRow(0)
        self.assertTrue(win.fix_btn.isEnabled())                 # utilisable pendant la correction
        with mock.patch("medianc.ui.QMessageBox.information") as info, mock.patch("medianc.ui.EditDialog") as dialog:
            win.fix_selection()                                  # même fichier : refusé
        self.assertEqual((info.call_count, dialog.call_count), (1, 0))
        _m, actions = menu()
        actions["Retirer : 3.mkv"].trigger()
        self.assertEqual(win.queue_btn.text(), "2 en attente")
        self.wait()
        r = win.last_fix
        self.assertEqual((r["ok"], r["errors"], r["cancelled"], len(r["renamed"])), (3, [], 0, 3))
        self.assertEqual({p.name for p in self.root.iterdir()}, {"1b.mkv", "2b.mkv", "3.mkv", "4b.mkv"})
        self.assertEqual([self.media(n)["tracks"][1]["lang"] for n in ("1b.mkv", "2b.mkv", "4b.mkv")], ["fr", "en", "es"])
        self.assertTrue(win.queue_btn.isHidden())
        # Une erreur n'arrête pas la file, et le bilan est cumulé.
        (self.root / "1b.mkv").write_bytes(b"change")
        go("1b.mkv", "it")
        go("2b.mkv", "it")
        self.wait()
        self.assertEqual((win.last_fix["ok"], len(win.last_fix["errors"])), (1, 1))
        # Arrêter vide la file ; fermer demande confirmation.
        go("3.mkv", "it")
        go("4b.mkv", "it")
        with mock.patch("medianc.ui.QMessageBox.question", return_value=QMessageBox.No):
            self.assertFalse(win.close())
        self.assertEqual(len(win.fix_queue), 1)
        win.toggle_scan()
        self.wait()
        self.assertEqual((win.last_fix["cancelled"], win.fix_queue), (1, []))
        self.assertIn("1 en attente annulé", win.status.text())
        self.assertTrue((self.root / "4b.mkv").exists())
        for w in self.app.topLevelWidgets():
            if w.metaObject().className() == "QMessageBox":
                w.close()

    def test_remaining(self):
        self.assertEqual(remaining(1, 0.5), "")
        self.assertEqual(remaining(60, 0.005), "")
        self.assertEqual(remaining(10, 0.5), "moins d'une minute restante")
        self.assertEqual(remaining(600, 0.5), "environ 10 min restantes")
        self.assertEqual(remaining(3900, 0.5), "environ 1 h 05 restantes")

    def test_hardlink_failures(self):
        make(self.root / "M.mkv", [("und", "0", "")])
        torrent, data, _ = self.linked("M.mkv")
        self.open()
        change = {"name": None, "edits": {("audio", 1): {"lang": "fr"}}, "remove": set(), "add": []}
        stop = fixer.Fixer(TOOLS, stopped=lambda: True)
        with self.assertRaises(fixer.Skipped):
            stop.apply(self.media("M.mkv"), change)
        real_run, real_disk = fixer._run, fixer.shutil.disk_usage
        try:
            fixer._run = lambda cmd, *_: (2, "erreur simulée")
            with self.assertRaisesRegex(fixer.FixError, "simulée"):
                fixer.Fixer(TOOLS).apply(self.media("M.mkv"), change)
            fixer.shutil.disk_usage = lambda _p: type("U", (), {"free": 1000})
            with self.assertRaisesRegex(fixer.FixError, "Espace disque"):
                fixer.Fixer(TOOLS).apply(self.media("M.mkv"), change)
        finally:
            fixer._run, fixer.shutil.disk_usage = real_run, real_disk
        self.assertEqual([p.name for p in self.root.iterdir()], ["M.mkv"])
        self.assertEqual((torrent.read_bytes(), torrent.stat().st_nlink), (data, 2))

    def test_interrupted_remux(self):
        make(self.root / "H.mkv", [("fre", "0", ""), ("fre", "0", "")])
        self.open()
        before = (self.root / "H.mkv").read_bytes()
        f = fixer.Fixer(TOOLS)
        real = fixer._run
        fixer._run = lambda cmd, *_: (real(cmd), (2, "disque plein"))[1]
        try:
            with self.assertRaises(fixer.FixError):
                f.apply(self.media("H.mkv"), {"name": None, "edits": {}, "remove": {("audio", 2)}, "add": []})
        finally:
            fixer._run = real
        self.assertEqual([p.name for p in self.root.iterdir()], ["H.mkv"])
        self.assertEqual((self.root / "H.mkv").read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
