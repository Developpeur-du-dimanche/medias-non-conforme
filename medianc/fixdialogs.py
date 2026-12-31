"""Fenêtres de correction : un fichier (édition libre) ou plusieurs (actions + aperçu)."""
import os

from PySide6.QtCore import QEvent, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QScrollArea, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget)

from . import fixer, fixrules, languages
from .audioplayer import listen
from .langedit import LangDelegate, setup_lang_edit
from .probe import FLAGS, find_tool, read_lines
from .ruledialog import FixRulesDialog
from .rules import KIND_LABEL, audio_size, audio_text, lines_text, tracks
from .subtitles import EXTERNAL_EXTS, detect_charset, guess_from_name
from .subviewer import show_subtitles

PREVIEW_MAX = 1000
TITLE_WIDTH = 180   # largeur minimale de la colonne des titres
MESSAGE_LINES = 6  # hauteur du récapitulatif d'un fichier, au-delà il défile
NO_MKVTOOLNIX = "MKVToolNix est introuvable : seul le renommage est possible."


PROPOSED = QColor(240, 180, 90, 60)     # case modifiée par une règle


class LinesThread(QThread):
    """Lit le nombre de lignes des sous-titres de plusieurs fichiers."""
    found = Signal(int, object)     # rang du fichier, nombres (None en cas d'échec)

    def __init__(self, paths, ffprobe, count, parent):
        super().__init__(parent)
        self.paths, self.ffprobe, self.count = paths, ffprobe, count

    def run(self):
        for i, path in enumerate(self.paths):
            lines = read_lines(path, self.ffprobe, self.count, self.isInterruptionRequested)
            if self.isInterruptionRequested():
                return
            self.found.emit(i, lines)


