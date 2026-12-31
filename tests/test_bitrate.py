"""Débit et canaux des pistes audio."""
import os
import subprocess
import unittest
from pathlib import Path

from test_app import TMP
from medianc import rules
from medianc.fixdialogs import EditDialog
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

    def test_size(self):
        for rate, duration, text in ((640000, 7200, "≈ 549 Mo"), (4000000, 7200, "≈ 3,35 Go"), (64000, 1, "≈ 1 Mo"),
                                     (0, 7200, ""), (640000, 0, "")):
            self.assertEqual(rules.audio_size({"bitrate": rate}, duration), text)
        self.assertEqual(rules.audio_size({}, 7200), "")

    def test_edit_dialog(self):
        make_app()
        track = {"lang": "fr", "title": "", "flags": [], "width": 0, "height": 0}
        media = {"path": "absent.mkv", "name": "absent.mkv", "folder": "", "ext": ".mkv", "size": 1, "duration": 7200,
                 "container": "matroska,webm", "error": "", "tracks": [
                     {**track, "type": "audio", "n": 1, "codec": "truehd", "channels": 8, "bitrate": 4000000},
                     {**track, "type": "audio", "n": 2, "codec": "eac3", "channels": 6, "bitrate": 640000, "title": "VFF"},
                     {**track, "type": "audio", "n": 3, "codec": "aac", "channels": 2, "bitrate": 0},
                     {**track, "type": "subtitle", "n": 1, "codec": "subrip", "channels": 0, "bitrate": 0, "lines": 1204}]}
        d = EditDialog(None, media, [], True)
        self.assertEqual([d.table.item(r, 3).text() for r in range(4)], [
            "truehd · 8 canaux · 4000 kb/s · ≈ 3,35 Go", "eac3 · 6 canaux · 640 kb/s · ≈ 549 Mo", "aac · 2 canaux",
            "subrip · 1204 lignes"])
        d.show()
        for width in (1500, 900):
            d.resize(width, 620)
            make_app().processEvents()
            self.assertGreaterEqual(d.table.columnWidth(5), 180)    # le titre reste lisible
            if os.environ.get("SHOT_DETAILS"):
                d.grab().save(f"{os.environ['SHOT_DETAILS']}-{width}.png")
        d.close()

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
