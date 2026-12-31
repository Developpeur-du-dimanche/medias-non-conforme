"""Test de bout en bout avec de vrais fichiers générés par ffmpeg.
Lancer : .venv\\Scripts\\python -m unittest discover tests"""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).parent.parent))
TMP = tempfile.TemporaryDirectory()
os.environ["MEDIANC_DATA"] = os.path.join(TMP.name, "data")

from PySide6.QtCore import QPoint, Qt, QUrl  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QMenu  # noqa: E402
from medianc import report, rules  # noqa: E402
from medianc.fixdialogs import EditDialog  # noqa: E402
from medianc.probe import find_tool  # noqa: E402
from medianc.ui import MainWindow, ResultModel, make_app  # noqa: E402


def make(path, audio=(), subs=()):
    """audio/subs : [(langue, disposition, titre)]"""
    srt = Path(TMP.name, "s.srt")
    srt.write_text("1\n00:00:00,000 --> 00:00:00,500\nok\n", "utf-8")
    cmd = [find_tool("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i", "color=s=64x64:d=0.5",
           "-f", "lavfi", "-i", "anullsrc=d=0.5", "-i", str(srt), "-map", "0"]
    meta = []
    for spec, src, items in (("a", "1", audio), ("s", "2", subs)):
        for i, (lang, disp, title) in enumerate(items):
            cmd += ["-map", src]
            meta += [f"-metadata:s:{spec}:{i}", f"language={lang}", f"-metadata:s:{spec}:{i}", f"title={title}",
                     f"-disposition:{spec}:{i}", disp]
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(cmd + meta + ["-shortest", str(path)], check=True)


class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = make_app()
        r = cls.root = Path(TMP.name, "médias")
        make(r / "Film [].mkv", [("fre", "default", "")])
        make(r / "sub/undef.mkv", [("und", "default", "")], [("und", "0", "")])
        make(r / "sub/dup.mkv", [("fre", "0", "VFF"), ("fra", "0", "VFQ"), ("eng", "0", "")],
             [("fre", "forced", ""), ("fre", "forced", ""), ("fre", "0", "")])
        make(r / "ok & été.mkv", [("fre", "default", ""), ("fre", "comment", "")],
             [("fre", "forced", ""), ("fre", "0", ""), ("fre", "hearing_impaired", "")])
        make(r / "regions.mkv", [("fre", "0", ""), ("fre", "0", "")])
        if find_tool("mkvpropedit"):
            subprocess.run([find_tool("mkvpropedit"), str(r / "regions.mkv"), "--edit", "track:a1", "--set",
                            "language=fr-FR", "--edit", "track:a2", "--set", "language=fr-CA"],
                           check=True, capture_output=True)
        (r / "corrompu.mkv").write_bytes(b"xx" * 500)
        cls.win = MainWindow()
        cls.win.path.setText(str(r))
        cls.scan()

    @classmethod
    def tearDownClass(cls):
        Path(os.environ["MEDIANC_DATA"], "config.json").unlink(missing_ok=True)   # filtres conservés : pas pour les autres modules

    @classmethod
    def scan(cls):
        cls.win.toggle_scan()
        end = time.time() + 60
        while cls.win.thread and time.time() < end:
            cls.app.processEvents()
            time.sleep(0.01)
        assert cls.win.thread is None
        assert not cls.win.last_scan["fatal"], cls.win.last_scan["fatal"]

    def ids(self, name):
        return {i[0] for p, iss in self.win.issues.items() if Path(p).name == name for i in iss}

    def test_1_builtin(self):
        self.assertEqual(self.ids("Film [].mkv"), {"name_contains"})
        self.assertEqual(self.ids("undef.mkv"), {"audio_no_lang", "sub_no_lang"})
        self.assertEqual(self.ids("dup.mkv"), {"audio_dup", "sub_dup"})
        self.assertEqual(self.ids("ok & été.mkv"), set())
        self.assertEqual(self.ids("corrompu.mkv"), {"unreadable"})

    @unittest.skipUnless(find_tool("mkvmerge") and find_tool("mkvpropedit"), "MKVToolNix absent")
    def test_2_regions(self):
        self.assertEqual(self.ids("regions.mkv"), set())
        self.win.config["rules"]["builtin"]["audio_dup"]["params"]["ignore_region"] = True
        self.win.reevaluate()
        self.assertEqual(self.ids("regions.mkv"), {"audio_dup"})
        self.win.config["rules"]["builtin"]["audio_dup"]["params"]["ignore_region"] = False
        self.win.reevaluate()

    def test_3_custom(self):
        m = next(m for m in self.win.medias.values() if m["name"] == "dup.mkv")
        rule = {"id": "x", "label": "x", "enabled": True, "scope": "audio", "match": "all", "conditions": [
            {"field": "lang", "op": "eq", "value": "fre"}, {"field": "title", "op": "contains", "value": "vfq"}]}
        self.assertEqual(len(rules.check_custom(rule, m)), 1)
        rule.update(scope="file", conditions=[{"field": "nb_audio", "op": "ge", "value": "3"}])
        self.assertEqual(len(rules.check_custom(rule, m)), 1)
        self.assertTrue(rules.validate_condition("file", {"field": "nb_audio", "op": "ge", "value": "z"}))

    def test_4_export(self):
        for kind, fn in (("csv", lambda p, r: report.export_csv(p, r)),
                         ("html", lambda p, r: report.export_html(p, r, "racine", 6))):
            out = Path(TMP.name, "r." + kind)
            fn(out, self.win.model.rows)
            self.assertIn("Film [].mkv", out.read_text("utf-8-sig"))

    def test_5_rescan(self):
        self.scan()
        s = self.win.last_scan
        self.assertEqual((s["new"], s["modified"], s["removed"]), (0, 0, []))
        make(self.root / "ajout.mkv", [("und", "0", "")])
        make(self.root / "sub/undef.mkv", [("fre", "default", ""), ("eng", "0", "")])
        (self.root / "Film [].mkv").unlink()
        self.scan()
        s = self.win.last_scan
        self.assertEqual((s["new"], s["modified"], len(s["removed"])), (1, 1, 1))
        self.assertEqual(self.ids("undef.mkv"), set())
        self.assertNotIn("Film [].mkv", {m["name"] for m in self.win.medias.values()})
        # Nouvelle fenêtre : tout est rechargé sans scan.
        again = MainWindow()
        self.assertEqual(set(again.medias), set(self.win.medias))
        self.assertEqual(again.medias[str(self.root / "ajout.mkv")]["status"], "nouveau")
        if os.environ.get("SHOT"):
            again.show()
            again.table.selectRow(2)
            self.app.processEvents()
            again.grab().save(os.environ["SHOT"])

    def test_5b_size_and_date(self):
        w, m = MainWindow(), ResultModel
        w.view_filter.setCurrentIndex(w.view_filter.findData("all"))
        path = str(self.root / "sub/dup.mkv")
        st = os.stat(path)
        self.assertEqual((w.medias[path]["size"], w.medias[path]["mtime"]), (st.st_size, st.st_mtime_ns))
        self.assertEqual(self.win.medias[path]["mtime"], st.st_mtime_ns)
        day = 86400 * 10 ** 9
        base = 1_700_000_000 * 10 ** 9
        sizes = [9 << 20, 8 << 30, 10 << 20, 12 << 30, 0]           # triés comme du texte, ils seraient en désordre
        w.medias = {str(i): {**w.medias[path], "path": str(i), "name": str(i), "size": s, "mtime": base + d * day}
                    for i, (s, d) in enumerate(zip(sizes, (40, 3, 0, 700, 20)))}
        w.reevaluate()
        names = lambda: "".join(w.proxy.index(r, 0).data() for r in range(w.proxy.rowCount()))
        w.table.sortByColumn(m.SIZE, Qt.AscendingOrder)
        self.assertEqual(names(), "40213")
        self.assertEqual([w.proxy.index(r, m.SIZE).data() for r in range(5)],
                         ["0 Mo", "9 Mo", "10 Mo", "8,00 Go", "12,00 Go"])
        w.table.sortByColumn(m.DATE, Qt.DescendingOrder)
        self.assertEqual(names(), "30412")
        self.assertRegex(w.proxy.index(0, m.DATE).data(), r"^\d\d/\d\d/2025 \d\d:\d\d$")
        w.table.sortByColumn(0, Qt.DescendingOrder)
        self.assertEqual(names(), "43210")
        header = w.table.horizontalHeader()
        self.assertEqual([header.logicalIndex(i) for i in range(8)], [0, m.SIZE, m.DATE, 1, 2, 3, m.TAGS, m.FOLDER])
        if os.environ.get("SHOT_LIST"):
            w.show()
            self.app.processEvents()
            w.grab().save(os.environ["SHOT_LIST"])
        w.close()

    def test_5c_recent(self):
        w = MainWindow()
        base = next(iter(w.medias.values()))
        ages = {"heure": 1 / 24, "trois": 3, "vingt": 20, "vieux": 400}
        w.medias = {n: {**base, "path": n, "name": n, "mtime": time.time_ns() - int(d * 86400) * 10 ** 9}
                    for n, d in ages.items()}
        w.medias["inconnu"] = {k: v for k, v in {**base, "path": "inconnu", "name": "inconnu"}.items() if k != "mtime"}
        w.view_filter.setCurrentIndex(w.view_filter.findData("bad"))
        w.reevaluate()

        def since(days):
            w.date_filter.setCurrentIndex(w.date_filter.findData(days))
            w.date_filter.activated.emit(w.date_filter.currentIndex())
            return {m["name"] for m, _ in w.model.rows}
        self.assertEqual(since(1), {"heure"})
        self.assertEqual(w.view_filter.currentData(), "all")
        self.assertEqual(since(30), {"heure", "trois", "vingt"})
        self.assertEqual(since(0), set(w.medias))
        self.assertEqual(since(7), {"heure", "trois"})
        for i, n in enumerate(ages):                                # tri par nombre de problèmes
            w.issues[n] = [("x", "x", "x")] * (i * 6)
        since(0)
        w.show()
        self.app.processEvents()
        header = w.table.horizontalHeader()
        click = lambda c: QTest.mouseClick(header.viewport(), Qt.LeftButton, pos=QPoint(
            header.sectionViewportPosition(c) + 20, header.height() // 2))
        counts = lambda: [w.proxy.index(r, 2).data() for r in range(w.proxy.rowCount())]
        click(2)
        self.assertEqual(counts(), sorted(counts(), reverse=True))
        self.assertEqual(counts()[0], 18)
        click(2)
        self.assertEqual(counts(), sorted(counts()))
        since(7)
        w.close()
        again = MainWindow()                                        # conservé à la fermeture
        self.assertEqual(again.date_filter.currentData(), 7)
        again.date_filter.setCurrentIndex(0)
        again.save_config()

    def test_6_ignore(self):
        w, dup = self.win, str(self.root / "sub/dup.mkv")
        names = lambda: {w.model.rows[i][0]["name"] for i in range(w.model.rowCount())}

        def view(key, rid=None):
            w.view_filter.setCurrentIndex(w.view_filter.findData(key))
            w.rule_filter.setCurrentIndex(w.rule_filter.findData(rid) if rid else 0)
            return names()

        def select(*wanted):
            w.table.clearSelection()
            for r in range(w.proxy.rowCount()):
                if w.proxy.index(r, 0).data() in wanted:
                    w.table.setCurrentIndex(w.proxy.index(r, 0))
            if len(wanted) > 1:
                w.table.selectAll()

        def menu():
            m = QMenu()
            w.fill_ignore_menu(m)
            return m, {a.text(): a for a in m.actions() if a.isEnabled() and a.text()}
        self.assertEqual(view("ignored"), set())
        self.assertEqual(view("bad"), {"dup.mkv", "ajout.mkv", "corrompu.mkv"})
        select("dup.mkv")
        w.detail.anchorClicked.emit(QUrl("ignore:audio_dup"))              # lien du panneau de détails
        self.app.processEvents()
        self.assertEqual(self.ids("dup.mkv"), {"sub_dup"})
        self.assertIn("Ne plus ignorer", w.detail.toPlainText())
        self.assertEqual(view("bad", "audio_dup"), set())
        self.assertEqual(view("ignored", "audio_dup"), {"dup.mkv"})
        self.assertEqual(view("ignored", "sub_dup"), set())
        view("bad")
        select("dup.mkv", "ajout.mkv", "corrompu.mkv")
        _m, actions = menu()
        actions["Tous ces problèmes"].trigger()
        self.assertEqual(names(), set())
        self.assertEqual(view("ignored"), {"dup.mkv", "ajout.mkv", "corrompu.mkv"})
        self.assertEqual(w.ignored.data[str(self.root / "ajout.mkv")], {"audio_no_lang"})   # rien de plus que l'existant
        self.assertEqual(view("ignored", "unreadable"), {"corrompu.mkv"})
        self.assertIn("3 avec problèmes ignorés", w.status.text())
        if os.environ.get("SHOT_IGNORE"):
            view("ignored")
            w.show()
            select("dup.mkv")
            self.app.processEvents()
            w.grab().save(os.environ["SHOT_IGNORE"])
            m, _ = menu()
            m.popup(w.pos())
            self.app.processEvents()
            m.grab().save(os.environ["SHOT_IGNORE"].replace(".png", "-menu.png"))
            m.close()
        self.scan()                                                         # un scan ne fait rien réapparaître
        self.assertEqual(self.ids("dup.mkv"), set())
        d = EditDialog(w, w.medias[dup], [], True)                          # le choix suit le renommage
        d.name.setText("dup2")
        w.start_fix(d.jobs(), {k: find_tool(k) for k in ("ffprobe", "mkvmerge", "mkvpropedit")}, True, True)
        end = time.time() + 60
        while w.thread and time.time() < end:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertEqual(w.last_fix["ok"], 1)
        again = MainWindow()                                                # et il est conservé
        path = str(self.root / "sub/dup2.mkv")
        self.assertEqual((again.issues[path], {i[0] for i in again.hidden[path]}), ([], {"audio_dup", "sub_dup"}))
        view("ignored")
        select("dup2.mkv")
        _m, actions = menu()
        next(a for t, a in actions.items() if t.startswith("Audios")).trigger()
        self.assertEqual(self.ids("dup2.mkv"), {"audio_dup"})


if __name__ == "__main__":
    unittest.main()
