"""Fenêtres de saisie des critères personnalisés et des règles de correction."""
import copy
import uuid

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
    QToolButton, QVBoxLayout, QWidget)

from . import fixrules, languages, rules
from .langedit import LangCompleter


class ConditionRow(QWidget):
    remove = Signal(object)

    def __init__(self, scope, cond=None):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.field, self.op = QComboBox(), QComboBox()
        self.value = QLineEdit(placeholderText="Valeur")
        delete = QToolButton(text="✕", toolTip="Retirer la condition", autoRaise=True)
        delete.clicked.connect(lambda: self.remove.emit(self))
        for w, stretch in ((self.field, 2), (self.op, 2), (self.value, 3), (delete, 0)):
            lay.addWidget(w, stretch)
        self.field.currentIndexChanged.connect(self._fill_ops)
        self.op.currentIndexChanged.connect(self._op_changed)
        self.set_scope(scope)
        if cond:
            self.field.setCurrentIndex(self.field.findData(cond["field"]))
            self.op.setCurrentIndex(self.op.findData(cond["op"]))
            self.value.setText(cond["value"])

    def _is_lang(self):
        return self.field.currentData() == "lang" and self.op.currentData() in ("eq", "ne")

    def _op_changed(self):
        self.value.setEnabled(self.op.currentData() not in rules.NO_VALUE_OPS)
        if self._is_lang() and not self.value.completer():
            LangCompleter(self.value)
        elif not self._is_lang() and self.value.completer():
            self.value.completer().deleteLater()
            self.value.setCompleter(None)

    def problem(self):
        """Erreur de langue ; les autres sont vues par rules.validate_condition."""
        return languages.input_error(self.value.text()) if self._is_lang() else ""

    def set_scope(self, scope):
        self.scope = scope
        keep = self.field.currentData()
        self.field.blockSignals(True)
        self.field.clear()
        for key, (label, _, _) in rules.FIELDS[scope].items():
            self.field.addItem(label, key)
        self.field.setCurrentIndex(max(0, self.field.findData(keep)))
        self.field.blockSignals(False)
        self._fill_ops()

    def _fill_ops(self):
        key = self.field.currentData()
        keep = self.op.currentData()
        self.op.clear()
        for op, label in rules.OPS[rules.FIELDS[self.scope][key][1]].items():
            self.op.addItem(label, op)
        self.op.setCurrentIndex(max(0, self.op.findData(keep)))
        self.value.setPlaceholderText({
            "flags": "ex. " + ", ".join(list(rules.FLAGS.values())[:3]),
            "lang": "ex. fr, en, fr-CA", "codec": "ex. hevc, eac3, subrip", "ext": "ex. mkv",
        }.get(key, "Valeur"))

    def get(self):
        value = languages.resolve(self.value.text()) if self._is_lang() else self.value.text()
        return {"field": self.field.currentData(), "op": self.op.currentData(), "value": value}


