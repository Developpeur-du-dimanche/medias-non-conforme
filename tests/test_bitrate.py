"""Débit et canaux des pistes audio."""
import subprocess
import unittest
from pathlib import Path

from test_app import TMP
from medianc import rules
from medianc.probe import _bitrate, find_tool, probe
from medianc.ui import MainWindow, make_app


class Bitrate(unittest.TestCase):
    def test_sources(self):
        for stream, tags, rate in (({"bit_rate": "640000"}, {"bps": "639000"}, 640000),
                                   ({}, {"bps": "194035"}, 194035), ({}, {"bps-eng": "194035"}, 194035),
                                   ({"bit_rate": "N/A"}, {"bps": "?"}, 0), ({}, {}, 0)):
            self.assertEqual(_bitrate(stream, tags), rate, (stream, tags))

    def test_text(self):
        t = {"type": "audio", "channels": 6, "bitrate": 639600}
        self.assertEqual(rules.audio_text(t), "6 canaux · 640 kb/s")
        self.assertEqual(rules.audio_text({**t, "bitrate": 0}), "6 canaux")
        del t["bitrate"]                                       # lu avant l'ajout du débit
        self.assertEqual(rules.audio_text(t), "6 canaux")

    def test_panel(self):
        make_app()
        f = Path(TMP.name, "debit.mkv")
        subprocess.run([find_tool("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i", "color=s=64x64:d=0.5",
                        "-f", "lavfi", "-i", "anullsrc=cl=5.1:d=0.5", "-c:a", "ac3", "-b:a", "448k", str(f)], check=True)
        media = probe(f, f.stat().st_size, find_tool("ffprobe"))
        win = MainWindow()
        win.arr.attach(media)
        win.medias = {media["path"]: media}
        win.view_filter.setCurrentIndex(win.view_filter.findData("all"))
        win.reevaluate()
        win.table.selectRow(0)
        shown = [win.tracks.item(r, 6).text() for r in range(win.tracks.rowCount())]
        self.assertEqual(shown, ["64×64 · progressif", "6 canaux · 448 kb/s"])


if __name__ == "__main__":
    unittest.main()
