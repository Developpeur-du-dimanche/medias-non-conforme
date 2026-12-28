"""Fenêtres de correction : un fichier (édition libre) ou plusieurs (actions + aperçu)."""
import os

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMessageBox, QPushButton, QScrollArea, QTableWidget, QTableWidgetItem,
    QVBoxLayout)

from . import fixer, languages
from .audioplayer import listen
from .langedit import LangDelegate, setup_lang_edit
from .probe import FLAGS, find_tool
from .rules import KIND_LABEL
from .subtitles import EXTERNAL_EXTS, detect_charset, guess_from_name
from .subviewer import show_subtitles

PREVIEW_MAX = 1000
MESSAGE_LINES = 6  # hauteur du récapitulatif d'un fichier, au-delà il défile
NO_MKVTOOLNIX = "MKVToolNix est introuvable : seul le renommage est possible."


class _FixDialog(QDialog):
    network_copy = True  # dernier choix, enregistré dans la configuration

    def _footer(self, lay, medias):
        self.network = QCheckBox("Fichiers réseau : toujours modifier une copie (hardlinks indétectables)",
                                 checked=_FixDialog.network_copy)
        self.network.setToolTip("Un partage réseau n'indique pas toujours les hardlinks. Sans copie, modifier la langue,\n"
                                "le titre ou les flags changerait aussi l'autre fichier (torrent en partage).\n"
                                "À décocher seulement si ces fichiers n'ont pas de hardlink : c'est alors immédiat.")
        self.network.setVisible(any(fixer.is_network(m["path"]) for m in medias))
        self.network.toggled.connect(self._network_toggled)
        self.backup = QCheckBox("Garder l'original (.bak) en cas de conversion, d'ajout ou de suppression de pistes", checked=True)
        self.hardlinks = QCheckBox("Ignorer les fichiers liés (hardlinks) au lieu de les séparer")
        self.hardlinks.setToolTip("Par défaut, modifier les pistes d'un fichier lié crée une copie séparée :\n"
                                  "l'autre fichier (torrent en partage) reste intact, mais la copie prend\n"
                                  "sa taille complète sur le disque.")
        self.message = QLabel(wordWrap=True)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.ok = self.buttons.button(QDialogButtonBox.Ok)
        self.ok.setText("Appliquer")
        self.buttons.button(QDialogButtonBox.Cancel).setText("Annuler")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        for w in (self.backup, self.hardlinks, self.network, self.message, self.buttons):
            lay.addWidget(w)

    def _network_toggled(self, on):
        _FixDialog.network_copy = on
        self.update_preview()

    def to_copy(self, jobs):
        """Octets à copier parce que des fichiers réseau sont peut-être liés."""
        return sum(m["size"] for m, c in jobs if c["edits"] and not fixer.rewrites_file(c)
                   and self.network.isChecked() and fixer.is_network(m["path"]))

    def keep_backup(self):
        return self.backup.isChecked()

    def skip_hardlinks(self):
        return self.hardlinks.isChecked()


