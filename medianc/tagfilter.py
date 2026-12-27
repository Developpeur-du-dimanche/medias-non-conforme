"""Bouton de filtre par tags : chaque clic sur un tag passe de neutre à inclus, puis exclu."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QLabel, QListWidget, QListWidgetItem, QMenu, QPushButton, QVBoxLayout, QWidget, QWidgetAction)

NO_TAG = ""  # pseudo-tag : fichiers sans aucun tag
IN, OUT = "in", "out"
_NEXT = {None: IN, IN: OUT, OUT: None}
_LOOK = {None: ("    ", None), IN: ("✓  ", "#7cc48a"), OUT: ("✕  ", "#e0655f")}


class _List(QListWidget):
    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter) and self.currentItem():
            self.itemClicked.emit(self.currentItem())
        else:
            super().keyPressEvent(event)


class TagFilter(QPushButton):
    changed = Signal()

    def __init__(self):
        super().__init__("Tags")
        self.state = {}  # tag -> IN ou OUT
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.addWidget(QLabel("Cliquer : ✓ inclure, puis ✕ exclure, puis neutre", objectName="dim"))
        self.list = _List()
        self.list.setMinimumSize(270, 240)
        self.list.itemClicked.connect(self._cycle)
        lay.addWidget(self.list)
        clear = QPushButton("Effacer le filtre")
        clear.clicked.connect(self.clear)
        lay.addWidget(clear)
        menu = QMenu(self)
        action = QWidgetAction(menu)
        action.setDefaultWidget(box)
        menu.addAction(action)
        self.setMenu(menu)

    def set_tags(self, tags):
        """Met à jour la liste ; oublie les filtres sur des tags qui n'existent plus."""
        tags = sorted(set(tags), key=str.casefold)
        self.state = {t: s for t, s in self.state.items() if t in tags or (t == NO_TAG and tags)}
        self.list.clear()
        for tag in [NO_TAG, *tags] if tags else []:
            item = QListWidgetItem(self.list)
            item.setData(Qt.UserRole, tag)
            self._paint(item)
        self._caption()

    def _paint(self, item):
        tag = item.data(Qt.UserRole)
        mark, color = _LOOK[self.state.get(tag)]
        item.setText(mark + (tag or "(sans tag)"))
        item.setData(Qt.ForegroundRole, QColor(color) if color else None)

    def _cycle(self, item):
        tag = item.data(Qt.UserRole)
        new = _NEXT[self.state.pop(tag, None)]
        if new:
            self.state[tag] = new
        self._paint(item)
        self._caption()
        self.changed.emit()

    def clear(self):
        self.state = {}
        for i in range(self.list.count()):
            self._paint(self.list.item(i))
        self._caption()
        self.changed.emit()

    def _caption(self):
        parts = [("+" if s == IN else "−") + (t or "(sans tag)")
                 for s in (IN, OUT) for t, v in self.state.items() if v == s]
        text = "Tags : " + ", ".join(parts) if parts else "Tags"
        self.setToolTip(text if parts else "Inclure ou exclure des tags Radarr/Sonarr")
        text = text if len(text) <= 28 else text[:27] + "…"
        self.setText(text.replace("&", "&&"))

    def accepts(self, tags):
        """Au moins un tag inclus (s'il y en a), et aucun tag exclu."""
        tags = set(tags) or {NO_TAG}
        included = {t for t, s in self.state.items() if s == IN}
        return (not included or bool(tags & included)) and not any(self.state.get(t) == OUT for t in tags)
