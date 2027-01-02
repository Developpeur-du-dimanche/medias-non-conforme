import json
import os
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import (QAbstractTableModel, QModelIndex, QSortFilterProxyModel, QStandardPaths,
                            Qt, QTimer, QUrl, Signal)
from PySide6.QtGui import QAction, QColor, QDesktopServices, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
    QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox,
    QProgressBar, QPushButton, QScrollArea, QSplitter, QTableView, QTableWidget, QTableWidgetItem,
    QTextBrowser, QToolButton, QVBoxLayout, QWidget)

from . import arr, fixer, fixrules, languages, report, rules
from .arrdialog import ArrDialog, SyncThread
from .audioplayer import listen
from .fixdialogs import BatchFixDialog, EditDialog, _FixDialog
from .ignored import IgnoreStore
from .langedit import LangCompleter
from .library import Library, in_scope, normalize
from .librarydialog import LibrariesDialog, date_text, find, new_library, scopes
from .probe import find_tool
from .renamedialog import RenameDialog, RenameThread
from .ruledialog import ConditionRow, CustomRuleDialog, FixRulesDialog
from .scriptfilter import ScriptRun, ScriptsDialog, summary, view
from .scanner import ScanThread
from .subviewer import show_subtitles
from .tagdialog import TagDialog, TagThread
from .tagfilter import IN, OUT, TagFilter

STYLE = """
* { font-size: 13px; }
QMainWindow, QDialog { background: #1b1d22; }
QLineEdit, QComboBox { background: #15171b; border: 1px solid #3a3e47; border-radius: 5px; padding: 5px 7px; }
QLineEdit:focus, QComboBox:focus { border-color: #5b9dd9; }
QLineEdit[bad="true"] { border-color: #e0655f; }
QPushButton { background: #2b2f37; border: 1px solid #3a3e47; border-radius: 5px; padding: 6px 14px; }
QPushButton:hover { background: #353a44; }
QPushButton:focus { border-color: #5b9dd9; }
QPushButton:disabled { color: #6b7078; }
QPushButton#primary { background: #2f6fa8; border-color: #2f6fa8; color: white; font-weight: 600; }
QPushButton#primary:hover { background: #3a7fbc; }
QTableView, QTableWidget, QTreeWidget, QListWidget, QTextBrowser { background: #15171b; alternate-background-color: #191b20;
    border: 1px solid #2c3038; border-radius: 5px; gridline-color: #24272e; }
QHeaderView::section { background: #22252b; border: 0; border-right: 1px solid #2c3038; padding: 6px; }
QScrollArea { border: 0; }
QTabBar::tab { background: #22252b; padding: 7px 14px; border-top-left-radius: 5px; border-top-right-radius: 5px; }
QTabBar::tab:selected { background: #353a44; }
QTabWidget::pane { border: 1px solid #2c3038; }
QLabel#dim { color: #9aa0aa; }
QLabel#title { font-weight: 600; font-size: 14px; }
QLabel#count { color: #f0b45a; font-weight: 600; }
QFrame#rule { border-bottom: 1px solid #2c3038; }
QProgressBar { border: 0; background: #2b2f37; border-radius: 3px; max-height: 10px; min-height: 10px; }
QProgressBar::chunk { background: #5b9dd9; border-radius: 3px; }
"""


ALL, MANAGE = "*", "?"      # entrées spéciales de la liste des bibliothèques (interdites dans un chemin)
PATH_HINT = "Dossier à analyser (saisir, parcourir ou glisser-déposer)"


def data_dir():
    base = os.environ.get("MEDIANC_DATA") or os.path.join(
        QStandardPaths.writableLocation(QStandardPaths.GenericDataLocation), "MediaNonConforme")
    os.makedirs(base, exist_ok=True)
    return Path(base)


def load_config(path):
    config = {"root": "", "recursive": True, "network_copy": True, "arr": [], "filters": {},
              "libraries": [], "all": False, "scripts": [],
              "fix_rules": fixrules.examples(), "batch": {}, "rules": rules.default_config()}
    try:
        saved = json.loads(path.read_text("utf-8"))
        config["root"] = str(saved.get("root", ""))
        config["recursive"] = bool(saved.get("recursive", True))
        config["network_copy"] = bool(saved.get("network_copy", True))
        # Avant les bibliothèques, seul le dernier dossier était retenu.
        old_root = [new_library([], normalize(config["root"]), config["recursive"])] if config["root"] else []
        config["libraries"] = [{"name": str(x["name"]), "path": str(x["path"]), "recursive": bool(x["recursive"]),
                                "scanned": str(x["scanned"])} for x in saved["libraries"]] if "libraries" in saved else old_root
        config["all"] = bool(saved.get("all", False)) and bool(config["libraries"])
        config["batch"] = {str(k): [bool(on), str(text)] for k, (on, text) in saved.get("batch", {}).items()}
        filters = saved.get("filters", {})
        config["filters"] = {
            "view": str(filters.get("view", "")), "rule": str(filters.get("rule") or ""),
            "search": str(filters.get("search", "")),
            "scan": str(filters.get("scan") or ""), "days": int(filters.get("days") or 0),
            "script": str(filters.get("script") or ""),
            "tags": {str(t): s for t, s in filters.get("tags", {}).items() if s in (IN, OUT)},
            "sort": int(filters.get("sort", 0)), "descending": bool(filters.get("descending", False))}
        config["scripts"] = [{k: str(s[k]) for k in ("id", "name", "code")} for s in saved.get("scripts", [])]
        config["arr"] = [{k: str(i[k]) for k in ("id", "name", "url", "key")} for i in saved.get("arr", [])]
        for rid, c in config["rules"]["builtin"].items():
            old = saved["rules"]["builtin"].get(rid)
            if old:
                c["enabled"] = bool(old["enabled"])
                c["params"].update({k: v for k, v in old["params"].items() if k in c["params"]})
        for r in saved["rules"]["custom"]:
            if not any(rules.validate_condition(r["scope"], c) for c in r["conditions"]):
                config["rules"]["custom"].append(r)
        if "fix_rules" in saved:
            config["fix_rules"] = [r for r in saved["fix_rules"] if not fixrules.problem(r)]
    except FileNotFoundError:
        pass
    except (ValueError, KeyError, TypeError, AttributeError):
        path.replace(path.with_suffix(".invalide.json"))
    return config


def remaining(elapsed, fraction):
    """Temps restant estimé, ou '' tant que l'estimation n'a pas de sens."""
    if elapsed < 3 or not 0.01 < fraction < 1:
        return ""
    seconds = elapsed * (1 - fraction) / fraction
    if seconds < 60:
        return "moins d'une minute restante"
    minutes = round(seconds / 60)
    return f"environ {minutes // 60} h {minutes % 60:02} restantes" if minutes >= 60 else f"environ {minutes} min restantes"


def file_date(media):
    """Date de modification du fichier, ou '' si elle est inconnue."""
    try:
        return datetime.fromtimestamp(media["mtime"] / 1e9).strftime("%d/%m/%Y %H:%M")
    except (KeyError, OSError, OverflowError, ValueError):
        return ""


