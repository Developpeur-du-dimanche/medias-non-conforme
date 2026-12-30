"""Balayage de la vidéo : entrelacé ou progressif."""
import os
import subprocess
import unittest
from pathlib import Path

from test_app import TMP
from medianc import rules
from medianc.probe import find_tool, probe, video_scan
from medianc.ui import MainWindow, make_app

CODECS = {
    "h264i": ["-c:v", "libx264", "-flags", "+ildct+ilme", "-x264opts", "tff=1"],
    "h264p": ["-c:v", "libx264"],
    "mpeg2i": ["-c:v", "mpeg2video", "-flags", "+ildct+ilme"],
    "hevci": ["-c:v", "libx265", "-x265-params", "interlace=tff:log-level=none"],
    "hevcp": ["-c:v", "libx265", "-x265-params", "log-level=none"],
}


class Scan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        make_app()
        cls.medias = {}
        for name, args in CODECS.items():
            f = Path(TMP.name, name + ".mkv")
            subprocess.run([find_tool("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=320x240:d=1:r=50",
                            "-vf", "interlace" if name.endswith("i") else "null", "-pix_fmt", "yuv420p", *args, str(f)],
                           check=True)
            cls.medias[name] = probe(f, f.stat().st_size, find_tool("ffprobe"))

    @classmethod
    def tearDownClass(cls):
        Path(os.environ["MEDIANC_DATA"], "config.json").unlink(missing_ok=True)

    def test_probe(self):
        self.assertEqual({n: m["tracks"][0]["scan"] for n, m in self.medias.items()},
                         {n: "interlaced" if n.endswith("i") else "progressive" for n in CODECS})
        for order, wanted in (("tt", "interlaced"), ("bb", "interlaced"), ("tb", "interlaced"), ("bt", "interlaced"),
                              ("progressive", "progressive")):
            self.assertEqual(video_scan({"field_order": order}, "", "absent"), wanted)
        self.assertEqual(video_scan({"index": 0}, "absent.mkv", find_tool("ffprobe")), "")

    def test_rules(self):
        rule = {"scope": "video", "match": "all", "conditions": [{"field": "scan", "op": "contains", "value": "Entrelace"}]}
        for name, m in self.medias.items():
            hit = name.endswith("i")
            self.assertEqual(bool(rules._interlaced(m, {})), hit, name)
            self.assertEqual(bool(rules.check_custom(rule, m)), hit, name)
        old = {"error": "", "tracks": [{k: v for k, v in self.medias["h264i"]["tracks"][0].items() if k != "scan"}]}
        self.assertEqual((rules._interlaced(old, {}), rules.check_custom(rule, old)), ([], []))   # lu avant l'ajout
        self.assertTrue(rules.has_scan(old, "unknown"))
        self.assertEqual(rules.video_text(old["tracks"][0]), "320×240")

    def test_filter(self):
        w = MainWindow()
        for m in self.medias.values():
            w.arr.attach(m)
        w.medias = {m["path"]: m for m in self.medias.values()}
        w.view_filter.setCurrentIndex(w.view_filter.findData("bad"))
        w.reevaluate()

        def choose(key):
            w.scan_filter.setCurrentIndex(w.scan_filter.findData(key))
            w.scan_filter.activated.emit(w.scan_filter.currentIndex())
            return {Path(m["name"]).stem for m, _ in w.model.rows}
        self.assertEqual(choose("interlaced"), {"h264i", "mpeg2i", "hevci"})
        self.assertEqual(w.view_filter.currentData(), "all")
        if os.environ.get("SHOT_SCAN"):
            w.show()
            w.table.selectRow(0)
            make_app().processEvents()
            w.grab().save(os.environ["SHOT_SCAN"])
        self.assertEqual(choose("progressive"), {"h264p", "hevcp"})
        self.assertEqual(choose("unknown"), set())
        self.assertEqual(len(choose("")), 5)
        choose("interlaced")
        w.save_config()
        self.assertEqual(MainWindow().scan_filter.currentData(), "interlaced")   # conservé à la fermeture


if __name__ == "__main__":
    unittest.main()
