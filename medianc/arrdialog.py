"""Connexions Radarr / Sonarr et consultation des custom formats récupérés."""
import uuid

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QGridLayout, QLabel, QLineEdit, QPushButton, QTabWidget, QToolButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from . import arr


class TestThread(QThread):
    result = Signal(bool, str)

    def __init__(self, url, key, parent):
        super().__init__(parent)
        self.client = arr.Client(url, key, timeout=10)

    def run(self):
        try:
            app, version = self.client.status()
            n = len(self.client.get("customformat"))
            self.result.emit(True, f"{app} {version} : {n} custom formats")
        except arr.ArrError as e:
            self.result.emit(False, str(e))


class SyncThread(QThread):
    progress = Signal(str)
    done = Signal(dict, list, bool)  # données par instance, erreurs, interrompu

    def __init__(self, instances, previous, parent=None):
        super().__init__(parent)
        self.instances, self.previous = instances, previous

    def run(self):
        out, errors, stopped = {}, [], False
        for i in self.instances:
            try:
                out[i["id"]] = arr.sync(arr.Client(i["url"], i["key"]), self.previous.get(i["id"]),
                                        self.progress.emit, self.isInterruptionRequested)
            except arr.Stopped:
                stopped = True
                break
            except arr.ArrError as e:
                errors.append(f"{i['name'] or i['url']} : {e}")
            except Exception as e:  # réponse d'une forme imprévue
                errors.append(f"{i['name'] or i['url']} : réponse inattendue ({type(e).__name__} : {e})")
        self.done.emit(out, errors, stopped)


class ArrDialog(QDialog):
    def __init__(self, parent, instances, store):
        super().__init__(parent)
        self.setWindowTitle("Radarr / Sonarr")
        self.resize(940, 560)
        lay = QVBoxLayout(self)
        tabs = QTabWidget()
        lay.addWidget(tabs, 1)

        page = QWidget()
        pl = QVBoxLayout(page)
        help_text = QLabel("Clé API : dans Radarr ou Sonarr, Settings → General → Security. "
                           "La synchronisation ne fait que lire ; seuls « Modifier les tags… » et « Renommer via Radarr… » "
                           "y changent quelque chose.",
                           objectName="dim", wordWrap=True)
        pl.addWidget(help_text)
        self.grid = QGridLayout()
        self.grid.setColumnStretch(1, 1)
        self.grid.setColumnStretch(2, 1)
        for c, text in enumerate(("Nom", "Adresse", "Clé API")):
            self.grid.addWidget(QLabel(text, objectName="dim"), 0, c)
        pl.addLayout(self.grid)
        add = QPushButton("+ Connexion", autoDefault=False)
        add.clicked.connect(lambda: self._add())
        pl.addWidget(add, 0, Qt.AlignLeft)
        pl.addStretch()
        tabs.addTab(page, "Connexions")

        tree = QTreeWidget()
        tree.setHeaderLabels(["Custom format / condition", "Dans le nom", "Type", "Regex ou valeur / scores par profil"])
        for ctx in store.contexts.values():
            top = QTreeWidgetItem(tree, [f"{ctx.name} ({len(ctx.formats)})", "", "", ""])
            for f in sorted(ctx.formats.values(), key=lambda f: f["name"].casefold()):
                scores = [f"{p['name']} : {p['scores'][f['name']]:+d}" for p in ctx.data.get("profiles", {}).values()
                          if f["name"] in p["scores"]]
                node = QTreeWidgetItem(top, [f["name"], "oui" if f["include"] else "", "", ", ".join(scores)])
                node.setToolTip(3, "\n".join(scores))
                for s in f["specs"]:
                    flags = [t for t, on in (("exclue", s["negate"]), ("obligatoire", s["required"])) if on]
                    kind = arr.REGEX_SPECS.get(s["type"], s["type"].replace("Specification", ""))
                    leaf = QTreeWidgetItem(node, [s["name"], "", ", ".join([kind, *flags]),
                                                  "" if s["value"] is None else str(s["value"])])
                    leaf.setToolTip(3, leaf.text(3))
            top.setExpanded(True)
        tree.setColumnWidth(0, 330)
        tree.setColumnWidth(2, 160)
        tabs.addTab(tree, "Custom formats récupérés")

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText("Enregistrer et synchroniser")
        buttons.button(QDialogButtonBox.Cancel).setText("Annuler")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.error = QLabel()
        self.error.setStyleSheet("color:#e0655f")
        lay.addWidget(self.error)
        lay.addWidget(buttons)
        self.rows, self.tests = [], []
        for i in instances or [None]:
            self._add(i)

    def _add(self, instance=None):
        i = instance or {"id": uuid.uuid4().hex, "name": "", "url": "", "key": ""}
        r = self.grid.rowCount()
        name = QLineEdit(i["name"], placeholderText="Radarr")
        url = QLineEdit(i["url"], placeholderText="http://192.168.1.10:7878")
        key = QLineEdit(i["key"], echoMode=QLineEdit.PasswordEchoOnEdit)
        test, delete = QPushButton("Tester", autoDefault=False), QToolButton(text="✕", toolTip="Retirer", autoRaise=True)
        status = QLabel(wordWrap=True, objectName="dim")
        row = {"id": i["id"], "name": name, "url": url, "key": key, "status": status,
               "widgets": (name, url, key, test, delete, status)}
        for c, w in enumerate((name, url, key, test, delete)):
            self.grid.addWidget(w, r, c)
        self.grid.addWidget(status, r + 1, 0, 1, 5)
        test.clicked.connect(lambda: self._test(row))
        delete.clicked.connect(lambda: self._remove(row))
        self.rows.append(row)

    def _remove(self, row):
        self.rows.remove(row)
        for w in row["widgets"]:
            w.hide()

    def _test(self, row):
        row["status"].setText("Test en cours…")
        thread = TestThread(row["url"].text(), row["key"].text(), self)
        thread.result.connect(lambda ok, text: row["status"].setText(("✓ " if ok else "✗ ") + text))
        self.tests.append(thread)
        thread.start()

    def instances(self):
        return [{"id": r["id"], **{k: r[k].text().strip() for k in ("name", "url", "key")}}
                for r in self.rows if r["url"].text().strip() or r["key"].text().strip()]

    def accept(self):
        if any(not (i["url"] and i["key"]) for i in self.instances()):
            self.error.setText("Chaque connexion a besoin d'une adresse et d'une clé API.")
            return
        super().accept()

    def done(self, result):
        for t in self.tests:
            t.wait()
        super().done(result)
