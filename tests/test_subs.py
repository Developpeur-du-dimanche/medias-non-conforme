"""Visionneuse : pistes texte et PGS synthétique."""
import os
import struct
import subprocess
import time
import unittest
from pathlib import Path

from test_app import TMP
from medianc import subtitles
from medianc.probe import find_tool, probe
from medianc.subviewer import SubtitleDialog, render
from medianc.ui import make_app

SRT = """1
00:00:01,000 --> 00:00:02,000
<i>Première</i> ligne
Deuxième ligne

2
00:00:03,000 --> 00:00:04,500
{\\an8}42

3
00:01:05,000 --> 00:01:06,000
Fin é
"""


def seg(time_s, kind, data):
    return b"PG" + struct.pack(">IIBH", int(time_s * 90000), 0, kind, len(data)) + data


def pgs():
    """Un rectangle blanc 40x10 de 1 à 3 s (avec un point de reprise à 2 s), puis un autre à 5 s."""
    def show(t, state, h):
        line = b"\x00\xa8\x01\x00\x00"  # 40 pixels de couleur 1, fin de ligne
        rle = line * h
        return (seg(t, 0x16, struct.pack(">HHBHBBBB", 1920, 1080, 16, 0, state, 0, 0, 1)
                    + struct.pack(">HBBHH", 0, 0, 0, 100, 900))
                + seg(t, 0x17, struct.pack(">BBHHHH", 1, 0, 100, 900, 40, h))
                + seg(t, 0x14, bytes([0, 0, 1, 235, 128, 128, 255]))
                + seg(t, 0x15, struct.pack(">HBB", 0, 0, 0xC0) + (len(rle) + 4).to_bytes(3, "big")
                      + struct.pack(">HH", 40, h) + rle)
                + seg(t, 0x80, b""))

    def hide(t):
        return (seg(t, 0x16, struct.pack(">HHBHBBBB", 1920, 1080, 16, 0, 0, 0, 0, 0))
                + seg(t, 0x17, struct.pack(">BBHHHH", 1, 0, 100, 900, 40, 10)) + seg(t, 0x80, b""))
    return show(1, 0x80, 10) + show(2, 0x40, 10) + hide(3) + show(5, 0x80, 20) + hide(6)


class Subs(unittest.TestCase):
    def test_parsers_by_small_chunks(self):
        for parser, data, n in ((subtitles.SrtParser(), SRT.encode(), 3), (subtitles.PgsParser(), pgs(), 2)):
            cues = [c for i in range(0, len(data), 7) for c in parser.feed(data[i:i + 7])] + parser.finish()
            self.assertEqual(len(cues), n)

    def test_viewer(self):
        app = make_app()
        srt, sup, mkv = (Path(TMP.name, n) for n in ("v.srt", "v.sup", "vue.mkv"))
        srt.write_text(SRT, "utf-8")
        sup.write_bytes(pgs())
        subprocess.run([find_tool("ffmpeg"), "-v", "error", "-y", "-copyts", "-i", str(srt), "-i", str(sup), "-i", str(srt),
                        "-map", "0", "-map", "1", "-map", "2", "-c:s:0", "srt", "-c:s:1", "copy", "-c:s:2", "ass",
                        str(mkv)], check=True)
        media = probe(str(mkv), mkv.stat().st_size, find_tool("ffprobe"))
        self.assertEqual([t["codec"] for t in media["tracks"]], ["subrip", subtitles.PGS, "ass"])
        d = SubtitleDialog(None, media, find_tool("ffmpeg"), 1)
        d.show()
        d.compare.setChecked(True)

        def wait(*panes):
            end = time.time() + 20
            while any("Lecture" in p.info.text() for p in panes) and time.time() < end:
                app.processEvents()
                time.sleep(0.01)
        wait(d.left, d.right)
        self.assertEqual([c["text"] for c in d.left.model.rows], ["Première ligne\nDeuxième ligne", "42", "Fin é"])
        d.right.combo.setCurrentIndex(2)
        wait(d.right)
        self.assertEqual([c["text"] for c in d.right.model.rows], [c["text"] for c in d.left.model.rows])
        d.right.combo.setCurrentIndex(1)
        wait(d.right)
        rows = d.right.model.rows
        self.assertEqual([(round(c["start"]), round(c["end"])) for c in rows], [(1, 3), (5, 6)])
        image = render(rows[1]).toImage()
        self.assertEqual((image.width(), image.height()), (40, 20))
        self.assertGreater(image.pixelColor(20, 10).red(), 250)
        d.left.located.emit(5.2)
        self.assertEqual(d.right.table.currentIndex().row(), 1)
        if os.environ.get("SHOT_SUBS"):
            app.processEvents()
            d.grab().save(os.environ["SHOT_SUBS"])
        d.left.combo.setCurrentIndex(2)   # fermeture pendant une lecture
        d.close()
        self.assertIsNone(d.left.reader)


if __name__ == "__main__":
    unittest.main()
