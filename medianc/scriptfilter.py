"""Filtres écrits en Python par l'utilisateur : lancement du script et fenêtre de gestion."""
import json
import os
import signal
import sys
import uuid
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, Qt, QTimer, Signal
from PySide6.QtGui import QFontDatabase, QTextCursor
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QMessageBox, QPlainTextEdit, QPushButton,
    QSplitter, QVBoxLayout, QWidget)

from . import arr, rules
from .scriptrun import FILE, describe

TIMEOUT = 60    # secondes

TEMPLATE = '''# garder(media) est appelée pour chaque fichier : True l'affiche, False le masque.
# Exemple : les films de plus de 20 Go sans audio français.

def garder(media):
    langues = [p["lang"] for p in media["tracks"] if p["type"] == "audio"]
    francais = any(langue.startswith("fr") for langue in langues)
    return media["size"] > 20 * 1024**3 and not francais
'''

HELP = """<p><b>media["…"]</b></p>
<table cellspacing="3">
<tr><td><b>name, folder, path, ext</b></td><td>textes ; ext vaut « .mkv »</td></tr>
<tr><td><b>size</b></td><td>octets</td></tr>
<tr><td><b>duration</b></td><td>secondes</td></tr>
<tr><td><b>mtime</b></td><td>date de modification, à comparer à time.time()</td></tr>
<tr><td><b>problems</b></td><td>libellés des critères non respectés</td></tr>
<tr><td><b>tags, release</b></td><td>Radarr / Sonarr</td></tr>
<tr><td><b>error</b></td><td>erreur de lecture, sinon vide</td></tr>
<tr><td><b>tracks</b></td><td>liste des pistes</td></tr>
</table>
<p><b>Chaque piste</b></p>
<table cellspacing="3">
<tr><td><b>type</b></td><td>« video », « audio » ou « subtitle »</td></tr>
<tr><td><b>n</b></td><td>numéro parmi celles de ce type</td></tr>
<tr><td><b>lang</b></td><td>« fr », « fr-CA »… vide si non définie</td></tr>
<tr><td><b>title, codec</b></td><td>textes</td></tr>
<tr><td><b>flags</b></td><td>liste : « default », « forced »…</td></tr>
<tr><td><b>channels, bitrate</b></td><td>audio ; bitrate en bit/s</td></tr>
<tr><td><b>width, height, scan</b></td><td>vidéo ; scan : « interlaced », « progressive » ou vide</td></tr>
<tr><td><b>lines</b></td><td>sous-titre ; None si inconnu</td></tr>
</table>
<p><b>medias</b> contient tous les fichiers, pour les comparer entre eux. <b>print()</b> s'affiche lors d'un test.</p>"""


def view(media, issues):
    """Ce que le script voit d'un média : une copie simple, sans les objets internes."""
    f = (media.get("arr") or {}).get("file") or {}
    return {
        **{k: media[k] for k in ("name", "folder", "path", "ext", "size", "duration", "container", "error")},
        "mtime": media.get("mtime", 0) / 1e9,
        "problems": list(dict.fromkeys(i[1] for i in issues)),
        "tags": list(arr.tags(media)), "release": f.get("release") or "",
        "tracks": [{"lines": None, "scan": "", "bitrate": 0, **t, "lang": rules.norm_lang(t["lang"])}
                   for t in media["tracks"]]}


def syntax_error(code):
    try:
        compile(code, FILE, "exec")
    except (SyntaxError, ValueError) as e:
        return describe(e)
    return ""


