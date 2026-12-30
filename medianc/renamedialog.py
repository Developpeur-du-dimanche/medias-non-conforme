"""Renommage par Radarr / Sonarr, selon leur format de nommage : aperçu, puis commande RenameFiles."""
import os
import time

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QHeaderView, QLabel, QTableWidget, QTableWidgetItem, QVBoxLayout)

from . import arr
from .library import Library

VISIBLE_WAIT = 5    # secondes laissées à un partage réseau pour montrer le nouveau nom


def _each(instances, wanted, work, stopped):
    """Appelle work(instance, client, part) par connexion ; renvoie (erreurs, interrompu)."""
    errors = []
    for i in instances:
        if i["id"] not in wanted:
            continue
        try:
            work(i, arr.Client(i["url"], i["key"]), wanted[i["id"]])
        except arr.Stopped:
            return errors, True
        except arr.ArrError as e:
            errors.append(f"{i['name'] or i['url']} : {e}")
        except Exception as e:  # réponse d'une forme imprévue
            errors.append(f"{i['name'] or i['url']} : réponse inattendue ({type(e).__name__} : {e})")
    return errors, stopped()


class PreviewThread(QThread):
    progress = Signal(str)
    done = Signal(list, dict, list)     # [(média, renommage)], fichiers laissés de côté par motif, erreurs

    def __init__(self, medias, instances, parent=None):
        super().__init__(parent)
        self.medias, self.instances = medias, instances

    def run(self):
        rows, left_out, wanted = [], {"unlinked": 0, "stale": 0, "same": 0}, {}
        for m in self.medias:
            link = m.get("arr") or {}
            if not link.get("file"):
                left_out["unlinked"] += 1
            elif link["folder"] or link["file"].get("owner") is None:
                left_out["stale"] += 1
            else:
                wanted.setdefault(link["ctx"].instance, {}).setdefault(link["file"]["owner"], []).append(m)

        def work(_, client, owners):
            for m, found in arr.rename_preview(client, owners, self.progress.emit, self.isInterruptionRequested):
                if found:
                    rows.append((m, found))
                else:
                    left_out["same"] += 1
        errors, _ = _each(self.instances, wanted, work, self.isInterruptionRequested)
        self.done.emit(rows, left_out, errors)


class RenameThread(QThread):
    progress = Signal(int, int, str)
    done = Signal(dict)     # renamed [(ancien, nouveau, média, chemin Radarr)], errors [(chemin, texte)], failed, stopped

    def __init__(self, rows, instances, db_path, parent=None):
        super().__init__(parent)
        self.rows, self.instances, self.db_path = rows, instances, db_path

    def run(self):
        out = {"renamed": [], "errors": [], "failed": [], "stopped": False}
        wanted, step = {}, [0]
        for m, r in self.rows:
            wanted.setdefault(m["arr"]["ctx"].instance, {}).setdefault(m["arr"]["file"]["owner"], []).append((m, r))

        def work(_, client, owners):
            for owner, rows in owners.items():
                if self.isInterruptionRequested():
                    raise arr.Stopped
                self.progress.emit(step[0], len(self.rows), rows[0][0]["name"])
                results = arr.rename_files(client, owner, [r for _, r in rows], self.isInterruptionRequested)
                for (m, r), (path, error) in zip(rows, results):
                    if error:
                        out["errors"].append((m["path"], error))
                    else:
                        self._follow(m, r, path, out)
                step[0] += len(rows)
        out["failed"], out["stopped"] = _each(self.instances, wanted, work, self.isInterruptionRequested)
        self.done.emit(out)

    def _follow(self, media, rename, server_path, out):
        """Reporte le nouveau nom dans la bibliothèque, sans relire le fichier : son contenu n'a pas changé."""
        new = arr.local_path(media["path"], rename)
        end = time.monotonic() + VISIBLE_WAIT
        while not os.path.exists(new) and time.monotonic() < end:
            time.sleep(0.2)
        try:
            st = os.stat(new)
            lib = Library(self.db_path)
            try:
                lib.moved(media["path"], new, st.st_size, st.st_mtime_ns)
            finally:
                lib.close()
        except OSError:
            out["errors"].append((media["path"], "renommé, mais le nouveau nom n'est pas visible d'ici : relancez un scan"))
            return
        out["renamed"].append((media["path"], new, media, server_path))


class RenameDialog(QDialog):
    def __init__(self, parent, medias, instances):
        super().__init__(parent)
        self.setWindowTitle("Renommer via Radarr / Sonarr")
        self.resize(1240, 560)
        self.rows, self.total = [], len(medias)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Radarr/Sonarr renomme lui-même les fichiers cochés, selon son format de nommage. Il calcule les custom "
                             "formats à sa façon : un fichier dont le nom en perdrait n'est pas coché d'office.", wordWrap=True))
        self.table = QTableWidget(0, 3, alternatingRowColors=True, showGrid=False)
        self.table.setHorizontalHeaderLabels(["Nom actuel", "Nom donné par Radarr / Sonarr", "Custom formats"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        header = self.table.horizontalHeader()
        for c in (0, 1):
            header.setSectionResizeMode(c, QHeaderView.Stretch)
        self.table.setColumnWidth(2, 220)
        self.table.itemChanged.connect(self._refresh)
        lay.addWidget(self.table, 1)
        self.message = QLabel("Lecture des noms proposés…", wordWrap=True)
        self.message.setTextFormat(Qt.PlainText)
        lay.addWidget(self.message)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.ok = buttons.button(QDialogButtonBox.Ok)
        self.ok.setText("Renommer")
        self.ok.setEnabled(False)
        buttons.button(QDialogButtonBox.Cancel).setText("Annuler")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.thread = PreviewThread(medias, instances, self)
        self.thread.progress.connect(self.message.setText)
        self.thread.done.connect(self._fill)
        self.thread.start()

    def _fill(self, rows, left_out, errors):
        self.rows = rows
        self.table.blockSignals(True)
        self.table.setRowCount(len(rows))
        for r, (m, rename) in enumerate(rows):
            lost, text = arr.rename_effect(m, rename["new"])
            for c, value in enumerate((m["name"], rename["new"], text)):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.table.setItem(r, c, item)
            self.table.item(r, 0).setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
            self.table.item(r, 0).setCheckState(Qt.Unchecked if lost else Qt.Checked)
        self.table.blockSignals(False)
        notes = [text.format(left_out[k]) for k, text in (
            ("same", "{} fichier(s) ont déjà le nom voulu."),
            ("unlinked", "{} fichier(s) inconnus de Radarr/Sonarr."),
            ("stale", "{} fichier(s) que Radarr connaît sous un autre nom ou croit absents : y faire « Refresh & Scan », "
                      "puis relancer un scan ici.")) if left_out[k]]
        self.message.setText("\n".join([*errors, *notes]))
        self._refresh()

    def _refresh(self, *_):
        n = len(self.jobs())
        self.ok.setText(f"Renommer {n} fichier(s)" if n else "Renommer")
        self.ok.setEnabled(n > 0)

    def jobs(self):
        return [row for r, row in enumerate(self.rows) if self.table.item(r, 0).checkState() == Qt.Checked]

    def done(self, result):
        self.thread.requestInterruption()
        self.thread.wait()
        super().done(result)