class ResultModel(QAbstractTableModel):
    HEADERS = ["Fichier", "État", "Problèmes", "Critères", "Tags", "Dossier", "Taille", "Modifié le"]
    TAGS, FOLDER, SIZE, DATE = 4, 5, 6, 7   # ajoutées à la fin : le tri enregistré désigne une colonne par son rang
    RAW = Qt.UserRole                       # valeur à trier : un nombre plutôt que son texte

    def __init__(self):
        super().__init__()
        self.rows = []  # (média, problèmes)

    def set_rows(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self.HEADERS[section]
        if role == Qt.InitialSortOrderRole and section in (2, self.SIZE, self.DATE):
            return Qt.DescendingOrder.value     # premier clic : le plus de problèmes, le plus gros, le plus récent

    def data(self, index, role=Qt.DisplayRole):
        media, issues = self.rows[index.row()]
        col = index.column()
        if role == self.RAW:
            raw = {2: len(issues), self.SIZE: media["size"], self.DATE: media.get("mtime", 0)}
            return raw[col] if col in raw else self.data(index)
        if role in (Qt.DisplayRole, Qt.ToolTipRole):
            if col == 0:
                return media["name"]
            if col == 1:
                return media.get("status", "")
            if col == 2:
                return len(issues) if role == Qt.DisplayRole else None
            if col == 3:
                sep = " · " if role == Qt.DisplayRole else "\n"
                return sep.join(dict.fromkeys(i[1] for i in issues))
            if col == self.TAGS:
                return (", " if role == Qt.DisplayRole else "\n").join(arr.tags(media))
            if col == self.SIZE:
                return rules.size_text(media["size"])
            if col == self.DATE:
                return file_date(media)
            return media["folder"]
        if role == Qt.TextAlignmentRole and col in (2, self.SIZE, self.DATE):
            return Qt.AlignRight | Qt.AlignVCenter if col == self.SIZE else Qt.AlignCenter
        if role == Qt.ForegroundRole:
            if col == 1:
                return QColor("#7cc48a")
            if col == 2 and issues:
                return QColor("#f0b45a")


class RuleRow(QFrame):
    changed = Signal()
    edit = Signal()
    remove = Signal()

    def __init__(self, label, config, params=(), custom=False, tooltip=""):
        super().__init__(objectName="rule")
        self.config = config
        lay = QVBoxLayout(self)
        lay.setContentsMargins(2, 7, 6, 7)
        top = QHBoxLayout()
        self.box = QCheckBox(label, checked=config["enabled"], toolTip=tooltip or label)
        self.box.toggled.connect(self._toggle)
        self.count = QLabel(objectName="count", toolTip="Fichiers concernés")
        top.addWidget(self.box, 1)
        top.addWidget(self.count)
        if custom:
            for text, tip, sig in (("✎", "Modifier", self.edit), ("✕", "Supprimer", self.remove)):
                b = QToolButton(text=text, toolTip=tip, autoRaise=True)
                b.clicked.connect(sig)
                top.addWidget(b)
        lay.addLayout(top)

        self.body = QWidget()
        form = QVBoxLayout(self.body)
        form.setContentsMargins(22, 0, 0, 0)
        for p in params:
            value = config["params"][p.key]
            if isinstance(p.default, bool):
                w = QCheckBox(p.label, checked=value)
                w.toggled.connect(lambda v, k=p.key: self._param(k, v))
            else:
                caption = QLabel(p.label, objectName="dim")
                form.addWidget(caption)
                w = QLineEdit(value, placeholderText=p.hint)
                caption.setBuddy(w)
                w.textChanged.connect(lambda v, p=p, w=w: self._text(p, v, w))
                if p.langs:
                    LangCompleter(w, multi=True)
                self._mark(p, value, w)
            form.addWidget(w)
        lay.addWidget(self.body)
        self.has_params = bool(params)
        self.body.setVisible(self.has_params and config["enabled"])

    def _toggle(self, on):
        self.config["enabled"] = on
        self.body.setVisible(self.has_params and on)
        self.changed.emit()

    def _param(self, key, value):
        self.config["params"][key] = value
        self.changed.emit()

    def _mark(self, param, value, widget):
        """Encadre le champ en rouge si la valeur est invalide."""
        bad = languages.list_error(value) if param.langs else ""
        if param.regex:
            try:
                rules.re.compile(value)
            except rules.re.error as e:
                bad = f"Regex invalide : {e}"
        widget.setProperty("bad", bool(bad))
        widget.setToolTip(bad)
        widget.style().polish(widget)

    def _text(self, param, value, widget):
        self._mark(param, value, widget)
        self._param(param.key, value)

    def set_count(self, n):
        self.count.setText(str(n) if n else "")


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Médias non conformes")
        self.resize(1320, 820)
        self.setAcceptDrops(True)
        self.dir = data_dir()
        self.config_path = self.dir / "config.json"
        self.db_path = str(self.dir / "medias.sqlite")
        self.config = load_config(self.config_path)
        _FixDialog.network_copy = self.config["network_copy"]
        self.arr = arr.ArrStore(self.dir / "arr.json")
        self.arr.configure(self.config["arr"])
        self.ignored = IgnoreStore(self.dir / "ignores.json")
        self.medias, self.issues, self.hidden = {}, {}, {}   # chemin -> média / problèmes / problèmes ignorés
        self.loaded_scope = None
        self.active, self.thread, self.last_scan = [], None, None
        self.fix_queue, self.fix_total = [], None   # corrections en attente ; bilan depuis le début de la file
        # Filtre par script : exécution en cours, fichiers gardés, bilan ; dirty : les fichiers ont changé depuis
        self.script_id, self.script_run, self.script_kept, self.script_result = "", None, set(), None
        self.script_dirty, self.script_time = True, 0
        self._build()
        self._restore_filters()
        self.eval_timer = QTimer(self, singleShot=True, interval=300)
        self.eval_timer.timeout.connect(self.reevaluate)
        self.table_timer = QTimer(self, singleShot=True, interval=1000)
        self.table_timer.timeout.connect(self.refresh)
        self.load_library()

    # --- Construction ---
    def _build(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(14, 12, 14, 10)

        bar = QHBoxLayout()
        self.library_box = QComboBox(sizeAdjustPolicy=QComboBox.AdjustToMinimumContentsLengthWithIcon,
                                     minimumContentsLength=20, toolTip="Bibliothèque affichée, sans rescanner")
        self.library_box.activated.connect(self.choose_library)
        bar.addWidget(self.library_box)
        self.path = QLineEdit(self.config["root"],
                              placeholderText=PATH_HINT)
        self.path.returnPressed.connect(self.open_path)
        self.path.editingFinished.connect(self.load_library)
        browse = QPushButton("Parcourir…")
        browse.clicked.connect(self.browse)
        self.recursive = QCheckBox("Sous-dossiers", checked=self.config["recursive"])
        self.recursive.toggled.connect(lambda: self.load_library())
        self.reread = QCheckBox("Tout relire", toolTip="Relire aussi les fichiers inchangés depuis le dernier scan")
        self.scan_btn = QPushButton("Scanner", objectName="primary")
        self.scan_btn.clicked.connect(self.toggle_scan)
        self.arr_btn = QPushButton("Radarr / Sonarr…")
        self.arr_btn.clicked.connect(self.open_arr)
        bar.addWidget(self.path, 1)
        for w in (browse, self.recursive, self.reread, self.arr_btn, self.scan_btn):
            bar.addWidget(w)
        root.addLayout(bar)

        split = QSplitter(Qt.Horizontal, childrenCollapsible=False)
        root.addWidget(split, 1)

        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 6, 6, 0)
        ll.addWidget(QLabel("Critères", objectName="title"))
        area = QScrollArea(widgetResizable=True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        holder = QWidget()
        self.rule_lay = QVBoxLayout(holder)
        self.rule_lay.setContentsMargins(0, 0, 0, 0)
        self.rule_lay.setSpacing(0)
        area.setWidget(holder)
        ll.addWidget(area, 1)
        add = QPushButton("+ Critère personnalisé")
        add.clicked.connect(self.add_custom)
        ll.addWidget(add)
        fix_rules = QPushButton("Règles de correction…", toolTip="Corrections proposées automatiquement par « Corriger… »")
        fix_rules.clicked.connect(self.edit_fix_rules)
        ll.addWidget(fix_rules)
        split.addWidget(left)

        self.rule_rows = {}
        for r in rules.BUILTIN:
            row = RuleRow(r.label, self.config["rules"]["builtin"][r.id], r.params)
            row.changed.connect(self.rules_changed)
            self.rule_rows[r.id] = row
            self.rule_lay.addWidget(row)
        self.custom_lay = QVBoxLayout()
        self.custom_lay.setSpacing(0)
        self.rule_lay.addLayout(self.custom_lay)
        self.rule_lay.addStretch()
        for r in self.config["rules"]["custom"]:
            self._add_custom_row(r)

        right = QSplitter(Qt.Vertical, childrenCollapsible=False)
        split.addWidget(right)
        split.setSizes([370, 950])
        split.setStretchFactor(1, 1)

        top = QWidget()
        tl = QVBoxLayout(top)
        tl.setContentsMargins(6, 6, 0, 0)
        filters = QHBoxLayout()
        self.view_filter = QComboBox()
        for text, key in (("Non conformes", "bad"), ("Non conformes nouveaux ou modifiés", "recent"),
                          ("Problèmes ignorés", "ignored"), ("Tous les fichiers", "all")):
            self.view_filter.addItem(text, key)
        self.rule_filter = QComboBox(sizeAdjustPolicy=QComboBox.AdjustToMinimumContentsLengthWithIcon,
                                     minimumContentsLength=22)
        self.search = QLineEdit(placeholderText="Rechercher un fichier ou un dossier", clearButtonEnabled=True)
        self.view_filter.currentIndexChanged.connect(self.refresh)
        self.rule_filter.currentIndexChanged.connect(self.refresh)
        self.search.textChanged.connect(lambda: self.table_timer.start(200))
        self.fix_btn = QPushButton("Corriger…", toolTip="Corriger les fichiers sélectionnés (Ctrl+A pour tout prendre)")
        self.fix_btn.clicked.connect(self.fix_selection)
        self.ignore_btn = QPushButton("Ignorer", toolTip="Ne plus signaler un problème sur les fichiers sélectionnés")
        ignore_menu = QMenu(self)
        ignore_menu.aboutToShow.connect(lambda: (ignore_menu.clear(), self.fill_ignore_menu(ignore_menu)))
        self.ignore_btn.setMenu(ignore_menu)
        self.export_btn = QPushButton("Exporter", toolTip="Exporte les fichiers et problèmes affichés")
        menu = QMenu(self)
        for text, kind in (("Rapport HTML…", "html"), ("Tableau CSV (Excel)…", "csv")):
            menu.addAction(QAction(text, self, triggered=lambda _=False, k=kind: self.export(k)))
        self.export_btn.setMenu(menu)
        filters.addWidget(self.view_filter)
        filters.addWidget(self.rule_filter)
        self.scan_filter = QComboBox(toolTip="Balayage de la vidéo, tel que déclaré par le fichier")
        for text, key in (("Toutes les vidéos", ""), ("Entrelacées", "interlaced"), ("Progressives", "progressive"),
                          ("Balayage inconnu", "unknown")):
            self.scan_filter.addItem(text, key)
        self.scan_filter.currentIndexChanged.connect(self.refresh)
        self.scan_filter.activated.connect(lambda: self.show_all_files(self.scan_filter))
        self.date_filter = QComboBox(toolTip="Date de modification du fichier (téléchargement, remplacement ou correction)")
        for text, days in (("Toutes les dates", 0), ("Modifiés depuis 24 h", 1), ("Modifiés depuis 7 jours", 7),
                           ("Modifiés depuis 30 jours", 30), ("Modifiés depuis 90 jours", 90)):
            self.date_filter.addItem(text, days)
        self.date_filter.currentIndexChanged.connect(self.refresh)
        self.date_filter.activated.connect(lambda: self.show_all_files(self.date_filter))
        self.script_filter = QComboBox(sizeAdjustPolicy=QComboBox.AdjustToMinimumContentsLengthWithIcon,
                                       minimumContentsLength=10, toolTip="Filtrer les fichiers avec un script Python")
        self.script_filter.activated.connect(self.script_chosen)
        self.tag_filter = TagFilter()
        self.tag_filter.changed.connect(self.refresh)
        filters.addWidget(self.tag_filter)
        filters.addStretch()
        filters.addWidget(self.fix_btn)
        filters.addWidget(self.ignore_btn)
        filters.addWidget(self.export_btn)
        tl.addLayout(filters)
        self.tags_btn = QPushButton("Modifier les tags…", toolTip="Ajouter, retirer ou créer des tags Radarr/Sonarr "
                                    "sur les fichiers affichés ou sélectionnés")
        self.tags_btn.clicked.connect(lambda: self.edit_tags(len(self.selected_medias()) > 1))
        search_row = QHBoxLayout()
        search_row.addWidget(self.search, 1)
        search_row.addWidget(self.scan_filter)
        search_row.addWidget(self.date_filter)
        search_row.addWidget(self.script_filter)
        search_row.addWidget(self.tags_btn)
        self.rename_btn = QPushButton("Renommer…", toolTip="Faire renommer les fichiers sélectionnés par "
                                      "Radarr/Sonarr, selon son format de nommage")
        self.rename_btn.clicked.connect(self.rename_selection)
        search_row.addWidget(self.rename_btn)
        tl.addLayout(search_row)

        self.model = ResultModel()
        self.proxy = QSortFilterProxyModel(sortCaseSensitivity=Qt.CaseInsensitive)
        self.proxy.setSortRole(ResultModel.RAW)
        self.proxy.setSourceModel(self.model)
        self.table = QTableView(sortingEnabled=True, alternatingRowColors=True, showGrid=False, wordWrap=False)
        self.table.setModel(self.proxy)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.verticalHeader().hide()
        self.table.sortByColumn(0, Qt.AscendingOrder)
        for col, width in enumerate((290, 70, 85, 200, 110)):
            self.table.setColumnWidth(col, width)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(ResultModel.FOLDER, QHeaderView.Stretch)
        header.setMinimumSectionSize(60)
        for place, (col, width) in enumerate(((ResultModel.SIZE, 80), (ResultModel.DATE, 130)), 1):
            self.table.setColumnWidth(col, width)
            header.moveSection(header.visualIndex(col), place)      # juste après le nom
        self.table.selectionModel().currentRowChanged.connect(self.show_details)
        self.table.selectionModel().selectionChanged.connect(lambda *_: self.update_fix_button())
        self.table.doubleClicked.connect(lambda i: self.reveal(self._media_at(i)))
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.context_menu)
        tl.addWidget(self.table, 1)
        right.addWidget(top)

        bottom = QSplitter(Qt.Horizontal, childrenCollapsible=False)
        self.detail = QTextBrowser(openLinks=False)
        # Différé : l'action remplace le contenu du panneau qui émet le signal.
        self.detail.anchorClicked.connect(lambda url: QTimer.singleShot(0, lambda: self.detail_link(url)))
        heads = ["Type", "N°", "Langue", "Titre", "Codec", "Flags", "Détails"]
        self.tracks = QTableWidget(0, len(heads), showGrid=False, alternatingRowColors=True)
        self.tracks.setHorizontalHeaderLabels(heads)
        self.tracks.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tracks.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tracks.verticalHeader().hide()
        self.tracks.horizontalHeader().setStretchLastSection(True)
        bottom.addWidget(self.detail)
        self.tracks.setToolTip("Double-cliquer sur une piste pour l'écouter ou lire ses sous-titres")
        self.tracks.cellDoubleClicked.connect(lambda row, _col: self.open_track(row))
        self.subs_btn = QPushButton("Voir les sous-titres…", enabled=False)
        self.subs_btn.clicked.connect(lambda: self.open_track(self.tracks.currentRow(), "subtitle"))
        self.listen_btn = QPushButton("Écouter l'audio…", enabled=False)
        self.listen_btn.clicked.connect(lambda: self.open_track(self.tracks.currentRow(), "audio"))
        tracks_box = QWidget()
        bl = QVBoxLayout(tracks_box)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.addWidget(self.tracks, 1)
        actions = QHBoxLayout()
        actions.addWidget(self.listen_btn)
        actions.addWidget(self.subs_btn)
        actions.addStretch()
        bl.addLayout(actions)
        bottom.addWidget(tracks_box)
        bottom.setSizes([400, 550])
        right.addWidget(bottom)
        right.setSizes([500, 230])

        foot = QHBoxLayout()
        self.status = QLabel()
        self.changes_btn = QPushButton("Voir les supprimés et erreurs", visible=False)
        self.changes_btn.clicked.connect(self.show_changes)
        self.queue_btn = QPushButton(visible=False, toolTip="Corrections en attente : cliquer pour en retirer")
        queue_menu = QMenu(self)
        queue_menu.aboutToShow.connect(lambda: self.fill_queue_menu(queue_menu))
        self.queue_btn.setMenu(queue_menu)
        self.progress = QProgressBar(textVisible=False, visible=False)
        foot.addWidget(self.status, 1)
        foot.addWidget(self.changes_btn)
        foot.addWidget(self.queue_btn)
        foot.addWidget(self.progress, 1)
        root.addLayout(foot)

    def _restore_filters(self):
        """Filtres de la dernière fermeture ; reevaluate() écarte ensuite un critère ou un tag disparu."""
        saved = self.config["filters"]
        self.set_script(saved.get("script", ""))
        if not saved:
            return
        for w in (self.view_filter, self.rule_filter, self.search):
            w.blockSignals(True)
        self.view_filter.setCurrentIndex(max(0, self.view_filter.findData(saved["view"])))
        for box, value in ((self.scan_filter, saved["scan"]), (self.date_filter, saved["days"])):
            box.blockSignals(True)
            box.setCurrentIndex(max(0, box.findData(value)))
            box.blockSignals(False)
        if saved["rule"]:
            self.rule_filter.addItem("", saved["rule"])     # libellé posé par reevaluate()
        self.search.setText(saved["search"])
        for w in (self.view_filter, self.rule_filter, self.search):
            w.blockSignals(False)
        self.tag_filter.state = dict(saved["tags"])
        if 0 <= saved["sort"] < self.model.columnCount():
            self.table.sortByColumn(saved["sort"], Qt.DescendingOrder if saved["descending"] else Qt.AscendingOrder)

    def _filters(self):
        header = self.table.horizontalHeader()
        return {"view": self.view_filter.currentData(), "rule": self.rule_filter.currentData() or "",
                "scan": self.scan_filter.currentData(), "days": self.date_filter.currentData(),
                "script": self.script_id, "search": self.search.text(), "tags": dict(self.tag_filter.state),
                "sort": header.sortIndicatorSection(), "descending": header.sortIndicatorOrder() == Qt.DescendingOrder}

    # --- Critères ---
    def _add_custom_row(self, rule, index=-1):
        row = RuleRow(rule["label"], rule, custom=True, tooltip=rules.describe_custom(rule))
        row.changed.connect(self.rules_changed)
        row.edit.connect(lambda: self.edit_custom(rule["id"]))
        row.remove.connect(lambda: self.remove_custom(rule["id"]))
        self.rule_rows[rule["id"]] = row
        self.custom_lay.insertWidget(index, row)

    def add_custom(self):
        d = CustomRuleDialog(self)
        if d.exec():
            self.config["rules"]["custom"].append(d.rule)
            self._add_custom_row(d.rule)
            self.rules_changed()

    def edit_fix_rules(self):
        if FixRulesDialog(self, self.config["fix_rules"]).exec():
            self.save_config()

    def edit_custom(self, rid):
        custom = self.config["rules"]["custom"]
        i = next(i for i, r in enumerate(custom) if r["id"] == rid)
        d = CustomRuleDialog(self, custom[i])
        if d.exec():
            custom[i] = d.rule
            self.rule_rows.pop(rid).deleteLater()
            self._add_custom_row(d.rule, i)
            self.rules_changed()

    def remove_custom(self, rid):
        custom = self.config["rules"]["custom"]
        label = next(r["label"] for r in custom if r["id"] == rid)
        if QMessageBox.question(self, "Supprimer", f"Supprimer le critère « {label} » ?") != QMessageBox.Yes:
            return
        custom[:] = [r for r in custom if r["id"] != rid]
        self.rule_rows.pop(rid).deleteLater()
        self.ignored.forget_rule(rid)
        self.ignored.save()
        self.rules_changed()

    def rules_changed(self):
        self.save_config()
        self.eval_timer.start()

    def evaluate(self, media):
        path, self.script_dirty = media["path"], True
        self.issues[path], self.hidden[path] = self.ignored.split(path, rules.evaluate(media, self.active))

    def reevaluate(self):
        self.active = rules.active_rules(self.config["rules"])
        self.issues, self.hidden, self.script_dirty = {}, {}, True
        for m in self.medias.values():
            self.evaluate(m)
        keep = self.rule_filter.currentData()
        self.rule_filter.blockSignals(True)
        self.rule_filter.clear()
        self.rule_filter.addItem("Tous les critères", None)
        for rid, label, _ in self.active:
            self.rule_filter.addItem(label, rid)
        self.rule_filter.setCurrentIndex(max(0, self.rule_filter.findData(keep)))
        self.rule_filter.blockSignals(False)
        self.tag_filter.set_tags(t for c in self.arr.contexts.values() for f in c.data["files"] for t in f.get("tags", []))
        self.tag_filter.setVisible(self.tag_filter.list.count() > 0)
        self.refresh()

    # --- Résultats ---
    def show_all_files(self, box):
        """On cherche parmi tous les fichiers, pas seulement les non conformes ; l'affichage reste modifiable ensuite."""
        if box.currentData() and self.view_filter.currentData() == "bad":
            self.view_filter.setCurrentIndex(self.view_filter.findData("all"))

    def set_script(self, sid):
        """Choisit le script qui filtre la liste ("" : aucun) et reconstruit la liste des scripts."""
        if self.script_run:
            self.script_run.stop()
            self.script_run = None
        box, scripts = self.script_filter, self.config["scripts"]
        box.clear()
        box.addItem("Aucun script", "")
        for s in scripts:
            box.addItem(s["name"], s["id"])
        box.insertSeparator(box.count())
        box.addItem("Gérer les scripts…", MANAGE)
        self.script_id = sid if any(s["id"] == sid for s in scripts) else ""
        box.setCurrentIndex(box.findData(self.script_id))
        self.script_kept, self.script_result, self.script_dirty, self.script_time = set(), None, True, 0

    def script_chosen(self, index):
        key = self.script_filter.itemData(index)
        if key == MANAGE:
            self.script_filter.setCurrentIndex(self.script_filter.findData(self.script_id))
            self.manage_scripts()
            return
        self.set_script(key)
        self.show_all_files(self.script_filter)
        self.refresh()

    def manage_scripts(self):
        d = ScriptsDialog(self, self.config["scripts"], self.script_id, self.script_views)
        if d.exec():
            old = self.script_id
            self.config["scripts"] = d.scripts
            self.set_script(d.chosen)
            if self.script_id != old:
                self.show_all_files(self.script_filter)
            self.save_config()
            self.refresh()
        d.deleteLater()

    def script_views(self):
        return [view(m, self.issues.get(p, [])) for p, m in self.medias.items()]

    def start_script(self):
        """Relance le script si des fichiers ont changé ; la liste garde le résultat précédent en attendant."""
        if not self.script_id or not self.script_dirty or self.script_run or not self.medias:
            return
        if self.thread and time.monotonic() - self.script_time < 5:
            return      # pendant un scan, les fichiers changent sans arrêt
        code = next(s["code"] for s in self.config["scripts"] if s["id"] == self.script_id)
        self.script_dirty = False
        self.script_run = ScriptRun(self, code, self.script_views())
        self.script_run.done.connect(self.on_script_done)

    def on_script_done(self, result):
        self.script_run, self.script_time = None, time.monotonic()
        self.script_kept, self.script_result = result["kept"], result
        self.refresh()

    def refresh(self):
        self.start_script()
        selected = self._media_at(self.table.currentIndex())
        view, rid = self.view_filter.currentData(), self.rule_filter.currentData()
        needle, scan = rules.fold(self.search.text().strip()), self.scan_filter.currentData()
        days = self.date_filter.currentData()
        since = time.time_ns() - days * 86400 * 10 ** 9 if days else 0
        rows = []
        for path, m in self.medias.items():
            issues = (self.hidden if view == "ignored" else self.issues).get(path, [])
            if rid:
                issues = [i for i in issues if i[0] == rid]
            if not issues and (view != "all" or rid):
                continue
            if view == "recent" and not m.get("status"):
                continue
            if self.script_id and path not in self.script_kept:
                continue
            if days and m.get("mtime", 0) < since:
                continue
            if scan and not rules.has_scan(m, scan):
                continue
            if self.tag_filter.state and not self.tag_filter.accepts(arr.tags(m)):
                continue
            if needle and needle not in rules.fold(path):
                continue
            rows.append((m, issues))
        self.model.set_rows(rows)
        self.table.setColumnHidden(ResultModel.TAGS, not self.arr.contexts)
        self.tags_btn.setVisible(bool(self.arr.contexts))
        counts = Counter(r for issues in self.issues.values() for r in {i[0] for i in issues})
        for key, row in self.rule_rows.items():
            row.set_count(counts[key])
        self.export_btn.setEnabled(any(i for _, i in rows))
        if selected:
            for i, (m, _) in enumerate(rows):
                if m["path"] == selected["path"]:
                    self.table.setCurrentIndex(self.proxy.mapFromSource(self.model.index(i, 0)))
                    break
        self.show_details(self.table.currentIndex())
        self.update_fix_button()
        self.update_status()

    def update_status(self, prefix=""):
        if self.thread:
            return
        self.status.setToolTip("")
        if not self.medias:
            self.status.setText("Aucun fichier connu ici : lancez un scan." if self.loaded_scope and self.loaded_scope[0]
                                else "Choisissez un dossier puis lancez un scan.")
            return
        bad = sum(1 for i in self.issues.values() if i)
        text = f"{bad} non conforme(s) sur {len(self.medias)} · {self.model.rowCount()} affiché(s)"
        ignored = sum(1 for i in self.hidden.values() if i)
        if ignored:
            text += f" · {ignored} avec problèmes ignorés"
        result = self.script_result
        if self.script_run:
            text += "   |   Script en cours…"
        elif self.script_id and result and (result["fatal"] or result["errors"]):
            note = "Script : " + summary(result, len(self.medias))
            self.status.setToolTip(note)
            text = (note if len(note) <= 110 else note[:109] + "…") + "   |   " + text
        if self.last_scan:
            s = self.last_scan
            text += (f"   |   Dernier scan : {s['new']} nouveau(x), {s['modified']} modifié(s), "
                     f"{len(s['removed'])} supprimé(s)")
            if s["errors"]:
                text += f", {len(s['errors'])} emplacement(s) inaccessible(s)"
            if s["stopped"]:
                text += " (interrompu)"
        elif not self.config["all"]:
            known = find(self.config["libraries"], self.current_root())
            if known and date_text(known["scanned"]):
                text += f"   |   Dernier scan le {date_text(known['scanned'])}"
        self.status.setText(text)

    def _media_at(self, index):
        return self.model.rows[self.proxy.mapToSource(index).row()][0] if index.isValid() else None

    def show_details(self, index, _prev=None):
        media = self._media_at(index)
        self.tracks.setRowCount(0)
        self.subs_btn.setEnabled(bool(media and rules.tracks(media, "subtitle")))
        self.listen_btn.setEnabled(bool(media and rules.tracks(media, "audio")))
        if not media:
            self.detail.setHtml("<p style='color:#9aa0aa'>Sélectionnez un fichier pour voir ses problèmes et ses pistes.</p>")
            return
        e = report.escape

        def listing(issues, action, text):
            groups = {}
            for rid, label, d in issues:
                groups.setdefault((rid, label), []).append(e(d))
            return "".join(f"<li><b>{e(label)}</b> &nbsp;<a style='color:#5b9dd9' href='{action}:{rid}'>{text}</a>"
                           f"<br>{'<br>'.join(details)}</li>" for (rid, label), details in groups.items())
        items = listing(self.issues.get(media["path"], []), "ignore", "Ignorer")
        hidden = listing(self.hidden.get(media["path"], []), "restore", "Ne plus ignorer")
        self.detail.setHtml(f"<b>{e(media['name'])}</b>"
                            f"<div style='color:#9aa0aa'>{rules.size_text(media['size'])} · "
                            f"{media['duration'] / 60:.0f} min</div>"
                            + (f"<ul>{items}</ul>" if items else "<p>Aucun problème.</p>")
                            + (f"<div style='color:#9aa0aa'><p>Ignorés sur ce fichier :</p><ul>{hidden}</ul></div>"
                               if hidden else "")
                            + self.arr_html(media))
        self.tracks.setRowCount(len(media["tracks"]))
        for r, t in enumerate(media["tracks"]):
            extra = (rules.video_text(t) if t["type"] == "video"
                     else rules.audio_text(t) if t["type"] == "audio" else rules.lines_text(t))
            values = (rules.KIND_LABEL[t["type"]], t["n"], rules.norm_lang(t["lang"]) or "—",
                      t["title"], t["codec"], rules.flags_text(t), extra)
            for c, v in enumerate(values):
                self.tracks.setItem(r, c, QTableWidgetItem(str(v)))
            self.tracks.item(r, 2).setToolTip(languages.name(t["lang"]) or "Langue non définie ou inconnue")
        self.tracks.resizeColumnsToContents()

    def open_track(self, row, kind=None):
        """Ouvre la piste de cette ligne ; kind : à défaut, la première piste de ce type."""
        media = self._media_at(self.table.currentIndex())
        if not media:
            return
        track = media["tracks"][row] if 0 <= row < len(media["tracks"]) else None
        if kind and (not track or track["type"] != kind):
            track = next(iter(rules.tracks(media, kind)), None)
        if track and track["type"] == "subtitle":
            show_subtitles(self, media, track["n"])
        elif track and track["type"] == "audio":
            listen(self, media, track["n"])

    def context_menu(self, pos):
        media = self._media_at(self.table.indexAt(pos))
        if not media:
            return
        menu = QMenu(self)
        if self.can_fix():
            menu.addAction("Corriger…", self.fix_selection)
        self.fill_ignore_menu(menu.addMenu("Ignorer"))
        if self.arr.contexts and not self.thread:
            menu.addAction("Modifier les tags…", lambda: self.edit_tags(True))
            menu.addAction("Renommer via Radarr/Sonarr…", self.rename_selection)
        menu.addAction("Afficher dans l'Explorateur", lambda: self.reveal(media))
        menu.addAction("Copier le chemin", lambda: QApplication.clipboard().setText(media["path"]))
        page, torrent = arr.page_url(media), arr.torrent_url(media)
        if page or torrent:
            menu.addSeparator()
        if page:
            app = media["arr"]["ctx"].data["app"]
            menu.addAction(f"Ouvrir la fiche {app}", lambda: QDesktopServices.openUrl(QUrl(page)))
        if torrent:
            menu.addAction("Ouvrir la fiche du torrent", lambda: QDesktopServices.openUrl(QUrl(torrent)))
            menu.addAction("Copier le lien du torrent", lambda: QApplication.clipboard().setText(torrent))
        menu.exec(self.table.viewport().mapToGlobal(pos))

    # --- Problèmes ignorés ---
    def fill_ignore_menu(self, menu):
        """Critères à ignorer, puis à rétablir, pour les fichiers sélectionnés."""
        paths = [m["path"] for m in self.selected_medias()]
        for source, on, title in ((self.issues, True, "Ignorer"), (self.hidden, False, "Ne plus ignorer")):
            found = {}
            for p in paths:
                for rid, label in {i[:2] for i in source.get(p, [])}:
                    found.setdefault((rid, label), []).append(p)
            if not found:
                continue
            menu.addSection(title)
            for (rid, label), ps in sorted(found.items(), key=lambda x: x[0][1]):
                text = label.replace("&", "&&") + (f" ({len(ps)} fichiers)" if len(ps) > 1 else "")
                menu.addAction(text, lambda ps=ps, r=rid, on=on: self.set_ignored(ps, [r], on))
            if len(found) > 1:
                menu.addAction("Tous ces problèmes", lambda rids=[r for r, _ in found], ps=paths, on=on, src=source:
                               self.set_ignored(ps, rids, on, src))

    def set_ignored(self, paths, rids, on, source=None):
        """source : ne toucher, pour chaque fichier, qu'aux critères réellement présents."""
        row = self.table.currentIndex().row()
        for p in paths:
            self.ignored.set(p, {i[0] for i in source[p]} & set(rids) if source else rids, on)
        for p in paths:
            if p in self.medias:
                self.evaluate(self.medias[p])
        try:
            self.ignored.save()
        except OSError as e:
            QMessageBox.critical(self, "Enregistrement impossible", f"{e.strerror or e}\n{self.ignored.path}")
        self.refresh()
        if not self.table.currentIndex().isValid() and self.proxy.rowCount():   # ligne partie : passer à la suivante
            self.table.setCurrentIndex(self.proxy.index(min(max(row, 0), self.proxy.rowCount() - 1), 0))

    def detail_link(self, url):
        media = self._media_at(self.table.currentIndex())
        pages = {"torrent": arr.torrent_url, "arr": arr.page_url}
        if media and url.scheme() in pages:
            QDesktopServices.openUrl(QUrl(pages[url.scheme()](media)))
        elif media:
            self.set_ignored([media["path"]], [url.path()], url.scheme() == "ignore")

    def reveal(self, media):
        if not media:
            return
        if sys.platform == "win32":
            subprocess.Popen(f'explorer /select,"{media["path"]}"')
        else:
            subprocess.Popen(["xdg-open", media["folder"]])

    # --- Bibliothèque et scan ---
    def current_root(self):
        text = self.path.text().strip().strip('"')
        return normalize(text) if text else ""

    def current_scopes(self):
        """[(dossier, sous-dossiers)] affichés et scannés."""
        if self.config["all"]:
            return scopes(self.config["libraries"])
        root = self.current_root()
        return [(root, self.recursive.isChecked())] if root else []

    def list_libraries(self):
        box, libraries, root = self.library_box, self.config["libraries"], self.current_root()
        box.clear()
        for x in libraries:
            box.addItem(x["name"], x["path"])
            box.setItemData(box.count() - 1, x["path"], Qt.ToolTipRole)
        if len(libraries) > 1:
            box.addItem("Toutes les bibliothèques", ALL)
        known = find(libraries, root)
        if self.config["all"]:
            current = box.findData(ALL)
        elif known:
            current = libraries.index(known)
        else:
            box.insertItem(0, "Autre dossier" if root else "Aucune bibliothèque", None)
            current = 0
        box.insertSeparator(box.count())
        box.addItem("Gérer les bibliothèques…", MANAGE)
        box.setCurrentIndex(max(0, current))
        self.recursive.setEnabled(not self.thread and not self.config["all"])
        self.path.setPlaceholderText(f"{len(libraries)} dossiers affichés ensemble" if self.config["all"] else PATH_HINT)

    def choose_library(self, index):
        key = self.library_box.itemData(index)
        if key == MANAGE:
            self.list_libraries()       # remet la bibliothèque affichée dans la liste
            self.manage_libraries()
        elif key == ALL:
            self.config["all"] = True
            self.path.clear()
            self.load_library()
        elif key:
            self.recursive.blockSignals(True)
            self.recursive.setChecked(find(self.config["libraries"], key)["recursive"])
            self.recursive.blockSignals(False)
            self.path.setText(key)
            self.load_library()

    def manage_libraries(self):
        old = self.config["libraries"]
        lib = Library(self.db_path)
        counts = {x["path"]: lib.count(x["path"], x["recursive"]) for x in old}
        lib.close()
        d = LibrariesDialog(self, old, counts)
        if d.exec():
            self.set_libraries(d.libraries)

    def set_libraries(self, libraries):
        gone = [x for x in self.config["libraries"] if not find(libraries, x["path"])]
        lib = Library(self.db_path)
        for x in gone:
            lib.forget(x["path"], x["recursive"], [(k["path"], k["recursive"]) for k in libraries])
        lib.close()
        self.config["libraries"] = libraries
        root = self.current_root()
        known = find(libraries, root)
        if known:
            self.recursive.blockSignals(True)
            self.recursive.setChecked(known["recursive"])
            self.recursive.blockSignals(False)
        elif find(gone, root) or self.config["all"] and len(libraries) < 2:
            self.config["all"] = False
            self.path.setText(libraries[0]["path"] if libraries else "")
        self.load_library(force=True)

    def open_path(self):
        """Entrée : affiche un dossier déjà connu ; ne scanne que s'il ne l'est pas."""
        self.load_library()
        if not self.medias:
            self.toggle_scan()

    def load_library(self, force=False):
        """Affiche ce qui est déjà connu pour ce dossier, sans rien relire."""
        if self.thread:
            return
        root = self.current_root()
        if root:
            self.config["all"] = False
        known = find(self.config["libraries"], root)
        if known:
            known["recursive"] = self.recursive.isChecked()
        scope = self.current_scopes()
        if scope == self.loaded_scope and not force:
            return
        if not force:
            self.last_scan = None
            self.changes_btn.hide()
        self.loaded_scope = scope
        medias = []
        if scope:
            lib = Library(self.db_path)
            for s in scope:
                medias += lib.load(*s)
            lib.close()
        self.list_libraries()
        self.arr.attach_all(medias)
        self.medias = {m["path"]: m for m in medias}
        self.save_config()
        self.reevaluate()

    def browse(self):
        folder = QFileDialog.getExistingDirectory(self, "Dossier à analyser", self.path.text())
        if folder:
            self.path.setText(os.path.normpath(folder))
            self.load_library()

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and not self.thread:
            event.acceptProposedAction()

    def dropEvent(self, event):
        local = event.mimeData().urls()[0].toLocalFile()
        if local:
            self.path.setText(os.path.normpath(local))
            self.load_library()

    def toggle_scan(self):
        if self.thread:
            if self.fixing():
                self.fix_total["cancelled"] += sum(len(b["jobs"]) for b in self.fix_queue)
                self.unqueue(list(self.fix_queue))
            self.thread.requestInterruption()
            self.scan_btn.setEnabled(False)
            self.status.setText("Arrêt en cours…")
            return
        root = self.current_root()
        if not self.config["all"] and not (root and os.path.exists(root)):
            QMessageBox.warning(self, "Chemin introuvable", f"Ce chemin n'existe pas ou n'est pas accessible :\n{root or '(vide)'}")
            return
        ffprobe = find_tool("ffprobe")
        if not ffprobe:
            QMessageBox.critical(self, "ffprobe introuvable", "Installez FFmpeg et ajoutez-le au PATH.")
            return
        self.load_library()
        self.changes_btn.hide()
        self._set_scanning(True)
        self.status.setText("Recherche des fichiers…")
        self.thread = ScanThread(self.current_scopes(), self.reread.isChecked(),
                                 ffprobe, find_tool("mkvmerge"), self.db_path, self)
        self.thread.batch.connect(self.on_batch)
        self.thread.done.connect(self.on_done)
        self.thread.start()

    def _set_scanning(self, on):
        self.scan_btn.setText("Arrêter" if on else "Scanner")
        self.scan_btn.setEnabled(True)
        for w in (self.library_box, self.path, self.recursive, self.reread, self.arr_btn):
            w.setEnabled(not on)
        self.recursive.setEnabled(not on and not self.config["all"])
        self.progress.setVisible(on)
        self.progress.setRange(0, 0)
        self.update_fix_button()

    def on_batch(self, medias, done, total):
        for m in medias:
            self.arr.attach(m)
            self.medias[m["path"]] = m
            self.evaluate(m)
        self.progress.setRange(0, max(total, 1))
        self.progress.setValue(done)
        if self.scan_btn.isEnabled():
            self.status.setText(f"Analyse : {done} / {total}")
        if medias and not self.table_timer.isActive():
            self.table_timer.start(1000)

    def on_done(self, result):
        self.thread.wait()
        self.thread.deleteLater()
        self.thread = None
        self._set_scanning(False)
        self.last_scan = result
        if not result["fatal"]:
            self.remember_scan(result)
        self.changes_btn.setVisible(bool(result["removed"] or result["errors"]))
        self.load_library(force=True)
        if result["fatal"]:
            QMessageBox.critical(self, "Erreur pendant le scan", result["fatal"])
        elif not result["stopped"]:
            self.start_sync()

    def remember_scan(self, result):
        """Ajoute le dossier scanné aux bibliothèques, sauf s'il est dans l'une d'elles, et date les scans complets."""
        libraries, scanned = self.config["libraries"], self.current_scopes()
        for path, sub in scanned:
            inside = any(x["recursive"] and in_scope(path, x["path"], True) for x in libraries)
            if not find(libraries, path) and not inside and os.path.isdir(path):
                libraries.append(new_library(libraries, path, sub))
        if not result["stopped"]:
            now = datetime.now().isoformat(timespec="seconds")
            for x in libraries:
                covered = any(in_scope(x["path"], p, True) if sub else find([x], p) and not x["recursive"]
                              for p, sub in scanned)
                if covered and not any(in_scope(x["path"], e, True) for e in result["errors"]):
                    x["scanned"] = now

    def show_changes(self):
        s = self.last_scan
        d = QDialog(self, windowTitle="Dernier scan")
        d.resize(820, 460)
        text = QTextBrowser()
        lines = []
        if s["removed"]:
            lines += [f"SUPPRIMÉS OU DÉPLACÉS ({len(s['removed'])})", *s["removed"], ""]
        if s["errors"]:
            lines += [f"INACCESSIBLES ({len(s['errors'])})", *(f"{p} : {e}" for p, e in s["errors"].items())]
        text.setPlainText("\n".join(lines))
        QVBoxLayout(d).addWidget(text)
        d.exec()

    # --- Radarr / Sonarr ---
    def open_arr(self):
        d = ArrDialog(self, self.config["arr"], self.arr)
        if d.exec():
            self.config["arr"] = d.instances()
            ids = {i["id"] for i in self.config["arr"]}
            self.arr.data = {k: v for k, v in self.arr.data.items() if k in ids}
            self.save_config()
            if ids:
                self.start_sync()
            else:
                self.arr.save()
                self.arr.configure([])
                self.load_library(force=True)
        d.deleteLater()

    def start_sync(self):
        if self.thread or not self.config["arr"]:
            return
        self.thread = SyncThread(self.config["arr"], self.arr.data, self)
        self._set_scanning(True)
        self.status.setText("Synchronisation Radarr / Sonarr…")
        self.thread.progress.connect(lambda t: self.scan_btn.isEnabled() and self.status.setText(t))
        self.thread.done.connect(self.on_sync_done)
        self.thread.start()

    def on_sync_done(self, data, errors, stopped):
        self.thread.wait()
        self.thread.deleteLater()
        self.thread = None
        self._set_scanning(False)
        self.arr.data.update(data)
        self.arr.save()
        self.arr.configure(self.config["arr"])
        self.load_library(force=True)
        notes = list(errors)
        for i, ctx in self.arr.contexts.items():
            unused = [k for k in ctx.data["naming"] if k not in ctx.by_naming
                      and any(f["naming"] == k for f in ctx.data["files"])]
            if i in data and unused:
                notes.append(f"{ctx.name} : le format de nommage ({', '.join(unused)}) ne contient pas "
                             "{Custom Formats}, les noms ne peuvent pas être vérifiés.")
        linked = sum(bool(m["arr"] and m["arr"]["file"]) for m in self.medias.values())
        text = "Synchronisation interrompue" if stopped else "Synchronisation terminée"
        self.status.setText(f"{self.status.text()}   |   {text} : {linked} fichier(s) reconnu(s)")
        if notes:
            box = QMessageBox(QMessageBox.Warning, "Radarr / Sonarr", "\n".join(notes), QMessageBox.Ok, self)
            box.setTextFormat(Qt.PlainText)
            box.open()

    def edit_tags(self, use_selection):
        shown = [m for m, _ in self.model.rows]
        if self.thread or not shown:
            return
        d = TagDialog(self, self.arr, shown, self.selected_medias(), use_selection)
        if d.exec():
            self.start_tags(d.jobs())
        d.deleteLater()

    def start_tags(self, jobs):
        if self.thread or not jobs:
            return
        self.thread = TagThread(jobs, self.config["arr"], self)
        self._set_scanning(True)
        self.status.setText("Modification des tags…")
        self.thread.progress.connect(lambda t: self.scan_btn.isEnabled() and self.status.setText(t))
        self.thread.done.connect(self.on_tags_done)
        self.thread.start()

    def on_tags_done(self, results, errors, stopped):
        self.thread.wait()
        self.thread.deleteLater()
        self.thread = None
        self._set_scanning(False)
        for instance, result in results.items():
            self.arr.set_tags(instance, result)
        self.arr.save()
        self.reevaluate()
        gone = sum(r["gone"] for r in results.values())
        self.status.setText(f"Tags modifiés sur {sum(len(r['changed']) for r in results.values())} fiche(s)"
                            + (" (interrompu)" if stopped else ""))
        notes = list(errors)
        if gone:
            notes.append(f"{gone} fiche(s) n'existent plus dans Radarr/Sonarr : relancez un scan.")
        if notes:
            box = QMessageBox(QMessageBox.Warning, "Tags", "\n".join([self.status.text(), "", *notes]), QMessageBox.Ok, self)
            box.setTextFormat(Qt.PlainText)
            box.open()

    def rename_selection(self):
        medias = self.selected_medias()
        if self.thread or not medias or not self.arr.contexts:
            return
        d = RenameDialog(self, medias, self.config["arr"])
        if d.exec():
            self.start_rename(d.jobs())
        d.deleteLater()

    def start_rename(self, rows):
        if self.thread or not rows:
            return
        self.thread = RenameThread(rows, self.config["arr"], self.db_path, self)
        self._set_scanning(True)
        self.thread.progress.connect(self.on_rename_progress)
        self.thread.done.connect(self.on_rename_done)
        self.thread.start()

    def on_rename_progress(self, i, total, name):
        self.progress.setRange(0, total)
        self.progress.setValue(i)
        if self.scan_btn.isEnabled():
            self.status.setText(f"Renommage {i + 1} / {total} · {name}")

    def on_rename_done(self, result):
        self.thread.wait()
        self.thread.deleteLater()
        self.thread = None
        self._set_scanning(False)
        for old, new, media, server_path in result["renamed"]:
            media["arr"]["file"]["path"] = server_path
            self.ignored.renamed(old, new)
        self.ignored.save()
        self.arr.save()
        self.arr.configure(self.config["arr"])
        self.load_library(force=True)
        self.status.setText(f"{len(result['renamed'])} fichier(s) renommé(s)" + (" (interrompu)" if result["stopped"] else ""))
        notes = result["failed"] + [f"{os.path.basename(p)} : {e}" for p, e in result["errors"][:10]]
        if len(result["errors"]) > 10:
            notes.append(f"… et {len(result['errors']) - 10} autre(s)")
        if notes:
            box = QMessageBox(QMessageBox.Warning, "Renommage", "\n".join([self.status.text(), "", *notes]), QMessageBox.Ok, self)
            box.setTextFormat(Qt.PlainText)
            box.open()

    def arr_html(self, media):
        """Release d'origine et explication des écarts, pour le panneau de détails."""
        link, e = media.get("arr"), report.escape
        if not link or not link["file"]:
            return ""
        ctx, f = link["ctx"], link["file"]
        # Les adresses ne sont pas dans les liens : Qt n'y décode pas les « &amp; »
        links = []
        if arr.page_url(media):
            links.append(("arr", f"Voir la fiche {ctx.data['app']}"))
        if arr.torrent_url(media):
            links.append(("torrent", f"Voir la fiche sur {f['indexer']}" if f["indexer"] else "Voir la fiche du torrent"))
        pages = " · ".join(f"<a style='color:#5b9dd9' href='{k}:'>{e(text)}</a>" for k, text in links)
        pages = f"<p>{pages}</p>" if pages else ""
        late = arr.unseen(media)
        if late:
            pages = f"<p>{e(late)}. Dans Radarr : « Refresh &amp; Scan » sur le film, puis relancer un scan ici.</p>" + pages
        if f.get("missing"):
            return pages
        if not f["release"]:
            return f"<p><b>{e(ctx.name)}</b> : release d'origine inconnue.</p>{pages}"
        date = arr.dated(f)
        out = (f"<p><b>{e(ctx.name)}</b>, release ({e(f['source'])}) :<br>{e(f['release'])}"
               + (f"<br>{date.capitalize()}" if date else "") + f"</p>{pages}")
        c, profile = arr.comparison(media), ctx.profile(f)
        if profile:
            out += f"<p>Profil de qualité : {e(profile['name'])}</p>"
        if c:
            out += f"<p>Custom formats attendus dans le nom : {e(', '.join(c['expected']) or 'aucun')}</p>"
            for name in c["missing"] + c["extra"]:
                kind = "manquant" if name in c["missing"] else "en trop"
                lines = "<br>".join(e(x) for x in ctx.explain(name, f["release"]))
                score = f", score {profile['scores'][name]:+d}" if profile else ""
                out += f"<p><b>{e(name)}</b> ({kind}{score})<br><span style='color:#9aa0aa'>{lines}</span></p>"
            if c["ignored"]:
                out += f"<p>Écarts ignorés, non appliqués par ce profil : {e(', '.join(c['ignored']))}</p>"
        return out

    # --- Corrections ---
    def selected_medias(self):
        return [self._media_at(i) for i in self.table.selectionModel().selectedRows()]

    def update_fix_button(self):
        n = len(self.table.selectionModel().selectedRows())
        self.fix_btn.setText(f"Corriger ({n})…" if n > 1 else "Corriger…")
        self.fix_btn.setEnabled(n > 0 and self.can_fix())
        self.rename_btn.setEnabled(n > 0 and bool(self.arr.contexts) and not self.thread)
        self.tags_btn.setEnabled(self.model.rowCount() > 0 and not self.thread)
        self.ignore_btn.setEnabled(any(self.issues.get(m["path"]) or self.hidden.get(m["path"])
                                       for m in self.selected_medias()))

    def fixing(self):
        return isinstance(self.thread, fixer.FixThread)

    def can_fix(self):
        """Pendant une correction, les suivantes attendent leur tour ; un scan, lui, doit être fini."""
        return not self.thread or self.fixing()

    def fix_pending(self):
        """Fichiers en cours ou en attente : leur nom et leurs pistes vont changer."""
        running = self.thread.jobs if self.fixing() else []
        return {m["path"] for jobs in (running, *(b["jobs"] for b in self.fix_queue)) for m, _ in jobs}

    def fix_selection(self):
        medias = self.selected_medias()
        if not self.can_fix() or not medias:
            return
        pending = self.fix_pending()
        busy = sum(m["path"] in pending for m in medias)
        medias = [m for m in medias if m["path"] not in pending]
        if not medias:
            QMessageBox.information(self, "Déjà prévu", "Une correction est déjà en cours ou en attente pour cette sélection.")
            return
        tools = {k: find_tool(k) for k in ("ffprobe", "mkvmerge", "mkvpropedit")}
        if not tools["ffprobe"]:
            QMessageBox.critical(self, "ffprobe introuvable", "Installez FFmpeg et ajoutez-le au PATH.")
            return
        mkv_ok = bool(tools["mkvmerge"] and tools["mkvpropedit"])
        if len(medias) == 1:
            dialog = EditDialog(self, medias[0], self.issues.get(medias[0]["path"], []), mkv_ok,
                                self.config["fix_rules"])
        else:
            texts = self.config["rules"]["builtin"]["name_contains"]["params"]["texts"]
            dialog = BatchFixDialog(self, medias, texts, mkv_ok, self.config["fix_rules"], self.config["batch"])
            if busy:
                dialog.note += f" {busy} fichier(s) déjà en cours ou en attente, laissés de côté."
                dialog.update_preview()
        accepted = dialog.exec()
        self.save_config()      # les règles ont pu être modifiées depuis la fenêtre
        if accepted:
            self.start_fix(dialog.jobs(), tools, dialog.keep_backup(), dialog.skip_hardlinks())

    def start_fix(self, jobs, tools, keep_backup, skip_hardlinks):
        """Lance ces corrections, ou les met en attente si d'autres sont en cours."""
        if not jobs:
            return
        self.fix_queue.append({"jobs": jobs, "tools": tools, "keep_backup": keep_backup,
                               "skip_hardlinks": skip_hardlinks, "network_copy": _FixDialog.network_copy})
        if self.thread:
            self.update_queue()
        else:
            self.fix_total = {"ok": 0, "skipped": [], "errors": [], "renamed": [], "unlinked": 0, "fatal": "", "cancelled": 0}
            self.last_fix = None
            self._next_fix()

    def _next_fix(self):
        batch = self.fix_queue.pop(0)
        self.update_queue()
        self.fix_started = time.monotonic()
        self.thread = fixer.FixThread(batch["jobs"], batch["tools"], batch["keep_backup"], batch["skip_hardlinks"],
                                      self.db_path, str(self.dir / "corrections.jsonl"), self, batch["network_copy"])
        self.save_config()
        self._set_scanning(True)
        self.thread.progress.connect(self.on_fix_progress)
        self.thread.done.connect(self.on_fix_done)
        self.thread.start()

    def update_queue(self):
        n = sum(len(b["jobs"]) for b in self.fix_queue)
        self.queue_btn.setText(f"{n} en attente")
        self.queue_btn.setVisible(n > 0)

    def unqueue(self, batches):
        self.fix_queue = [b for b in self.fix_queue if not any(b is x for x in batches)]
        self.update_queue()

    def fill_queue_menu(self, menu):
        menu.clear()
        for b in self.fix_queue:
            first, n = b["jobs"][0][0]["name"], len(b["jobs"])
            text = first if n == 1 else f"{n} fichiers ({first}…)"
            menu.addAction("Retirer : " + text.replace("&", "&&"), lambda b=b: self.unqueue([b]))
        if len(self.fix_queue) > 1:
            menu.addSeparator()
            menu.addAction("Tout retirer", lambda: self.unqueue(list(self.fix_queue)))

    def on_fix_progress(self, i, total, name, step, overall):
        self.progress.setRange(0, 1000)
        self.progress.setValue(int(overall * 1000))
        if self.scan_btn.isEnabled():
            parts = [f"Correction {i + 1} / {total}" + (f" ({step})" if step else ""), f"{overall:.0%}",
                     remaining(time.monotonic() - self.fix_started, overall), name]
            self.status.setText(" · ".join(x for x in parts if x))

    def on_fix_done(self, result):
        self.thread.wait()
        self.thread.deleteLater()
        self.thread = None
        self._set_scanning(False)
        if result["renamed"]:
            for old, new in result["renamed"]:
                self.arr.renamed(self.medias[old], new)
                self.ignored.renamed(old, new)
            self.ignored.save()
            self.arr.save()
            self.arr.configure(self.config["arr"])
        self.load_library(force=True)
        for k in ("ok", "skipped", "errors", "renamed", "unlinked"):
            self.fix_total[k] += result[k]
        self.fix_total["fatal"] = "\n".join(x for x in (self.fix_total["fatal"], result["fatal"]) if x)
        if self.fix_queue:      # le bilan est donné une seule fois, à la fin de la file
            self._next_fix()
            return
        self.last_fix = result = self.fix_total
        self.status.setText(f"{result['ok']} fichier(s) corrigé(s), {len(result['skipped'])} ignoré(s), "
                            f"{len(result['errors'])} en erreur"
                            + (f", {result['cancelled']} en attente annulé(s)" if result["cancelled"] else "")
                            + (f", {result['unlinked']} hardlink(s) rompu(s)" if result["unlinked"] else ""))
        problems = result["errors"] + result["skipped"]
        if result["fatal"] or problems:
            box = QMessageBox(QMessageBox.Warning, "Corrections",
                              result["fatal"] or self.status.text(), QMessageBox.Ok, self)
            box.setInformativeText("\n".join(f"{os.path.basename(p)} : {e}" for p, e in problems[:5]))
            if len(problems) > 5:
                box.setDetailedText("\n".join(f"{p} : {e}" for p, e in problems))
            box.open()

    # --- Divers ---
    def export(self, kind):
        default = str(Path.home() / f"medias-non-conformes.{kind}")
        path, _ = QFileDialog.getSaveFileName(self, "Exporter le rapport", default, f"*.{kind}")
        if not path:
            return
        rows = [self.model.rows[self.proxy.mapToSource(self.proxy.index(i, 0)).row()]
                for i in range(self.proxy.rowCount())]
        rows = [r for r in rows if r[1]]
        try:
            if kind == "csv":
                report.export_csv(path, rows)
            else:
                report.export_html(path, rows, self.current_root() or "Toutes les bibliothèques", len(self.medias))
        except OSError as e:
            QMessageBox.critical(self, "Export impossible", f"{e.strerror or e}\n{path}")
            return
        self.status.setText(f"Rapport enregistré : {path}")

    def save_config(self):
        self.config.update(root=self.path.text().strip(), recursive=self.recursive.isChecked(),
                           network_copy=_FixDialog.network_copy, filters=self._filters())
        tmp = self.config_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.config, ensure_ascii=False, indent=2), "utf-8")
        tmp.replace(self.config_path)

    def closeEvent(self, event):
        waiting = sum(len(b["jobs"]) for b in self.fix_queue)
        if waiting and QMessageBox.question(
                self, "Quitter", f"{waiting} correction(s) en attente seront abandonnées, et celle en cours interrompue. "
                "Quitter ?") != QMessageBox.Yes:
            event.ignore()
            return
        self.unqueue(list(self.fix_queue))
        if self.script_run:
            self.script_run.stop()
            self.script_run = None
        if self.thread:
            self.thread.requestInterruption()
            self.thread.wait()
        self.save_config()
        super().closeEvent(event)


def make_app():
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    pal = QPalette()
    for role, color in ((QPalette.Window, "#1b1d22"), (QPalette.WindowText, "#e4e6ea"),
                        (QPalette.Base, "#15171b"), (QPalette.AlternateBase, "#191b20"),
                        (QPalette.Text, "#e4e6ea"), (QPalette.Button, "#2b2f37"),
                        (QPalette.ButtonText, "#e4e6ea"), (QPalette.Highlight, "#2f5f8c"),
                        (QPalette.HighlightedText, "#ffffff"), (QPalette.PlaceholderText, "#7d838d"),
                        (QPalette.ToolTipBase, "#2b2f37"), (QPalette.ToolTipText, "#e4e6ea")):
        pal.setColor(role, QColor(color))
    app.setPalette(pal)
    app.setStyleSheet(STYLE)
    return app


def main():
    app = make_app()
    win = MainWindow()
    win.show()
    sys.exit(app.exec())
