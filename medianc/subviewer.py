"""Fenêtre de lecture des sous-titres, avec comparaison de deux pistes."""
import subprocess
import tempfile
from bisect import bisect_right

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QThread, Signal
from PySide6.QtGui import QImage, QPainter, QPixmap, QPixmapCache
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
    QSplitter, QTableView, QVBoxLayout, QWidget)

from . import subtitles
from .probe import _NO_WINDOW, find_tool
from .rules import flags_text, norm_lang, tracks

IMAGE_HEIGHT = 76


class Reader(QThread):
    """Les répliques sont réparties dans tout le fichier : on les affiche au fil de la lecture."""
    cues = Signal(list)
    ended = Signal(str)

    def __init__(self, cmd, codec, parent):
        super().__init__(parent)
        self.cmd = cmd
        self.parser = subtitles.PgsParser() if codec == subtitles.PGS else subtitles.SrtParser()

    def run(self):
        error = ""
        try:
            with tempfile.TemporaryFile() as err:
                p = subprocess.Popen(self.cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=err, creationflags=_NO_WINDOW)
                self.process = p
                try:
                    while not self.isInterruptionRequested():
                        data = p.stdout.read1(65536)
                        if not data:
                            break
                        found = self.parser.feed(data)
                        if found:
                            self.cues.emit(found)
                    found = self.parser.finish()
                    if found:
                        self.cues.emit(found)
                except BaseException:
                    p.kill()
                    raise
                finally:
                    if self.isInterruptionRequested():
                        p.kill()
                    p.stdout.close()
                    code = p.wait()
                if code:
                    err.seek(0)
                    lines = err.read().decode("utf-8", "replace").strip().splitlines()
                    error = lines[-1] if lines else f"ffmpeg : code {code}"
        except (OSError, ValueError) as e:
            error = str(e)
        self.ended.emit("" if self.isInterruptionRequested() else error)

    def stop(self):
        self.requestInterruption()
        process = getattr(self, "process", None)
        if process and process.poll() is None:
            process.kill()  # débloque la lecture en cours
        self.wait()


def clock(seconds):
    s = int(seconds)
    return f"{s // 3600}:{s // 60 % 60:02}:{s % 60:02}"


def render(cue):
    """Image PGS recadrée sur son contenu."""
    objs = cue["objects"]
    left, top = min(o[0] for o in objs), min(o[1] for o in objs)
    w, h = max(o[0] + o[2] for o in objs) - left, max(o[1] + o[3] for o in objs) - top
    if not (0 < w <= 8192 and 0 < h <= 8192):
        return QPixmap()
    colors = [subtitles.argb(cue["palette"][i]) if i in cue["palette"] else 0 for i in range(256)]
    canvas = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
    canvas.fill(Qt.transparent)
    painter = QPainter(canvas)
    for x, y, ow, oh, rle in objs:
        if ow and oh:
            data = subtitles.decode_rle(rle, ow, oh)
            image = QImage(data, ow, oh, ow, QImage.Format_Indexed8)
            image.setColorTable(colors)
            painter.drawImage(x - left, y - top, image)
    painter.end()
    return QPixmap.fromImage(canvas)