class ScriptRun(QObject):
    """Exécution d'un script dans un autre processus. done n'est émis qu'une fois, et jamais après stop()."""
    done = Signal(dict)     # résultat de scriptrun.run, avec "kept" : chemins gardés

    def __init__(self, parent, code, views):
        super().__init__(parent)
        self.paths = [v["path"] for v in views]
        self.process = QProcess(self)
        self.output = b""
        self.process.readyReadStandardOutput.connect(self._read)
        self.process.finished.connect(self._finished)
        self.process.errorOccurred.connect(
            lambda e: self._end("impossible de lancer Python") if e == QProcess.FailedToStart else None)
        self.timer = QTimer(self, singleShot=True, interval=TIMEOUT * 1000)
        self.timer.timeout.connect(lambda: self._end(f"arrêté après {TIMEOUT} secondes"))
        # Différé : un échec immédiat serait signalé avant que l'appelant n'ait connecté done.
        QTimer.singleShot(0, self, lambda: self._start(json.dumps({"code": code, "medias": views}).encode() + b"\n"))

    def _start(self, request):
        if not self.process:
            return
        args = ["--script"] if getattr(sys, "frozen", False) else [str(Path(__file__).parent.parent / "app.py"), "--script"]
        self.timer.start()
        self.process.start(sys.executable, args)
        if self.process:
            self.process.write(request)     # l'entrée reste ouverte : sa fermeture arrête le script

    def _read(self):
        self.output += self.process.readAllStandardOutput().data()

    def _finished(self, *_):
        self._read()
        try:
            result = json.loads(self.output.split(b"\n")[1])
        except (IndexError, ValueError):
            self._end("le script s'est arrêté brutalement")
            return
        result["kept"] = {self.paths[i] for i in result["kept"]}
        self._end("", result)

    def _end(self, fatal, result=None):
        if self.process:
            self.stop()
            self.done.emit(result or {"kept": set(), "errors": 0, "error": "", "fatal": fatal, "output": ""})

    def stop(self):
        process, self.process = self.process, None
        if process:
            self.timer.stop()
            process.blockSignals(True)
            if process.state() != QProcess.NotRunning:
                # Avec l'exécutable, process peut n'être que le lanceur : le script tourne dans son processus fils.
                pid = self.output.partition(b"\n")[0]
                if pid.isdigit() and int(pid) != process.processId():
                    try:
                        os.kill(int(pid), signal.SIGTERM)
                    except OSError:
                        pass    # déjà terminé
                process.kill()
                process.waitForFinished(2000)
            self.deleteLater()


def summary(result, total):
    if result["fatal"]:
        return f"Erreur, {result['fatal']}"
    text = f"{len(result['kept'])} fichier(s) gardé(s) sur {total}"
    if result["errors"]:
        text += f". {result['errors']} en erreur, masqué(s) : {result['error']}"
    return text


class CodeEdit(QPlainTextEdit):
    def __init__(self):
        super().__init__(lineWrapMode=QPlainTextEdit.NoWrap)
        font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        font.setPointSize(10)
        self.setFont(font)
        self.setStyleSheet(f"font-family: '{font.family()}'; font-size: 10pt;")   # la feuille de style l'emporte sinon

    def keyPressEvent(self, event):
        cursor = self.textCursor()
        before = cursor.block().text()[:cursor.positionInBlock()]
        if event.key() == Qt.Key_Tab and not cursor.hasSelection():
            self.insertPlainText(" " * (4 - len(before) % 4))
        elif event.key() in (Qt.Key_Return, Qt.Key_Enter):
            indent = before[:len(before) - len(before.lstrip())]
            self.insertPlainText("\n" + indent + "    " * before.rstrip().endswith(":"))
            self.ensureCursorVisible()
        elif event.key() == Qt.Key_Backspace and not cursor.hasSelection() and before and not before.strip(" "):
            cursor.movePosition(QTextCursor.Left, QTextCursor.KeepAnchor, (len(before) - 1) % 4 + 1)
            cursor.removeSelectedText()
        else:
            super().keyPressEvent(event)