class _FixDialog(QDialog):
    network_copy = True  # dernier choix, enregistré dans la configuration
    reader = None        # lecture du nombre de lignes en cours

    def _rules_panel(self, fix_rules, enabled):
        self.fix_rules = fix_rules
        panel = QWidget(enabled=enabled)
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(0, 0, 0, 0)
        head = QHBoxLayout()
        head.addWidget(QLabel("Règles de correction"), 1)
        self.all_btn = QPushButton(autoDefault=False)
        self.all_btn.clicked.connect(self.toggle_all)
        head.addWidget(self.all_btn)
        lay.addLayout(head)
        self.rule_list = QListWidget(wordWrap=True)
        self.rule_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.rule_list.setToolTip("Les règles cochées le restent pour les prochaines corrections")
        self.rule_list.itemChanged.connect(lambda _: self._remember_rules())
        lay.addWidget(self.rule_list, 1)
        self.lines_info = QLabel(objectName="dim", wordWrap=True, visible=False)
        lay.addWidget(self.lines_info)
        manage = QPushButton("Gérer les règles…", autoDefault=False)
        manage.clicked.connect(self.manage_rules)
        lay.addWidget(manage)
        self._fill_rules()
        return panel

    def _fill_rules(self):
        self.rule_list.blockSignals(True)
        self.rule_list.clear()
        for r in self.fix_rules:
            item = QListWidgetItem(r["label"], self.rule_list)
            item.setToolTip(fixrules.describe_rule(r))
            item.setCheckState(Qt.Checked if r["enabled"] else Qt.Unchecked)
        self.rule_list.blockSignals(False)
        self._update_all_btn()

    def _update_all_btn(self):
        self.all_btn.setText("Tout décocher" if self.fix_rules and all(r["enabled"] for r in self.fix_rules) else "Tout cocher")
        self.all_btn.setEnabled(bool(self.fix_rules))

    def _remember_rules(self):
        """Les coches sont celles de la configuration, enregistrée à la fermeture de la fenêtre."""
        for i, r in enumerate(self.fix_rules):
            r["enabled"] = self.rule_list.item(i).checkState() == Qt.Checked
        self._update_all_btn()
        self.rules_changed()

    def toggle_all(self):
        on = not all(r["enabled"] for r in self.fix_rules)
        for r in self.fix_rules:
            r["enabled"] = on
        self._fill_rules()
        self.rules_changed()

    def checked_rules(self):
        return [r for r in self.fix_rules if r["enabled"]]

    def show_hits(self, hits):
        """hits : {id de règle: texte affiché après son nom}"""
        self.rule_list.blockSignals(True)
        for i, r in enumerate(self.fix_rules):
            self.rule_list.item(i).setText(r["label"] + (f"  ({hits[r['id']]})" if r["id"] in hits else ""))
        self.rule_list.blockSignals(False)

    def manage_rules(self):
        if FixRulesDialog(self, self.fix_rules).exec():
            self._fill_rules()
            self.rules_changed()

    def read_lines(self, medias, count=False):
        ffprobe = find_tool("ffprobe")
        if self.reader or not medias or not ffprobe:
            return
        self.reader = LinesThread([m["path"] for m in medias], ffprobe, count, self)
        self.reader.found.connect(lambda i, lines: self._lines_found(medias, i, lines))
        self.reader.finished.connect(self._lines_done)
        self.lines_info.setText("Comptage des lignes : lecture complète du fichier…" if count else
                                "Lecture du nombre de lignes…")
        self.lines_info.show()
        self.reader.start()

    def _lines_found(self, medias, i, lines):
        subs = tracks(medias[i], "subtitle")
        if not lines or len(lines) != len(subs):
            lines = [None] * len(subs)
        for t, n in zip(subs, lines):
            t["lines"] = n
        if len(medias) > 1:
            self.lines_info.setText(f"Lecture du nombre de lignes… {i + 1} / {len(medias)}")

    def _lines_done(self):
        self.reader.deleteLater()
        self.reader = None
        self.lines_info.hide()
        self.lines_ready()

    def waiting_lines(self):
        """Une règle cochée attend un nombre de lignes : la proposition n'est pas définitive."""
        return self.reader is not None and fixrules.uses_lines(self.checked_rules())

    def done(self, result):
        if self.reader:
            self.reader.finished.disconnect()
            self.reader.requestInterruption()
            self.reader.wait()
            self.reader = None
        super().done(result)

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

    def __init__(self, parent, media, issues, mkv_ok, fix_rules=()):
        super().__init__(parent)
        self.setWindowTitle("Corriger un fichier")
        self.resize(min(1500, self.screen().availableGeometry().width() - 40), 620)
        self.manual = {}    # (ligne, colonne) -> valeur saisie à la main, prioritaire sur les règles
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

        heads = ["Supprimer", "Type", "N°", "Codec et détails", "Langue", "Titre"] + [FLAGS[f].capitalize() for f in self.FLAG_COLS]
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
        self.table.viewport().installEventFilter(self)      # le titre prend la place restante
        self.table.setEnabled(self.editable)
        middle = QHBoxLayout()
        middle.addWidget(self.table, 1)
        self.rules_box = self._rules_panel(fix_rules, self.editable)
        self.rules_box.setFixedWidth(290)
        middle.addWidget(self.rules_box)
        lay.addLayout(middle, 1)
        self.count_btn = QPushButton("Compter les lignes", autoDefault=False)
        self.count_btn.setToolTip("Ce fichier n'indique pas le nombre de lignes de ses sous-titres.\n"
                                  "Les compter demande de le lire en entier : long pour un gros fichier réseau.")
        self.count_btn.clicked.connect(self.count_lines)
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
        actions.addWidget(self.count_btn)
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
        self.table.itemChanged.connect(self._cell_changed)
        self.rules_changed()
        self._show_lines()
        subs = tracks(media, "subtitle")
        if any("lines" not in t for t in subs):      # fichier scanné par une version précédente
            self.read_lines([media])
            self._show_lines()

    def _show_lines(self):
        subs = [(r, t) for r, t in enumerate(self.tracks) if t["type"] == "subtitle" and "file" not in t]
        self.table.blockSignals(True)
        for r, t in subs:
            self.table.item(r, 3).setText(self._details(t))
        self.table.blockSignals(False)
        self.table.resizeColumnToContents(3)
        self._fit_title()
        self.count_btn.setVisible(any(t.get("lines") is None for _, t in subs))
        self.count_btn.setText("Arrêter le comptage" if self.reader and self.reader.count else "Compter les lignes")
        self.count_btn.setEnabled(not self.reader or self.reader.count)

    def count_lines(self):
        if self.reader:
            self.reader.requestInterruption()
            return
        self.read_lines([self.media], count=True)
        self._show_lines()
        self.update_preview()

    def lines_ready(self):
        self._show_lines()
        self.rules_changed()

    def _cell_changed(self, item):
        r, c = item.row(), item.column()
        self.manual[r, c] = item.checkState() == Qt.Checked if c in (0, *self._flag_cols()) else item.text()
        self.table.blockSignals(True)
        item.setBackground(Qt.NoBrush)
        self.table.blockSignals(False)
        self.update_preview()

    def _flag_cols(self):
        return range(6, 6 + len(self.FLAG_COLS))

    def rules_changed(self):
        """Remplit le tableau : valeurs du fichier, puis règles cochées, puis saisies à la main."""
        own = [t for t in self.tracks if "file" not in t]
        target, removed, hits = fixrules.apply(own, self.checked_rules() if self.editable else [])
        self.table.blockSignals(True)
        for r, t in enumerate(self.tracks):
            if "file" in t:
                continue
            key = (t["type"], t["n"])
            want = target[key]
            cells = {0: (False, key in removed), 4: (t["lang"], want["lang"]), 5: (t["title"], want["title"])}
            cells.update({c: (f in t["flags"], f in want["flags"]) for c, f in zip(self._flag_cols(), self.FLAG_COLS)})
            for c, (old, new) in cells.items():
                item, value = self.table.item(r, c), self.manual.get((r, c), new)
                if isinstance(value, bool):
                    item.setCheckState(Qt.Checked if value else Qt.Unchecked)
                else:
                    item.setText(value)
                item.setBackground(PROPOSED if new != old and value == new else Qt.NoBrush)
        self.table.blockSignals(False)
        self.show_hits({k: f"{n} piste{'s' * (n > 1)}" if n else "rien à changer" for k, n in hits.items()})
        self.update_preview()

    def _convert_toggled(self, on):
        self.editable = on
        self.name_label.setText(f"Nom du fichier (sans {'.mkv' if on else self.ext})")
        for w in (self.table, self.add_btn, self.rules_box):
            w.setEnabled(on)
        self.setAcceptDrops(on)
        self.backup.setVisible(on)
        self.hardlinks.setVisible(on)
        self.rules_changed()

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

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Resize and obj is self.table.viewport():
            self._fit_title()
        return super().eventFilter(obj, event)

    def _fit_title(self):
        """Comme une colonne étirée, mais jamais trop étroite pour être lue : le tableau défile alors."""
        others = sum(self.table.columnWidth(c) for c in range(self.table.columnCount()) if c != 5)
        self.table.setColumnWidth(5, max(TITLE_WIDTH, self.table.viewport().width() - others))

    def _details(self, t):
        """« eac3 · 6 canaux · 640 kb/s · ≈ 540 Mo » ou « subrip · 1204 lignes »."""
        more = (audio_text(t), audio_size(t, self.media["duration"])) if t["type"] == "audio" else (lines_text(t),)
        return " · ".join(x for x in (t["codec"], *more) if x)

    def _add_row(self, t):
        self.table.blockSignals(True)  # la ligne doit être complète avant de recalculer l'aperçu
        r = self.table.rowCount()
        self.table.insertRow(r)
        self._check(r, 0, False)
        for c, v in ((1, KIND_LABEL[t["type"]]), (2, t["n"]), (3, self._details(t))):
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
        self._fit_title()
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
        self.ok.setEnabled(not problem and not fixer.is_empty(change) and not self.waiting_lines())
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
    def __init__(self, parent, medias, name_texts, mkv_ok, fix_rules=(), saved=None):
        super().__init__(parent)
        self.setWindowTitle(f"Corriger {len(medias)} fichiers")
        self.resize(1320, 740)
        self.medias, self._jobs = medias, []
        self.saved = {} if saved is None else saved     # options de la dernière correction : {clé: [cochée, texte]}
        lay = QVBoxLayout(self)
        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        top = QHBoxLayout()
        top.addLayout(grid, 1)
        lay.addLayout(top)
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

        rules_box = self._rules_panel(fix_rules, mkv_ok)
        rules_box.setFixedWidth(420)
        rules_box.setMaximumHeight(270)
        top.addWidget(rules_box)

        self.table = QTableWidget(0, 2, alternatingRowColors=True, showGrid=False)
        self.table.setHorizontalHeaderLabels(["Fichier", "Modifications prévues"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setColumnWidth(0, 380)
        self.table.horizontalHeader().setStretchLastSection(True)
        lay.addWidget(self.table, 1)
        self._footer(lay, medias)
        self.opts["convert"][0].setEnabled(mkv_ok and any(map(fixer.convertible, medias)))
        self.opts["convert"][0].toggled.connect(lambda: self._show_backup())
        self.note = "" if mkv_ok else NO_MKVTOOLNIX
        for k, (box, edit) in self.opts.items():
            if k in self.saved and box.isEnabled():
                box.setChecked(self.saved[k][0])
                if edit and k != "name_texts":      # ce texte-là vient du critère sur le nom
                    edit.setText(self.saved[k][1])
        self.timer.stop()
        self.update_preview()

    def values(self):
        return {k: (edit.text().strip() if edit else True) if box.isChecked() else ""
                for k, (box, edit) in self.opts.items()}

    def rules_changed(self):
        self.timer.start()

    def lines_ready(self):
        self.update_preview()

    def _show_backup(self):
        """L'original n'est gardé que si un fichier est réécrit : conversion ou suppression de pistes."""
        self.backup.setVisible(self.opts["convert"][0].isChecked() or any(fixer.rewrites_file(c) for _, c in self._jobs))

    def update_preview(self):
        checked = self.checked_rules()
        opts = {**self.values(), "rules": checked}
        if fixrules.uses_lines(checked):
            self.read_lines([m for m in self.medias if any("lines" not in t for t in tracks(m, "subtitle"))])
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
        rewritten = [m["size"] for m, c in self._jobs if c["remove"] and not c.get("convert")]
        if rewritten:
            text += f" {len(rewritten)} fichier(s) réécrit(s) pour supprimer des pistes : {sum(rewritten) / 1073741824:.1f} Go."
        unknown = sum(any(t.get("lines", 0) is None for t in tracks(m, "subtitle")) for m in self.medias)
        if unknown and fixrules.uses_lines(checked):
            text += f" Nombre de lignes inconnu pour {unknown} fichier(s) : à compter en les corrigeant un par un."
        converted = [m["size"] for m, c in self._jobs if c.get("convert")]
        if converted:
            text += f" {len(converted)} conversion(s) en MKV : {sum(converted) / 1073741824:.1f} Go à recopier."
        size = self.to_copy(self._jobs)
        if size:
            text += f" Fichiers réseau modifiés sur une copie : {size / 1073741824:.1f} Go à copier au total."
        self.message.setText(f"{text} {self.note}")
        self.ok.setText(f"Corriger {len(self._jobs)} fichier(s)")
        self.ok.setEnabled(bool(self._jobs) and not self.waiting_lines())
        self._show_backup()

    def accept(self):
        if self.timer.isActive():  # l'aperçu doit correspondre à ce qui sera appliqué
            self.timer.stop()
            self.update_preview()
            return
        if len(self._jobs) > PREVIEW_MAX and QMessageBox.question(
                self, "Confirmer", f"Modifier {len(self._jobs)} fichiers ?") != QMessageBox.Yes:
            return
        self.saved.update({k: [box.isChecked(), edit.text().strip() if edit and k != "name_texts" else ""]
                           for k, (box, edit) in self.opts.items() if box.isEnabled()})
        super().accept()

    def jobs(self):
        return self._jobs
