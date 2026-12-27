"""Auto-complétion des langues dans un champ ou une colonne de tableau."""
from PySide6.QtCore import QStringListModel, Qt
from PySide6.QtWidgets import QCompleter, QLineEdit, QStyledItemDelegate

from . import languages


class LangCompleter(QCompleter):
    """Propose selon le code ou le nom ; écrit le code. multi : liste séparée par des ;"""

    def __init__(self, edit, multi=False):
        super().__init__(edit)
        self.multi, self.prefix, self.codes = multi, "", []
        self.list = QStringListModel(self)
        self.setModel(self.list)
        self.setCompletionMode(QCompleter.UnfilteredPopupCompletion)  # le tri est fait par search()
        self.setMaxVisibleItems(12)
        edit.textEdited.connect(self.suggest)
        edit.setCompleter(self)

    def suggest(self, text):
        head, sep, last = text.rpartition(";") if self.multi else ("", "", text)
        self.prefix = head + sep
        found = languages.search(last) if last.strip() else []
        self.codes = [c for c, _ in found]
        self.list.setStringList([f"{c}  –  {label}" for c, label in found])

    def pathFromIndex(self, index):
        return self.prefix + self.codes[index.row()] if 0 <= index.row() < len(self.codes) else self.prefix


def setup_lang_edit(edit):
    """Champ d'une seule langue : auto-complétion, et « français » devient « fr » en quittant le champ."""
    LangCompleter(edit)

    def finish():
        code = languages.resolve(edit.text())
        if code != edit.text():
            edit.setText(code)
    edit.editingFinished.connect(finish)


class LangDelegate(QStyledItemDelegate):
    def createEditor(self, parent, option, index):
        edit = QLineEdit(parent)
        edit.setFrame(False)
        edit.setStyleSheet("padding: 0; border-radius: 0")
        LangCompleter(edit).popup().setMinimumWidth(320)  # colonne étroite
        return edit

    def setEditorData(self, editor, index):
        editor.setText(index.data(Qt.EditRole))
        editor.selectAll()

    def setModelData(self, editor, model, index):
        model.setData(index, languages.resolve(editor.text()), Qt.EditRole)
