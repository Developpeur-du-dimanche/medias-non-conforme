"""Bibliothèques : dossiers mémorisés, entre lesquels on passe sans rescanner."""
import os
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)

from .library import in_scope, normalize

# {"name", "path", "recursive", "scanned": date ISO du dernier scan complet ou ""}


def find(libraries, path):
    key = os.path.normcase(path)
    return next((x for x in libraries if os.path.normcase(x["path"]) == key), None)


def new_library(libraries, path, recursive=True):
    """Nommée d'après le dossier, complété de son parent si ce nom est déjà pris."""
    base = os.path.basename(path) or path
    taken = {x["name"].casefold() for x in libraries}
    name = base
    if name.casefold() in taken:
        name = f"{base} ({os.path.basename(os.path.dirname(path)) or os.path.dirname(path)})"
    if name.casefold() in taken:
        name = path
    return {"name": name, "path": path, "recursive": recursive, "scanned": ""}


def scopes(libraries):
    """[(dossier, sous-dossiers)] sans ceux qu'un autre contient déjà."""
    all_ = [(x["path"], x["recursive"]) for x in libraries]
    return [s for s in all_ if not any(o != s and o[1] and in_scope(s[0], o[0], True) for o in all_)]


def date_text(iso):
    try:
        return datetime.fromisoformat(iso).strftime("%d/%m/%Y à %H:%M")
    except ValueError:
        return ""


class LibrariesDialog(QDialog):
    """Travaille sur une copie : self.libraries n'est à reprendre que si la fenêtre est validée."""

    def __init__(self, parent, libraries, counts):
        super().__init__(parent)
        self.setWindowTitle("Bibliothèques")
        self.resize(820, 380)
        self.libraries, self.counts = [dict(x) for x in libraries], counts   # chemin -> nombre de fichiers connus
        lay = QVBoxLayout(self)
        note = QLabel("Un dossier scanné est ajouté ici automatiquement. Double-cliquer sur un nom pour le changer.",
                      objectName="dim", wordWrap=True)
        lay.addWidget(note)
        self.table = QTableWidget(0, 5, showGrid=False, alternatingRowColors=True, wordWrap=False,
                                  textElideMode=Qt.ElideMiddle)
        self.table.setHorizontalHeaderLabels(["Nom", "Dossier", "Sous-dossiers", "Fichiers connus", "Dernier scan"])
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        for col, width in enumerate((170, 0, 110, 120, 140)):
            self.table.setColumnWidth(col, width)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.itemChanged.connect(self._changed)
        self.table.itemSelectionChanged.connect(lambda: self.remove_btn.setEnabled(self.table.currentRow() >= 0))
        lay.addWidget(self.table, 1)
        row = QHBoxLayout()
        add = QPushButton("Ajouter un dossier…")
        add.clicked.connect(self._browse)
        self.remove_btn = QPushButton("Retirer…", enabled=False)
        self.remove_btn.clicked.connect(self._ask_remove)
        row.addWidget(add)
        row.addWidget(self.remove_btn)
        row.addStretch()
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Cancel).setText("Annuler")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        row.addWidget(buttons)
        lay.addLayout(row)
        self._fill()

    def _fill(self):
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.libraries))
        for r, x in enumerate(self.libraries):
            values = (x["name"], x["path"], "", str(self.counts.get(x["path"], "—")), date_text(x["scanned"]) or "—")
            for c, v in enumerate(values):
                item = QTableWidgetItem(v)
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                if c == 0:
                    item.setFlags(item.flags() | Qt.ItemIsEditable)
                if c == 2:
                    item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                    item.setCheckState(Qt.Checked if x["recursive"] else Qt.Unchecked)
                item.setToolTip(v)
                self.table.setItem(r, c, item)
        self.table.blockSignals(False)
        self.remove_btn.setEnabled(self.table.currentRow() >= 0)

    def _changed(self, item):
        x = self.libraries[item.row()]
        if item.column() == 0:
            x["name"] = item.text().strip() or x["name"]
            if item.text() != x["name"]:
                item.setText(x["name"])
        elif item.column() == 2:
            x["recursive"] = item.checkState() == Qt.Checked

    def _browse(self):
        folder = QFileDialog.getExistingDirectory(self, "Dossier à ajouter")
        if folder:
            self.add(normalize(folder))

    def add(self, path):
        if not find(self.libraries, path):
            self.libraries.append(new_library(self.libraries, path))
            self._fill()
        self.table.selectRow(self.libraries.index(find(self.libraries, path)))

    def _ask_remove(self):
        x = self.libraries[self.table.currentRow()]
        if QMessageBox.question(self, "Retirer", f"Retirer « {x['name']} » de la liste ?\n\nLes fichiers ne sont pas "
                                "touchés, mais il faudra rescanner ce dossier pour le revoir ici.") == QMessageBox.Yes:
            self.remove(self.table.currentRow())

    def remove(self, row):
        del self.libraries[row]
        self.table.clearSelection()
        self.table.setCurrentCell(-1, -1)
        self._fill()