class EditDialog(_FixDialog):
    FLAG_COLS = list(fixer.FLAG_PROPS)

    def __init__(self, parent, media, issues, mkv_ok):
        super().__init__(parent)
        self.setWindowTitle("Corriger un fichier")
        self.resize(1080, 560)
        self.media = media
        try:
            self.linked = os.stat(media["path"]).st_nlink > 1
        except OSError:
            self.linked = False
        self.convertible = mkv_ok and fixer.convertible(media)
        self.editable = mkv_ok and fixer.tracks_editable(media)     # pour un MP4 : suit la case de conversion
        lay = QVBoxLayout(self)
        if issues:
            text = QLabel("\n".join(f"• {label} : {detail}" for _, label, detail in issues), wordWrap=True)
            text.setTextFormat(Qt.PlainText)
            lay.addWidget(text)
        stem, self.ext = os.path.splitext(media["name"])
        self.name_label = QLabel(f"Nom du fichier (sans {self.ext})", objectName="dim")
        lay.addWidget(self.name_label)
        self.name = QLineEdit(stem)
        lay.addWidget(self.name)
        self.convert = QCheckBox("Convertir en MKV, sans réencodage : permet de modifier les pistes")
        self.convert.setVisible(self.convertible)
        self.convert.toggled.connect(self._convert_toggled)
        lay.addWidget(self.convert)

        heads = ["Supprimer", "Type", "N°", "Codec", "Langue", "Titre"] + [FLAGS[f].capitalize() for f in self.FLAG_COLS]
        self.tracks = [t for t in media["tracks"] if t["type"] != "video"]
        self.table = QTableWidget(0, len(heads), alternatingRowColors=True, showGrid=False)
        self.table.setHorizontalHeaderLabels(heads)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.AllEditTriggers)
        self.table.setItemDelegateForColumn(4, LangDelegate(self.table))
        for t in self.tracks:
            self._add_row(t)
        self.table.resizeColumnsToContents()
        self.table.setColumnWidth(4, 90)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.Stretch)
        self.table.setEnabled(self.editable)
        lay.addWidget(self.table, 1)
        self.subs_btn = QPushButton("Voir les sous-titres…", autoDefault=False)
        self.subs_btn.setEnabled(any(t["type"] == "subtitle" for t in self.tracks))
        self.subs_btn.clicked.connect(self.view_subtitles)
        self.add_btn = QPushButton("Ajouter un sous-titre…", autoDefault=False, enabled=self.editable)
        self.add_btn.setToolTip("SRT, ASS, SSA, VTT ou SUP ; glisser-déposer possible")
        self.add_btn.clicked.connect(self.browse_subtitles)
        self.setAcceptDrops(self.editable)
        self.listen_btn = QPushButton("Écouter l'audio…", autoDefault=False)
        self.listen_btn.setEnabled(any(t["type"] == "audio" for t in self.tracks))
        self.listen_btn.clicked.connect(self.listen)
        actions = QHBoxLayout()
        actions.addWidget(self.add_btn)
        actions.addWidget(self.listen_btn)
        actions.addWidget(self.subs_btn)
        actions.addStretch()
        lay.addLayout(actions)
        self._footer(lay, [media])
        # Hauteur fixe : le récapitulatif s'allonge à chaque case cochée et ne doit pas réduire le tableau.
        self.message.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        scroll = QScrollArea(widgetResizable=True, frameShape=QScrollArea.NoFrame)
        scroll.setFixedHeight(self.message.fontMetrics().lineSpacing() * MESSAGE_LINES + 4)
        lay.replaceWidget(self.message, scroll)
        scroll.setWidget(self.message)
        if not self.editable:
            self.network.hide()
            self.backup.hide()
            self.hardlinks.hide()
        self.hardlinks.toggled.connect(self.update_preview)
        self.name.textChanged.connect(self.update_preview)
        self.table.itemChanged.connect(self.update_preview)
        self.update_preview()

    def _convert_toggled(self, on):
        self.editable = on
        self.name_label.setText(f"Nom du fichier (sans {'.mkv' if on else self.ext})")
        for w in (self.table, self.add_btn):
            w.setEnabled(on)
        self.setAcceptDrops(on)
        self.backup.setVisible(on)
        self.hardlinks.setVisible(on)
        self.update_preview()

    def listen(self):
        t = self.tracks[self.table.currentRow()] if self.table.currentRow() >= 0 else None
        listen(self, self.media, t["n"] if t and t["type"] == "audio" else 1)

    def view_subtitles(self):
        r = self.table.currentRow()
        t = self.tracks[r] if r >= 0 else None
        if not t or t["type"] != "subtitle":
            t = next(x for x in self.tracks if x["type"] == "subtitle")
            r = self.tracks.index(t)
        if "file" in t:
            lang = self.table.item(r, 4).text()
            show_subtitles(self, {**t["file"], "charset": detect_charset(t["file"]["path"], lang)})
            return
        show_subtitles(self, self.media, t["n"])

    def _add_row(self, t):
        self.table.blockSignals(True)  # la ligne doit être complète avant de recalculer l'aperçu
        r = self.table.rowCount()
        self.table.insertRow(r)
        self._check(r, 0, False)
        for c, v in ((1, KIND_LABEL[t["type"]]), (2, t["n"]), (3, t["codec"])):
            item = QTableWidgetItem(str(v))
            item.setFlags(Qt.ItemIsEnabled)
            if "file" in t:
                item.setToolTip(t["file"]["path"])
            self.table.setItem(r, c, item)
        self.table.setItem(r, 4, QTableWidgetItem(t["lang"]))
        self.table.setItem(r, 5, QTableWidgetItem(t["title"]))
        for c, f in enumerate(self.FLAG_COLS, 6):
            self._check(r, c, f in t["flags"])
        self.table.blockSignals(False)

    def browse_subtitles(self):
        pattern = " ".join("*" + e for e in EXTERNAL_EXTS)
        paths, _ = QFileDialog.getOpenFileNames(self, "Ajouter des sous-titres", self.media["folder"],
                                                f"Sous-titres ({pattern})")
        self.add_subtitles(paths)

    def add_subtitles(self, paths):
        tools, errors = {k: find_tool(k) for k in ("ffprobe", "mkvmerge")}, []
        for path in map(os.path.normpath, paths):
            if any("file" in t and t["file"]["path"] == path for t in self.tracks):
                continue
            try:
                source = fixer.read_external(path, tools)
            except fixer.FixError as e:
                errors.append(f"{os.path.basename(path)} : {e}")
                continue
            lang, flags = guess_from_name(source["name"], os.path.splitext(self.media["name"])[0])
            track = {"type": "subtitle", "n": "nouveau", "codec": source["tracks"][0]["codec"],
                     "lang": lang, "title": "", "flags": flags, "file": source}
            self.tracks.append(track)
            self._add_row(track)
            self.table.setCurrentCell(self.table.rowCount() - 1, 4)
        self.table.resizeColumnToContents(2)
        self.subs_btn.setEnabled(any(t["type"] == "subtitle" for t in self.tracks))
        self.update_preview()
        if errors:
            QMessageBox(QMessageBox.Warning, "Sous-titre non ajouté", "\n".join(errors),
                        QMessageBox.Ok, self).open()

    def dragEnterEvent(self, event):
        if any(u.toLocalFile().lower().endswith(EXTERNAL_EXTS) for u in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        self.add_subtitles([u.toLocalFile() for u in event.mimeData().urls() if u.toLocalFile()])

    def _check(self, r, c, on):
        item = QTableWidgetItem()
        item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
        item.setCheckState(Qt.Checked if on else Qt.Unchecked)
        self.table.setItem(r, c, item)

    def _checked(self, r, c):
        return self.table.item(r, c).checkState() == Qt.Checked

    def change(self):
        convert = self.convert.isChecked()
        name = self.name.text().strip() + (".mkv" if convert else self.ext)
        change = {"name": name if name != self.media["name"] else None, "edits": {},
                  "remove": set(), "add": []}
        if convert:
            change["convert"] = True
        if self.editable:
            target = {}
            for r, t in enumerate(self.tracks):
                key = (t["type"], t["n"])
                if self._checked(r, 0):
                    if "file" not in t:
                        change["remove"].add(key)
                    continue
                flags = [f for f in t["flags"] if f not in self.FLAG_COLS]
                flags += [f for c, f in enumerate(self.FLAG_COLS, 6) if self._checked(r, c)]
                values = {"lang": self.table.item(r, 4).text().strip(),
                          "title": self.table.item(r, 5).text().strip(), "flags": flags}
                if "file" in t:
                    change["add"].append({"path": t["file"]["path"], "codec": t["codec"], **values})
                else:
                    target[key] = values
            change["edits"] = fixer.diff(self.media, target)
        return change

    def problem(self, change):
        if change["name"]:
            error = fixer.name_error(change["name"]) or ("" if self.name.text().strip() else "Le nom est vide")
            if error:
                return error
        for a in change["add"]:
            if languages.input_error(a["lang"]):
                return f"{os.path.basename(a['path'])} : {languages.input_error(a['lang'])}"
        for e in change["edits"].values():
            if "lang" in e and languages.input_error(e["lang"]):
                return languages.input_error(e["lang"])
        audio = [t for t in self.tracks if t["type"] == "audio"]
        if audio and all(("audio", t["n"]) in change["remove"] for t in audio):
            return "Au moins une piste audio doit être conservée"
        return ""

    def update_preview(self, *_):
        change = self.change()
        problem = self.problem(change)
        self.ok.setEnabled(not problem and not fixer.is_empty(change))
        lines = fixer.describe_change(self.media, change)
        text = problem or "\n".join("→ " + x for x in lines)
        notes = []  # avant la liste, pour rester visibles sans défiler
        if not text:
            text = ("Modifiez le nom ou les pistes ci-dessus." if self.editable else
                    "Cochez « Convertir en MKV » pour modifier les pistes de ce fichier." if self.convertible else
                    "Pistes modifiables uniquement pour les MKV lisibles, avec MKVToolNix installé.")
        elif change.get("convert") and not problem:
            notes.append(f"La conversion recopie le fichier : prévoir {self.media['size'] / 1073741824:.1f} Go d'espace disque.")
        elif (change["remove"] or change["add"]) and not problem:
            notes.append("Ajouter ou supprimer des pistes réécrit le fichier (sans réencodage) : prévoir l'espace disque.")
        if self.linked and not problem and (change["edits"] or fixer.rewrites_file(change)):
            notes.append("Fichier lié (hardlink) : il sera ignoré." if self.skip_hardlinks() else
                         f"Fichier lié (hardlink) : le lien sera rompu, l'autre fichier reste intact "
                         f"(+{self.media['size'] / 1073741824:.1f} Go sur le disque).")
        elif not problem and self.to_copy([(self.media, change)]):
            notes.append(f"Fichier réseau : modifié sur une copie ({self.media['size'] / 1073741824:.1f} Go), "
                         "au cas où il serait lié à un torrent.")
        text = "\n".join([*notes, text])
        self.message.setTextFormat(Qt.PlainText)
        self.message.setText(text)

    def jobs(self):
        return [(self.media, self.change())]


class BatchFixDialog(_FixDialog):
    def __init__(self, parent, medias, name_texts, mkv_ok):
        super().__init__(parent)
        self.setWindowTitle(f"Corriger {len(medias)} fichiers")
        self.resize(1080, 680)
        self.medias, self._jobs = medias, []
        lay = QVBoxLayout(self)
        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)
        self.opts = {}

        def option(key, label, value=None, hint="", checked=False, mkv=True):
            box = QCheckBox(label, checked=checked)
            box.setEnabled(mkv_ok or not mkv)
            row = grid.rowCount()
            edit = None
            if value is None:
                grid.addWidget(box, row, 0, 1, 2)
            else:
                grid.addWidget(box, row, 0)
                edit = QLineEdit(value, placeholderText=hint)
                edit.setEnabled(checked)
                box.toggled.connect(edit.setEnabled)
                edit.textChanged.connect(lambda: self.timer.start())
                grid.addWidget(edit, row, 1)
            box.toggled.connect(lambda: self.timer.start())
            self.opts[key] = (box, edit)

        self.timer = QTimer(self, singleShot=True, interval=200)
        self.timer.timeout.connect(self.update_preview)
        option("name_texts", "Retirer du nom (séparés par ;)", name_texts, checked=True, mkv=False)
        option("convert", "Convertir les MP4 en MKV, sans réencodage (nécessaire pour corriger leurs pistes)")
        option("audio_lang", "Langue des audios sans langue ou inconnue", "", "ex. fr, en, fr-CA")
        option("sub_lang", "Langue des sous-titres sans langue ou inconnue", "", "ex. fr, en, fr-CA")
        for k in ("audio_lang", "sub_lang"):
            setup_lang_edit(self.opts[k][1])
        option("regions", "Déduire la région du titre : VFF → fr-FR, VFQ → fr-CA (pistes « fr » ou sans langue)")
        option("title_flags", "Ajouter le flag forcé/malentendants quand le titre du sous-titre l'indique")
        option("one_default", "Une seule piste par défaut : garder la première (et en définir une pour l'audio)")

        self.table = QTableWidget(0, 2, alternatingRowColors=True, showGrid=False)
        self.table.setHorizontalHeaderLabels(["Fichier", "Modifications prévues"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setColumnWidth(0, 380)
        self.table.horizontalHeader().setStretchLastSection(True)
        lay.addWidget(self.table, 1)
        self._footer(lay, medias)
        self.opts["convert"][0].setEnabled(mkv_ok and any(map(fixer.convertible, medias)))
        self.backup.hide()  # la conversion est la seule action par lot qui réécrit un fichier
        self.opts["convert"][0].toggled.connect(self.backup.setVisible)
        self.note = "" if mkv_ok else NO_MKVTOOLNIX
        self.update_preview()

    def values(self):
        return {k: (edit.text().strip() if edit else True) if box.isChecked() else ""
                for k, (box, edit) in self.opts.items()}

    def update_preview(self):
        opts = self.values()
        self._jobs = []
        self.table.setRowCount(0)
        for k in ("audio_lang", "sub_lang"):
            if self.opts[k][0].isChecked() and languages.input_error(opts[k]):
                self.ok.setEnabled(False)
                self.message.setText(f"{self.opts[k][0].text()} : {languages.input_error(opts[k])}")
                return
        for m in self.medias:
            change = fixer.propose(m, opts)
            if not fixer.is_empty(change):
                self._jobs.append((m, change))
        shown = self._jobs[:PREVIEW_MAX]
        self.table.setRowCount(len(shown))
        for r, (m, change) in enumerate(shown):
            for c, text in enumerate((m["name"], "\n".join(fixer.describe_change(m, change)))):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                self.table.setItem(r, c, item)
        self.table.resizeRowsToContents()
        locked = sum(not fixer.tracks_editable(m) and not (opts["convert"] and fixer.convertible(m)) for m in self.medias)
        text = f"{len(self._jobs)} fichier(s) à modifier sur {len(self.medias)}."
        if len(self._jobs) > PREVIEW_MAX:
            text += f" Aperçu limité aux {PREVIEW_MAX} premiers."
        if locked:
            text += f" {locked} non MKV ou illisible(s) : renommage seulement."
        converted = [m["size"] for m, c in self._jobs if c.get("convert")]
        if converted:
            text += f" {len(converted)} conversion(s) en MKV : {sum(converted) / 1073741824:.1f} Go à recopier."
        size = self.to_copy(self._jobs)
        if size:
            text += f" Fichiers réseau modifiés sur une copie : {size / 1073741824:.1f} Go à copier au total."
        self.message.setText(f"{text} {self.note}")
        self.ok.setText(f"Corriger {len(self._jobs)} fichier(s)")
        self.ok.setEnabled(bool(self._jobs))

    def accept(self):
        if self.timer.isActive():  # l'aperçu doit correspondre à ce qui sera appliqué
            self.timer.stop()
            self.update_preview()
            return
        if len(self._jobs) > PREVIEW_MAX and QMessageBox.question(
                self, "Confirmer", f"Modifier {len(self._jobs)} fichiers ?") != QMessageBox.Yes:
            return
        super().accept()

    def jobs(self):
        return self._jobs