class CustomRuleDialog(QDialog):
    TITLES = ("Nouveau critère", "Modifier le critère")
    HINT = "Nom du critère, ex. « Audio DTS stéréo »"
    LEAD = "Signaler si"
    SCOPES = rules.SCOPES
    NEW = {"scope": "file", "conditions": [{"field": "name", "op": "contains", "value": ""}]}

    def __init__(self, parent, rule=None):
        super().__init__(parent)
        self.setWindowTitle(self.TITLES[bool(rule)])
        self.setMinimumWidth(660)
        self.rule = copy.deepcopy(rule) if rule else {
            "id": uuid.uuid4().hex, "label": "", "enabled": True, "match": "all", **copy.deepcopy(self.NEW)}
        lay = QVBoxLayout(self)
        self.label = QLineEdit(self.rule["label"], placeholderText=self.HINT)
        lay.addWidget(self.label)
        line = QHBoxLayout()
        self.scope, self.match = QComboBox(), QComboBox()
        for k, v in self.SCOPES.items():
            self.scope.addItem(v, k)
        self.match.addItem("toutes les conditions", "all")
        self.match.addItem("au moins une condition", "any")
        self.scope.setCurrentIndex(self.scope.findData(self.rule["scope"]))
        self.match.setCurrentIndex(self.match.findData(self.rule["match"]))
        for w in (QLabel(self.LEAD), self.scope, QLabel("remplit"), self.match):
            line.addWidget(w)
        line.addStretch()
        lay.addLayout(line)
        self.rows, self.conds = [], QVBoxLayout()
        lay.addLayout(self.conds)
        for c in self.rule["conditions"]:
            self._add(c)
        add = QPushButton("+ Condition", autoDefault=False)
        add.clicked.connect(lambda: self._add())
        lay.addWidget(add, 0, Qt.AlignLeft)
        self._build_actions(lay)
        self.error = QLabel(wordWrap=True)
        self.error.setStyleSheet("color:#e0655f")
        lay.addWidget(self.error)
        lay.addStretch()
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText("Enregistrer")
        buttons.button(QDialogButtonBox.Cancel).setText("Annuler")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.scope.currentIndexChanged.connect(
            lambda: [r.set_scope(self.scope.currentData()) for r in self.rows])

    def _build_actions(self, lay):
        """Complété par les règles de correction."""

    def _finish(self):
        """Complète self.rule ; renvoie un message d'erreur, ou ''."""
        self.rule["label"] = self.label.text().strip() or rules.describe_custom(self.rule)
        return ""

    def _add(self, cond=None):
        row = ConditionRow(self.scope.currentData(), cond)
        row.remove.connect(self._remove)
        self.rows.append(row)
        self.conds.addWidget(row)

    def _remove(self, row):
        if len(self.rows) > 1:
            self.rows.remove(row)
            row.deleteLater()

    def accept(self):
        scope, conds = self.scope.currentData(), [r.get() for r in self.rows]
        for row, c in zip(self.rows, conds):
            if row._is_lang():
                row.value.setText(c["value"])
            problem = rules.validate_condition(scope, c) or row.problem()
            if problem:
                self.error.setText(problem)
                return
        self.rule.update(scope=scope, match=self.match.currentData(), conditions=conds)
        problem = self._finish()
        if problem:
            self.error.setText(problem)
            return
        super().accept()


class ActionRow(QWidget):
    remove = Signal(object)

    def __init__(self, action=None):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.do, self.flag, self.value = QComboBox(), QComboBox(), QLineEdit()
        for key, label in fixrules.ACTIONS.items():
            self.do.addItem(label, key)
        for f in fixrules.FLAG_CHOICES:
            self.flag.addItem(rules.FLAGS[f].capitalize(), f)
        delete = QToolButton(text="✕", toolTip="Retirer l'action", autoRaise=True)
        delete.clicked.connect(lambda: self.remove.emit(self))
        for w, stretch in ((self.do, 2), (self.flag, 3), (self.value, 3), (delete, 0)):
            lay.addWidget(w, stretch)
        self.do.currentIndexChanged.connect(self._changed)
        if action:
            self.do.setCurrentIndex(self.do.findData(action["do"]))
            self.flag.setCurrentIndex(max(0, self.flag.findData(action["value"])))
            self.value.setText(action["value"])
        self._changed()

    def _is_flag(self):
        return self.do.currentData() in ("flag_on", "flag_off")

    def _changed(self):
        do = self.do.currentData()
        self.flag.setVisible(self._is_flag())
        self.value.setVisible(not self._is_flag())
        self.value.setEnabled(do not in fixrules.NO_VALUE)
        self.value.setPlaceholderText({"lang": "ex. fr, en, fr-CA", "title": "ex. {langue} {canaux} ; vide : effacer",
                                       "strip": "Textes séparés par ;"}.get(do, ""))
        self.value.setToolTip(f"Remplacés dans le titre : {fixrules.TITLE_FIELDS}" if do == "title" else "")
        if do == "lang" and not self.value.completer():
            LangCompleter(self.value)
        elif do != "lang" and self.value.completer():
            self.value.completer().deleteLater()
            self.value.setCompleter(None)

    def get(self):
        do, value = self.do.currentData(), self.value.text().strip()
        if self._is_flag():
            value = self.flag.currentData()
        elif do == "lang":
            value = languages.resolve(value)
        return {"do": do, "value": "" if do in fixrules.NO_VALUE else value}


