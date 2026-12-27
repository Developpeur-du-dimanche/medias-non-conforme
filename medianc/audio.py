"""Lecture d'une piste audio : ffmpeg décode en PCM, l'API waveOut de Windows joue."""
import ctypes
import subprocess
import tempfile
import time
from collections import deque
from ctypes import wintypes

from PySide6.QtCore import QThread, Signal

from .probe import _NO_WINDOW

RATE, FRAME = 48000, 4                 # stéréo 16 bits
CHUNK = RATE // 10 * FRAME             # 0,1 s
QUEUE = 5                              # avance de lecture : 0,5 s


def command(ffmpeg, path, n, start):
    return [ffmpeg, "-v", "error", "-nostdin", "-ss", f"{max(0, start):.3f}", "-i", path,
            "-map", f"0:a:{n - 1}", "-ac", "2", "-ar", str(RATE), "-f", "s16le", "pipe:1"]


class _Format(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("tag", wintypes.WORD), ("channels", wintypes.WORD), ("rate", wintypes.DWORD),
                ("bytes_per_sec", wintypes.DWORD), ("align", wintypes.WORD), ("bits", wintypes.WORD),
                ("extra", wintypes.WORD)]


class _Header(ctypes.Structure):
    _fields_ = [("data", ctypes.c_void_p), ("length", wintypes.DWORD), ("recorded", wintypes.DWORD),
                ("user", ctypes.c_size_t), ("flags", wintypes.DWORD), ("loops", wintypes.DWORD),
                ("next", ctypes.c_void_p), ("reserved", ctypes.c_size_t)]


class WaveOut:
    """Sortie audio par défaut. À n'utiliser que depuis un seul thread."""
    DONE = 1

    def __init__(self):
        self.mm = ctypes.WinDLL("winmm")
        self.handle, self.queue = ctypes.c_void_p(), deque()
        fmt = _Format(1, 2, RATE, RATE * FRAME, FRAME, 16, 0)
        if self.mm.waveOutOpen(ctypes.byref(self.handle), wintypes.UINT(0xFFFFFFFF), ctypes.byref(fmt),
                               ctypes.c_size_t(0), ctypes.c_size_t(0), wintypes.DWORD(0)):
            raise OSError("Aucune sortie audio disponible")

    def _header(self, function, header):
        return function(self.handle, ctypes.byref(header), wintypes.UINT(ctypes.sizeof(header)))

    def write(self, data):
        buffer = ctypes.create_string_buffer(data, len(data))
        header = _Header(data=ctypes.addressof(buffer), length=len(data))
        if (self._header(self.mm.waveOutPrepareHeader, header)
                or self._header(self.mm.waveOutWrite, header)):
            raise OSError("La sortie audio a été interrompue")
        self.queue.append((header, buffer))  # à garder en mémoire jusqu'à la fin de la lecture

    def collect(self):
        """Libère les blocs joués et renvoie leur taille totale."""
        played = 0
        while self.queue and self.queue[0][0].flags & self.DONE:
            header, _ = self.queue.popleft()
            self._header(self.mm.waveOutUnprepareHeader, header)
            played += header.length
        return played

    def pending(self):
        return len(self.queue)

    def pause(self, on):
        (self.mm.waveOutPause if on else self.mm.waveOutRestart)(self.handle)

    def volume(self, percent):
        v = int(0xFFFF * percent / 100)
        self.mm.waveOutSetVolume(self.handle, wintypes.DWORD(v << 16 | v))

    def close(self):
        self.mm.waveOutReset(self.handle)  # rend tous les blocs
        self.collect()
        self.mm.waveOutClose(self.handle)


class Player(QThread):
    """paused et volume peuvent être changés à tout moment ; position est en secondes."""
    ended = Signal(str)
    output = WaveOut

    def __init__(self, cmd, start, volume, parent=None):
        super().__init__(parent)
        self.cmd, self.start_at, self.volume = cmd, start, volume
        self.paused, self.played, self.process = False, 0, None

    @property
    def position(self):
        return self.start_at + self.played / (RATE * FRAME)

    def run(self):
        error = ""
        try:
            out = self.output()
            try:
                error = self._play(out)
            finally:
                out.close()
        except OSError as e:
            error = str(e)
        self.ended.emit("" if self.isInterruptionRequested() else error)

    def _play(self, out):
        paused, volume, eof = False, None, False
        with tempfile.TemporaryFile() as err:
            p = self.process = subprocess.Popen(self.cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                                stderr=err, creationflags=_NO_WINDOW)
            try:
                while not self.isInterruptionRequested():
                    if self.volume != volume:
                        volume = self.volume
                        out.volume(volume)
                    if self.paused != paused:
                        paused = self.paused
                        out.pause(paused)
                    self.played += out.collect()
                    if eof and not out.pending():
                        break
                    if eof or paused or out.pending() >= QUEUE:
                        time.sleep(0.01)
                        continue
                    data = p.stdout.read(CHUNK)
                    data = data[:len(data) // FRAME * FRAME]
                    if data:
                        out.write(data)
                    else:
                        eof = True
            finally:
                if not eof:
                    p.kill()
                p.stdout.close()
                code = p.wait()
            if eof and code:
                err.seek(0)
                lines = err.read().decode("utf-8", "replace").strip().splitlines()
                return lines[-1] if lines else f"ffmpeg : code {code}"
        return ""

    def stop(self):
        self.requestInterruption()
        if self.process and self.process.poll() is None:
            self.process.kill()  # débloque la lecture en cours
        self.wait()
