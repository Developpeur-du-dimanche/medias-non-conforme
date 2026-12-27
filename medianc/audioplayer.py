"""Fenêtre d'écoute : changer de piste garde la position, pour comparer les langues."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton, QSlider, QStyle, QVBoxLayout)

from . import audio, languages
from .probe import find_tool
from .rules import flags_text, tracks
from .subviewer import clock


class SeekSlider(QSlider):
    """Un clic va directement à l'endroit visé."""

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.setSliderDown(True)
            self._follow(event)
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.isSliderDown():
            self._follow(event)

    def mouseReleaseEvent(self, event):
        if self.isSliderDown():
            self.setSliderDown(False)  # émet sliderReleased

    def _follow(self, event):
        value = QStyle.sliderValueFromPosition(self.minimum(), self.maximum(),
                                               int(event.position().x()), self.width())
        self.setSliderPosition(value)


class AudioDialog(QDialog):
    last_volume = 70

    def __init__(self, parent, media, ffmpeg, n=1):
        super().__init__(parent)
        self.setWindowTitle(f"Écouter : {media['name']}")
        self.setMinimumWidth(680)
        self.media, self.ffmpeg, self.player = media, ffmpeg, None
        self.audios = tracks(media, "audio")
        self.length = int(media["duration"])
        # Le début est souvent muet (logos) : commencer un peu plus loin.
        self.position = media["duration"] * 0.1 if media["duration"] > 60 else 0.0

        lay = QVBoxLayout(self)
        self.combo = QComboBox()
        for t in self.audios:
            parts = [f"n°{t['n']}", languages.name(t["lang"]) or t["lang"] or "sans langue", t["title"],
                     flags_text(t), t["codec"], f"{t['channels']} canaux"]
            self.combo.addItem(" · ".join(x for x in parts if x))
        self.combo.setCurrentIndex(n - 1)
        lay.addWidget(self.combo)

        line = QHBoxLayout()
        self.slider = SeekSlider(Qt.Horizontal)
        self.slider.setRange(0, max(1, self.length))
        self.slider.setPageStep(30)
        self.time = QLabel()
        line.addWidget(self.slider, 1)
        line.addWidget(self.time)
        lay.addLayout(line)

        controls = QHBoxLayout()
        self.play_btn = QPushButton("Pause", default=True)
        self.play_btn.setMinimumWidth(90)
        self.play_btn.clicked.connect(self.toggle)
        for text, seconds in (("−30 s", -30), ("−10 s", -10), (None, 0), ("+10 s", 10), ("+30 s", 30)):
            if text is None:
                controls.addWidget(self.play_btn)
                continue
            b = QPushButton(text, autoDefault=False)
            b.clicked.connect(lambda _=False, s=seconds: self.play(self.position + s))
            controls.addWidget(b)
        controls.addStretch()
        controls.addWidget(QLabel("Volume"))
        self.volume = QSlider(Qt.Horizontal, minimum=0, maximum=100, value=AudioDialog.last_volume)
        self.volume.setFixedWidth(120)
        self.volume.valueChanged.connect(self.set_volume)
        controls.addWidget(self.volume)
        lay.addLayout(controls)
        self.info = QLabel("Changer de piste garde la position : pratique pour comparer les langues.",
                           objectName="dim", wordWrap=True)
        self.info.setTextFormat(Qt.PlainText)
        lay.addWidget(self.info)

        self.combo.currentIndexChanged.connect(lambda: self.play(self.position))
        self.slider.sliderMoved.connect(self.show_time)
        self.slider.sliderReleased.connect(lambda: self.play(self.slider.value()))
        self.slider.actionTriggered.connect(self._keyboard)
        self.timer = QTimer(self, interval=200)
        self.timer.timeout.connect(self.tick)
        self.timer.start()
        self.play(self.position)

    def _keyboard(self, action):
        if not self.slider.isSliderDown() and action != QSlider.SliderMove.value:
            QTimer.singleShot(0, lambda: self.play(self.slider.value()))

    def play(self, position):
        self.stop()
        self.position = min(max(0.0, position), max(0.0, self.media["duration"] - 1))
        track = self.audios[self.combo.currentIndex()]
        cmd = audio.command(self.ffmpeg, self.media["path"], track["n"], self.position)
        self.player = audio.Player(cmd, self.position, self.volume.value(), self)
        self.player.ended.connect(lambda e, p=self.player: self.finished(e) if p is self.player else None)
        self.player.start()
        self.play_btn.setText("Pause")
        self.tick()

    def toggle(self):
        if not self.player:
            self.play(0 if self.position >= self.media["duration"] - 2 else self.position)
            return
        self.player.paused = not self.player.paused
        self.play_btn.setText("Lecture" if self.player.paused else "Pause")

    def finished(self, error):
        self.tick()
        self.stop()
        self.play_btn.setText("Lecture")
        if error:
            self.info.setText(f"Lecture impossible : {error}")

    def set_volume(self, value):
        AudioDialog.last_volume = value
        if self.player:
            self.player.volume = value

    def show_time(self, seconds):
        self.time.setText(f"{clock(seconds)} / {clock(self.length)}")

    def tick(self):
        if self.player:
            self.position = self.player.position
        if not self.slider.isSliderDown():
            self.slider.setValue(int(self.position))
            self.show_time(self.position)

    def stop(self):
        if self.player:
            player, self.player = self.player, None
            player.stop()
            player.deleteLater()

    def done(self, result):
        self.timer.stop()
        self.stop()
        super().done(result)


def listen(parent, media, n=1):
    ffmpeg = find_tool("ffmpeg")
    if not ffmpeg:
        QMessageBox.critical(parent, "ffmpeg introuvable", "Installez FFmpeg et ajoutez-le au PATH.")
        return
    dialog = AudioDialog(parent, media, ffmpeg, n)
    dialog.exec()
    dialog.deleteLater()