class FixRuleDialog(CustomRuleDialog):
    TITLES = ("Nouvelle règle de correction", "Modifier la règle de correction")
    HINT = "Nom de la règle, ex. « Sous-titre court = forcé »"
    LEAD = "Si"
    SCOPES = fixrules.SCOPES
    NEW = {"scope": "subtitle", "conditions": [{"field": "title", "op": "contains", "value": ""}],
           "actions": [{"do": "flag_on", "value": "forced"}]}

    def _build_actions(self, lay):
        lay.addWidget(QLabel("Alors"))
        self.action_rows, self.acts = [], QVBoxLayout()
        lay.addLayout(self.acts)
        for a in self.rule["actions"]:
            self._add_action(a)
        add = QPushButton("+ Action", autoDefault=False)
        add.clicked.connect(lambda: self._add_action())
        lay.addWidget(add, 0, Qt.AlignLeft)

    def _add_action(self, action=None):
        row = ActionRow(action)
        row.remove.connect(self._remove_action)
        self.action_rows.append(row)
        self.acts.addWidget(row)

    def _remove_action(self, row):
        if len(self.action_rows) > 1:
            self.action_rows.remove(row)
            row.deleteLater()

    def _finish(self):
        self.rule["actions"] = [r.get() for r in self.action_rows]
        problem = fixrules.problem(self.rule)
        if not problem:
            self.rule["label"] = self.label.text().strip() or fixrules.describe_rule(self.rule)
        return problem


class FixRulesDialog(QDialog):
    """Liste des règles ; ne modifie celle reçue qu'à l'enregistrement."""

    def __init__(self, parent, fix_rules):
        super().__init__(parent)
        self.setWindowTitle("Règles de correction")
        self.resize(720, 460)
        self.target, self.rules = fix_rules, copy.deepcopy(fix_rules)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Les règles cochées préremplissent la fenêtre « Corriger », de haut en bas : chacune part du "
                             "résultat des précédentes. Rien n'est écrit avant votre validation.", wordWrap=True))
        self.list = QListWidget()
        self.list.itemChanged.connect(lambda i: self.rules[self.list.row(i)].update(enabled=i.checkState() == Qt.Checked))
        self.list.itemDoubleClicked.connect(lambda _: self.edit())
        self.list.currentRowChanged.connect(self._update_buttons)
        lay.addWidget(self.list, 1)
        line = QHBoxLayout()
        self.actions = {}
        for key, text, slot in (("add", "+ Règle", self.add), ("edit", "Modifier…", self.edit),
                                ("remove", "Supprimer", self.remove), ("up", "Monter", lambda: self.move_rule(-1)),
                                ("down", "Descendre", lambda: self.move_rule(1))):
            b = self.actions[key] = QPushButton(text, autoDefault=False)
            b.clicked.connect(lambda _=False, slot=slot: slot())
            line.addWidget(b)
        line.addStretch()
        lay.addLayout(line)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText("Enregistrer")
        buttons.button(QDialogButtonBox.Cancel).setText("Annuler")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self._fill(0)

    def _fill(self, row):
        self.list.blockSignals(True)
        self.list.clear()
        for r in self.rules:
            item = QListWidgetItem(r["label"], self.list)
            item.setToolTip(fixrules.describe_rule(r))
            item.setCheckState(Qt.Checked if r["enabled"] else Qt.Unchecked)
        self.list.blockSignals(False)
        self.list.setCurrentRow(min(row, len(self.rules) - 1))
        self._update_buttons()

    def _update_buttons(self, *_):
        row = self.list.currentRow()
        for key, on in (("edit", row >= 0), ("remove", row >= 0), ("up", row > 0),
                        ("down", 0 <= row < len(self.rules) - 1)):
            self.actions[key].setEnabled(on)

    def add(self):
        d = FixRuleDialog(self)
        if d.exec():
            self.rules.append(d.rule)
            self._fill(len(self.rules) - 1)

    def edit(self):
        row = self.list.currentRow()
        d = FixRuleDialog(self, self.rules[row])
        if d.exec():
            self.rules[row] = d.rule
            self._fill(row)

    def remove(self):
        row = self.list.currentRow()
        del self.rules[row]
        self._fill(row)

    def move_rule(self, step):
        row = self.list.currentRow()
        self.rules.insert(row + step, self.rules.pop(row))
        self._fill(row + step)

    def accept(self):
        self.target[:] = self.rules
        super().accept()
