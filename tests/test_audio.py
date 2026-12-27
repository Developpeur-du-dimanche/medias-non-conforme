"""Écoute : décodage de la bonne piste, commandes du lecteur, sortie réelle (silencieuse)."""
import os
import struct
import subprocess
import time
import unittest
from pathlib import Path

from test_app import TMP
from medianc import audio
from medianc.audioplayer import AudioDialog
from medianc.probe import find_tool, probe
from medianc.ui import make_app


class FakeOut:
    """Joue 4 fois plus vite que la réalité, sans son."""
    last = None

    def __init__(self):
        self.queue, self.is_paused, self.closed, self.vol, self.next = [], False, False, None, time.monotonic()
        FakeOut.last = self

    def write(self, data):
        self.queue.append(len(data))

    def collect(self):
        if self.is_paused or not self.queue or time.monotonic() < self.next:
            return 0
        self.next = time.monotonic() + 0.025
        return self.queue.pop(0)

    def pending(self):
        return len(self.queue)

    def pause(self, on):
        self.is_paused = on

    def volume(self, v):
        self.vol = v

    def close(self):
        self.closed = True


def media(name, sources, seconds):
    f = Path(TMP.name, name)
    cmd = [find_tool("ffmpeg"), "-v", "error", "-y"]
    for s in sources:
        cmd += ["-f", "lavfi", "-t", str(seconds), "-i", s]
    for i in range(len(sources)):
        cmd += ["-map", str(i)]
    subprocess.run(cmd + ["-c:a", "ac3", str(f)], check=True)
    return probe(str(f), f.stat().st_size, find_tool("ffprobe"))


class Audio(unittest.TestCase):
    def setUp(self):
        self.app = make_app()

    def until(self, test, seconds=8):
        end = time.time() + seconds
        while not test() and time.time() < end:
            self.app.processEvents()
            time.sleep(0.005)
        self.assertTrue(test())

    def test_right_track_and_position(self):
        # Piste 2 : 440 Hz pendant 2 s puis 880 Hz
        m = media("sons.mkv", ["anullsrc", "aevalsrc='0.5*sin(2*PI*t*if(lt(t,2),440,880))'"], 4)

        def crossings(n, start):
            raw = subprocess.run(audio.command(find_tool("ffmpeg"), m["path"], n, start),
                                 capture_output=True, check=True).stdout
            left = struct.unpack(f"<{len(raw) // 2}h", raw)[0::2][4800:4800 + audio.RATE // 2]
            return sum(a < 0 <= b for a, b in zip(left, left[1:])) * 2
        self.assertEqual(crossings(1, 0), 0)
        self.assertAlmostEqual(crossings(2, 0), 440, delta=6)
        self.assertAlmostEqual(crossings(2, 2.5), 880, delta=6)

    def test_dialog(self):
        m = media("long.mkv", ["anullsrc", "anullsrc"], 100)
        real, audio.Player.output = audio.Player.output, FakeOut
        try:
            d = AudioDialog(None, m, find_tool("ffmpeg"), 2)
            d.show()
            self.assertEqual(d.combo.currentIndex(), 1)
            self.assertAlmostEqual(d.position, 10, delta=0.5)
            self.until(lambda: d.position > 10.5)
            d.volume.setValue(30)
            self.until(lambda: FakeOut.last.vol == 30)
            d.toggle()
            self.until(lambda: FakeOut.last.is_paused)
            d.tick()
            before = d.position
            time.sleep(0.2)
            d.tick()
            self.assertEqual(d.position, before)
            d.toggle()
            self.until(lambda: d.position > before)
            first = FakeOut.last
            d.combo.setCurrentIndex(0)                    # autre piste, même position
            self.assertTrue(first.closed)
            self.assertGreaterEqual(d.position, before)
            self.assertIn("0:a:0", d.player.cmd)
            d.slider.setSliderDown(True)
            d.slider.setSliderPosition(98)
            d.slider.setSliderDown(False)
            self.assertAlmostEqual(d.position, 98, delta=0.5)
            self.until(lambda: d.player is None)          # fin du fichier
            self.assertEqual(d.play_btn.text(), "Lecture")
            self.assertAlmostEqual(d.position, 100, delta=1)
            d.toggle()                                    # relance du début
            self.assertLess(d.position, 2)
            if os.environ.get("SHOT_AUDIO"):
                self.app.processEvents()
                d.grab().save(os.environ["SHOT_AUDIO"])
            d.close()
            self.assertIsNone(d.player)
            self.assertTrue(FakeOut.last.closed)

            Path(m["path"]).unlink()
            d = AudioDialog(None, m, find_tool("ffmpeg"))
            self.until(lambda: "impossible" in d.info.text())
            d.close()
        finally:
            audio.Player.output = real

    def test_real_output(self):
        try:
            audio.WaveOut().close()
        except OSError as e:
            self.skipTest(str(e))
        m = media("silence.mkv", ["anullsrc"], 1.5)
        errors = []
        p = audio.Player(audio.command(find_tool("ffmpeg"), m["path"], 1, 0), 0, 50)
        p.ended.connect(errors.append)
        begin = time.time()
        p.start()
        self.until(lambda: errors)
        p.wait()
        self.assertEqual(errors, [""])
        self.assertAlmostEqual(p.position, 1.5, delta=0.1)
        self.assertGreater(time.time() - begin, 1.2)      # joué en temps réel


if __name__ == "__main__":
    unittest.main()