class CueModel(QAbstractTableModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.rows, self.width = [], 600

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 2

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return ("Temps", "Sous-titre")[section]

    def add(self, cues):
        n = len(self.rows)
        self.beginInsertRows(QModelIndex(), n, n + len(cues) - 1)
        self.rows += cues
        self.endInsertRows()

    def clear(self):
        self.beginResetModel()
        self.rows = []
        self.endResetModel()

    def data(self, index, role=Qt.DisplayRole):
        cue = self.rows[index.row()]
        if index.column() == 0:
            if role == Qt.DisplayRole:
                return clock(cue["start"])
            if role == Qt.ToolTipRole:
                return f"{clock(cue['start'])} → {clock(cue['end'])}"
        elif "text" in cue:
            if role in (Qt.DisplayRole, Qt.ToolTipRole):
                return cue["text"]
        elif role == Qt.DecorationRole:  # décodée seulement quand la ligne devient visible
            key = f"pgs-{id(cue)}-{self.width}"
            pixmap = QPixmap()
            if not QPixmapCache.find(key, pixmap):
                pixmap = render(cue)
                if pixmap.height() > IMAGE_HEIGHT - 8 or pixmap.width() > self.width:
                    pixmap = pixmap.scaled(self.width, IMAGE_HEIGHT - 8, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                QPixmapCache.insert(key, pixmap)
            return pixmap


class Pane(QWidget):
    located = Signal(float)

    def __init__(self, parent, media, ffmpeg):
        super().__init__(parent)
        self.media, self.ffmpeg, self.reader = media, ffmpeg, None
        self.subs = tracks(media, "subtitle")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.combo = QComboBox()
        for t in self.subs:
            parts = [f"n°{t['n']}", norm_lang(t["lang"]) or "sans langue", t["title"], flags_text(t), t["codec"]]
            self.combo.addItem(" · ".join(x for x in parts if x))
        self.combo.setCurrentIndex(-1)
        self.combo.currentIndexChanged.connect(self.load)
        self.model = CueModel(self)
        self.table = QTableView(alternatingRowColors=True, showGrid=False)
        self.table.setModel(self.model)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.setColumnWidth(0, 75)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.clicked.connect(lambda i: self.located.emit(self.model.rows[i.row()]["start"]))
        self.info = QLabel(objectName="dim", wordWrap=True)
        for w in (self.combo, self.table, self.info):
            lay.addWidget(w)

    def load(self, index):
        self.stop()
        self.model.clear()
        if index < 0:
            return
        t = self.subs[index]
        if not subtitles.viewable(t["codec"]):
            self.info.setText(f"Format « {t['codec']} » non affichable (sous-titres en images autres que PGS).")
            return
        self.info.setText("Lecture…")
        self.reader = Reader(subtitles.command(self.ffmpeg, self.media["path"], t["n"], t["codec"],
                                             self.media.get("charset")), t["codec"], self)
        # Un lecteur remplacé peut encore avoir des signaux en file d'attente : on les ignore.
        self.reader.cues.connect(lambda cues, r=self.reader: self.add(cues) if r is self.reader else None)
        self.reader.ended.connect(lambda e, r=self.reader: self.finished(e) if r is self.reader else None)
        self.reader.start()

    def add(self, cues):
        first = len(self.model.rows)
        self.model.width = max(200, self.table.columnWidth(1) - 12)
        self.model.add(cues)
        line = self.table.fontMetrics().lineSpacing()
        for i, c in enumerate(cues, first):
            self.table.setRowHeight(i, (c["text"].count("\n") + 1) * line + 10 if "text" in c else IMAGE_HEIGHT)
        self.info.setText(f"Lecture… {len(self.model.rows)} répliques, jusqu'à {clock(cues[-1]['end'])}")

    def finished(self, error):
        rows = self.model.rows
        text = (f"{len(rows)} répliques, de {clock(rows[0]['start'])} à {clock(rows[-1]['end'])}"
                if rows else "Aucune réplique dans cette piste.")
        self.info.setText(f"{text}\nErreur de lecture : {error}" if error else text)

    def go_to(self, seconds):
        if self.model.rows:
            i = max(0, bisect_right([c["start"] for c in self.model.rows], seconds + 0.5) - 1)
            self.table.selectRow(i)
            self.table.scrollTo(self.model.index(i, 0), QAbstractItemView.PositionAtCenter)

    def stop(self):
        if self.reader:
            reader, self.reader = self.reader, None
            reader.stop()
            reader.deleteLater()


class SubtitleDialog(QDialog):
    def __init__(self, parent, media, ffmpeg, n=1):
        super().__init__(parent)
        self.setWindowTitle(f"Sous-titres : {media['name']}")
        self.resize(1100, 700)
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.compare = QCheckBox("Comparer avec une autre piste")
        self.compare.toggled.connect(self.toggle_compare)
        top.addWidget(self.compare)
        top.addWidget(QLabel("Cliquez sur une réplique pour aller au même moment dans l'autre piste.",
                             objectName="dim"), 1)
        lay.addLayout(top)
        split = QSplitter(Qt.Horizontal, childrenCollapsible=False)
        self.left, self.right = Pane(self, media, ffmpeg), Pane(self, media, ffmpeg)
        self.left.located.connect(self.right.go_to)
        self.right.located.connect(self.left.go_to)
        split.addWidget(self.left)
        split.addWidget(self.right)
        lay.addWidget(split, 1)
        self.right.hide()
        self.compare.setEnabled(len(self.left.subs) > 1)
        self.left.combo.setCurrentIndex(n - 1)

    def toggle_compare(self, on):
        self.right.setVisible(on)
        if not on:
            self.right.combo.setCurrentIndex(-1)
            return
        subs, i = self.left.subs, self.left.combo.currentIndex()
        others = [k for k in range(len(subs)) if k != i]
        same = [k for k in others if norm_lang(subs[k]["lang"]) == norm_lang(subs[i]["lang"])]
        self.right.combo.setCurrentIndex((same or others)[0])

    def done(self, result):
        self.left.stop()
        self.right.stop()
        super().done(result)


def show_subtitles(parent, media, n=1):
    ffmpeg = find_tool("ffmpeg")
    if not ffmpeg:
        QMessageBox.critical(parent, "ffmpeg introuvable", "Installez FFmpeg et ajoutez-le au PATH.")
        return
    dialog = SubtitleDialog(parent, media, ffmpeg, n)
    dialog.exec()
    dialog.deleteLater()
