"""Modification des tags Radarr / Sonarr sur les fichiers affichés ou sélectionnés."""
from collections import Counter

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QRadioButton, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout)

from . import arr


class TagThread(QThread):
    progress = Signal(str)
    done = Signal(dict, list, bool)  # résultat par instance, erreurs, interrompu

    def __init__(self, jobs, instances, parent=None):
        """jobs : {id d'instance: {"items": {id de fiche: slug}, "add": [...], "remove": [...]}}"""
        super().__init__(parent)
        self.jobs, self.instances = jobs, [i for i in instances if i["id"] in jobs]

    def run(self):
        out, errors, stopped = {}, [], False
        for i in self.instances:
            result = out[i["id"]] = arr.new_tag_result()   # rempli au fur et à mesure : garde ce qui est fait avant une erreur
            job = self.jobs[i["id"]]
            try:
                arr.apply_tags(arr.Client(i["url"], i["key"]), job["items"], job["add"], job["remove"], result,
                               self.progress.emit, self.isInterruptionRequested)
            except arr.Stopped:
                stopped = True
                break
            except arr.ArrError as e:
                errors.append(f"{i['name'] or i['url']} : {e}")
            except Exception as e:  # réponse d'une forme imprévue
                errors.append(f"{i['name'] or i['url']} : réponse inattendue ({type(e).__name__} : {e})")
        self.done.emit(out, errors, stopped)


class TagDialog(QDialog):
    """Case cochée : tag sur toutes les fiches ; décochée : sur aucune ; grisée : inchangé."""

    def __init__(self, parent, store, shown, selected, use_selection):
        super().__init__(parent)
        self.setWindowTitle("Tags Radarr / Sonarr")
        self.resize(620, 620)
        self.wanted = {}  # tag -> True (ajouter partout) ou False (retirer partout)
        self.created = []
        self.known = store.labels()
        self.scopes = [arr.targets(shown), arr.targets(selected)]
        lay = QVBoxLayout(self)
        self.radios = []
        for text, medias, on in (("Fichiers affichés", shown, not use_selection),
                                 ("Fichiers sélectionnés", selected, use_selection)):
            radio = QRadioButton(f"{text} ({len(medias)})", checked=on, enabled=bool(medias))
            radio.toggled.connect(lambda on: on and self.fill())
            self.radios.append(radio)
            lay.addWidget(radio)
        self.note = QLabel(objectName="dim", wordWrap=True)
        lay.addWidget(self.note)
        self.tree = QTreeWidget(rootIsDecorated=False)
        self.tree.setHeaderLabels(["Tag", "Présent sur", "Changement"])
        self.tree.setColumnWidth(0, 230)
        self.tree.setColumnWidth(1, 120)
        self.tree.itemChanged.connect(self._changed)
        lay.addWidget(self.tree, 1)
        row = QHBoxLayout()
        self.new = QLineEdit(placeholderText="Nouveau tag (lettres sans accent, chiffres, tirets)")
        self.new.returnPressed.connect(self.create)
        self.add_btn = QPushButton("Créer", autoDefault=False)
        self.add_btn.clicked.connect(self.create)
        row.addWidget(self.new, 1)
        row.addWidget(self.add_btn)
        lay.addLayout(row)
        self.error = QLabel(wordWrap=True)
        self.error.setStyleSheet("color:#e0655f")
        lay.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.ok = buttons.button(QDialogButtonBox.Ok)
        self.ok.setAutoDefault(False)   # Entrée dans « Nouveau tag » ne doit pas lancer l'application
        self.ok.setDefault(False)
        buttons.button(QDialogButtonBox.Cancel).setText("Annuler")
        buttons.button(QDialogButtonBox.Cancel).setAutoDefault(False)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.fill()

    def scope(self):
        return self.scopes[1 if self.radios[1].isChecked() else 0]

    def fill(self):
        targets, left_out = self.scope()
        notes = []
        if left_out["unlinked"]:
            notes.append(f"{left_out['unlinked']} fichier(s) absents de Radarr/Sonarr seront laissés de côté.")
        if left_out["old"]:
            notes.append(f"{left_out['old']} fichier(s) à synchroniser avant de pouvoir modifier leurs tags "
                         "(relancer un scan).")
        if any(t["app"] == "Sonarr" for t in targets.values()):
            notes.append("Un tag de série vaut pour toute la série, pas seulement pour les épisodes listés.")
        self.note.setText("\n".join(notes))
        self.note.setVisible(bool(notes))
        self.counts = Counter(tag for t in targets.values() for tag in t["tags"])
        self.tree.blockSignals(True)
        self.tree.clear()
        for tag in sorted({*self.known, *self.counts, *self.created}, key=str.casefold):
            n = self.counts[tag]
            item = QTreeWidgetItem(self.tree, [tag, f"{n} / {len(targets)}", ""])
            partial = 0 < n < len(targets)
            # Le troisième état n'a de sens que si le tag n'est présent que sur une partie des fiches.
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable | (Qt.ItemIsUserTristate if partial else Qt.NoItemFlags))
            want = self.wanted.get(tag)
            item.setCheckState(0, Qt.PartiallyChecked if want is None and partial else
                               Qt.Checked if (n > 0 if want is None else want) else Qt.Unchecked)
        self.tree.blockSignals(False)
        self._refresh()

    def _changed(self, item):
        state = item.checkState(0)
        if state == Qt.PartiallyChecked:
            self.wanted.pop(item.text(0), None)
        else:
            self.wanted[item.text(0)] = state == Qt.Checked
        self._refresh()

    def create(self):
        label = self.new.text().strip().lower()
        existing = next((t for t in {*self.known, *self.created} if t.lower() == label), None)
        self.error.setText("")
        if not label:
            return
        if not existing and not arr.TAG_LABEL.fullmatch(label):
            self.error.setText("Radarr et Sonarr n'acceptent que les lettres sans accent, les chiffres et les tirets.")
            return
        if not existing:
            self.created.append(label)
        self.wanted[existing or label] = True
        self.new.clear()
        self.fill()
        for item in self.tree.findItems(existing or label, Qt.MatchExactly):
            self.tree.setCurrentItem(item)

    def _refresh(self):
        total = len(self.scope()[0])
        self.tree.blockSignals(True)
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            tag = item.text(0)
            n, want = self.counts[tag], self.wanted.get(tag)
            item.setText(2, f"ajouté à {total - n}" if want and n < total else
                         f"retiré de {n}" if want is False and n else "")
        self.tree.blockSignals(False)
        n = len(self._changes())
        self.ok.setText(f"Appliquer à {n} fiche(s)" if n else "Appliquer")
        self.ok.setEnabled(n > 0)

    def _changes(self):
        """{(instance, fiche): cible} réellement modifiées"""
        add, remove = ({t for t, w in self.wanted.items() if w is on} for on in (True, False))
        return {k: t for k, t in self.scope()[0].items() if add - set(t["tags"]) or remove & set(t["tags"])}

    def jobs(self):
        out = {}
        for (instance, owner), t in self._changes().items():
            job = out.setdefault(instance, {"items": {}, "add": set(), "remove": set()})
            job["items"][owner] = t["slug"]
            job["add"] |= {x for x, w in self.wanted.items() if w and x not in t["tags"]}
            job["remove"] |= {x for x, w in self.wanted.items() if w is False and x in t["tags"]}
        return {i: {**j, "add": sorted(j["add"]), "remove": sorted(j["remove"])} for i, j in out.items()}