class ScriptsDialog(QDialog):
    """Travaille sur une copie : scripts et chosen ne sont à reprendre que si la fenêtre est validée."""

    def __init__(self, parent, scripts, current, views):
        super().__init__(parent)
        self.setWindowTitle("Scripts de filtre")
        self.resize(1120, 680)
        self.scripts, self.chosen = [dict(s) for s in scripts], current
        self.views, self.running = views, None     # views : fonction donnant les médias tels que vus par le script
        lay = QVBoxLayout(self)
        split = QSplitter(Qt.Horizontal, childrenCollapsible=False)
        lay.addWidget(split, 1)

        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._show)
        ll.addWidget(self.list, 1)
        add = QPushButton("Nouveau script")
        add.clicked.connect(self.add)
        self.remove_btn = QPushButton("Supprimer…")
        self.remove_btn.clicked.connect(self._ask_remove)
        ll.addWidget(add)
        ll.addWidget(self.remove_btn)
        split.addWidget(left)

        self.middle = QWidget()
        ml = QVBoxLayout(self.middle)
        ml.setContentsMargins(0, 0, 0, 0)
        self.name = QLineEdit(placeholderText="Nom du script")
        self.name.textEdited.connect(self._renamed)
        self.code = CodeEdit()
        self.code.textChanged.connect(self._edited)
        self.test_btn = QPushButton("Tester")
        self.test_btn.clicked.connect(self.test)
        self.result = QLabel(wordWrap=True, textFormat=Qt.PlainText, textInteractionFlags=Qt.TextSelectableByMouse)
        self.output = QPlainTextEdit(readOnly=True, visible=False, maximumHeight=150)
        ml.addWidget(self.name)
        ml.addWidget(self.code, 1)
        row = QHBoxLayout()
        row.addWidget(self.test_btn)
        row.addWidget(self.result, 1)
        ml.addLayout(row)
        ml.addWidget(self.output)
        split.addWidget(self.middle)

        help_ = QLabel(HELP, wordWrap=True, alignment=Qt.AlignTop, textInteractionFlags=Qt.TextSelectableByMouse)
        help_.setContentsMargins(8, 0, 0, 0)
        split.addWidget(help_)
        split.setSizes([190, 560, 370])
        split.setStretchFactor(1, 1)

        lay.addWidget(QLabel("Un script a les mêmes droits que vous sur cet ordinateur : ne collez que du code que vous "
                             "comprenez.", objectName="dim", wordWrap=True))
        buttons = QDialogButtonBox()
        self.apply_btn = buttons.addButton("Filtrer avec ce script", QDialogButtonBox.ApplyRole)
        self.apply_btn.setObjectName("primary")
        save = buttons.addButton("Enregistrer", QDialogButtonBox.ApplyRole)
        buttons.addButton("Annuler", QDialogButtonBox.RejectRole)
        self.apply_btn.clicked.connect(self.apply)
        save.clicked.connect(self.accept)
        buttons.rejected.connect(self.reject)
        for b in buttons.buttons():
            b.setAutoDefault(False)     # Entrée dans le nom ne doit pas fermer la fenêtre
        for b in (add, self.remove_btn, self.test_btn):
            b.setAutoDefault(False)
        lay.addWidget(buttons)
        self.finished.connect(lambda *_: self._stop())

        for s in self.scripts:
            self.list.addItem(s["name"])
        self.list.setCurrentRow(next((i for i, s in enumerate(self.scripts) if s["id"] == current), 0))
        if not self.scripts:
            self.add()

    def _current(self):
        row = self.list.currentRow()
        return self.scripts[row] if 0 <= row < len(self.scripts) else None

    def _show(self, _row):
        self._stop()
        s = self._current()
        for w in (self.middle, self.remove_btn, self.apply_btn):
            w.setEnabled(bool(s))
        self.code.blockSignals(True)
        self.name.setText(s["name"] if s else "")
        self.code.setPlainText(s["code"] if s else "")
        self.code.blockSignals(False)
        self._say("")

    def _say(self, text, bad=False, output=""):
        self.result.setText(text)
        self.result.setStyleSheet("color: #e0655f" if bad else "")
        self.output.setPlainText(output)
        self.output.setVisible(bool(output))

    def _renamed(self, text):
        s = self._current()
        s["name"] = text.strip() or "Sans nom"
        self.list.currentItem().setText(s["name"])

    def _edited(self):
        self._current()["code"] = self.code.toPlainText()
        self._stop()
        self._say("")

    def add(self):
        taken, n = {s["name"] for s in self.scripts}, 1
        while f"Script {n}" in taken:
            n += 1
        self.scripts.append({"id": uuid.uuid4().hex, "name": f"Script {n}", "code": TEMPLATE})
        self.list.addItem(f"Script {n}")
        self.list.setCurrentRow(len(self.scripts) - 1)
        self.name.setFocus()
        self.name.selectAll()

    def _ask_remove(self):
        if QMessageBox.question(self, "Supprimer", f"Supprimer le script « {self._current()['name']} » ?") == QMessageBox.Yes:
            self.remove()

    def remove(self):
        row = self.list.currentRow()
        del self.scripts[row]
        self.list.blockSignals(True)
        self.list.takeItem(row)
        self.list.blockSignals(False)
        self._show(row)

    def test(self):
        if self.running:
            self._stop()
            self._say("Test arrêté")
            return
        views = self.views()
        self._say("Test en cours…")
        self.test_btn.setText("Arrêter")
        self.running = ScriptRun(self, self._current()["code"], views)
        self.running.done.connect(lambda r: self._tested(r, len(views)))

    def _tested(self, result, total):
        self._stop()
        self._say(summary(result, total), bool(result["fatal"] or result["errors"]), result["output"].rstrip())

    def _stop(self):
        if self.running:
            self.running.stop()
            self.running = None
        self.test_btn.setText("Tester")

    def apply(self):
        error = syntax_error(self._current()["code"])
        if error:
            self._say(f"Erreur, {error}", True)
            return
        self.chosen = self._current()["id"]
        self.accept()
