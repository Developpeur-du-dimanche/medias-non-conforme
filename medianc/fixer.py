"""Correction des fichiers : renommage, langue/titre/flags des pistes, suppression de pistes.

Une correction (« change ») : {"name": nouveau nom ou None,
                               "edits": {(type, n): {"lang", "title", "flags"}},   # valeurs finales modifiées
                               "remove": {(type, n), ...},
                               "add": [{"path", "codec", "lang", "title", "flags"}],   # sous-titres externes
                               "convert": True}   # facultatif : MP4 réécrit en MKV, "name" finit alors par .mkv
"""
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from functools import lru_cache

from PySide6.QtCore import QThread, Signal

from . import fixrules
from .languages import input_error, is_known
from .library import Library
from .probe import _NO_WINDOW, FLAGS, MEDIA_EXTS, _run_json, probe
from .subtitles import EXTERNAL_EXTS, detect_charset
from .rules import KIND_LABEL, describe, expected_flags, fold, norm_lang, split_list, tracks

# flags modifiables -> propriété mkvpropedit
FLAG_PROPS = {
    "default": "flag-default", "forced": "flag-forced", "hearing_impaired": "flag-hearing-impaired",
    "visual_impaired": "flag-visual-impaired", "original": "flag-original", "comment": "flag-commentary",
}
# idem à l'ajout d'une piste (options mkvmerge)
ADD_FLAGS = {
    "forced": "--forced-display-flag", "hearing_impaired": "--hearing-impaired-flag",
    "visual_impaired": "--visual-impaired-flag", "original": "--original-flag", "comment": "--commentary-flag",
}
CONVERTIBLE_EXTS = {".mp4", ".m4v", ".mov"}
MKV_KIND = {"video": "video", "audio": "audio", "subtitle": "subtitles"}


class FixError(Exception):
    pass


class Skipped(Exception):
    pass


@lru_cache(maxsize=64)
def _network_drive(drive):
    return sys.platform == "win32" and ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") == 4


def is_network(path):
    """Partage réseau (lecteur monté ou \\\\serveur) : le nombre de hardlinks n'y est pas fiable."""
    return _network_drive(os.path.splitdrive(path)[0])


def copy_file(source, target, stopped, progress=lambda fraction: None):
    """Copie native : sur un partage SMB, le serveur peut copier sans transfert par ce PC."""
    if sys.platform != "win32":
        shutil.copyfile(source, target)
        return
    callback_type = ctypes.WINFUNCTYPE(
        ctypes.c_uint32, *[ctypes.c_int64] * 4, ctypes.c_uint32, ctypes.c_uint32, *[ctypes.c_void_p] * 3)

    def step(total, copied, *_):
        progress(copied / total if total else 1)
        return 1 if stopped() else 0  # 1 : annuler et effacer la copie
    callback = callback_type(step)
    copy = ctypes.WinDLL("kernel32", use_last_error=True).CopyFileExW
    copy.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, callback_type, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
    if not copy(source, target, callback, None, None, 1):       # 1 : ne jamais écraser
        code = ctypes.get_last_error()
        if code == 1235:  # ERROR_REQUEST_ABORTED
            raise Skipped("Interrompu, original intact")
        raise ctypes.WinError(code)


def tracks_editable(media):
    return not media["error"] and media["ext"] == ".mkv" and "matroska" in media["container"]


def convertible(media):
    """MP4 que mkvmerge peut réécrire en MKV, ce qui rend ses pistes modifiables."""
    return not media["error"] and media["ext"] in CONVERTIBLE_EXTS and "mp4" in media["container"]


def rewrites_file(change):
    return bool(change["remove"] or change["add"] or change.get("convert"))


def name_error(name):
    if not name or name.startswith("."):
        return "Le nom est vide"
    if re.search(r'[<>:"/\\|?*\x00-\x1f]', name):
        return 'Caractères interdits dans un nom : < > : " / \\ | ? *'
    if name.endswith((" ", ".")):
        return "Le nom ne peut pas finir par un espace ou un point"
    return ""


# --- Propositions automatiques -----------------------------------------------

def clean_name(media, texts):
    stem, ext = os.path.splitext(media["name"])
    new = stem
    for x in split_list(texts):
        new = re.sub(re.escape(x), "", new, flags=re.I)
    if new == stem:
        return None
    new = re.sub(r"\s{2,}", " ", new).strip().rstrip(" -_.")
    return new + ext if new else None


def propose(media, opts):
    """opts : name_texts, audio_lang, sub_lang, title_flags, one_default, regions, convert (vide/False = inactif),
    rules (règles de correction, appliquées en dernier)."""
    change = {"name": None, "edits": {}, "remove": set(), "add": []}
    if opts.get("name_texts"):
        change["name"] = clean_name(media, opts["name_texts"])
    if opts.get("convert") and convertible(media):
        change["convert"] = True
        change["name"] = os.path.splitext(change["name"] or media["name"])[0] + ".mkv"
    elif not tracks_editable(media):
        return change
    target = {(t["type"], t["n"]): {"lang": t["lang"], "title": t["title"], "flags": list(t["flags"])}
              for t in media["tracks"] if t["type"] != "video"}
    for (kind, _), v in target.items():
        title = fold(v["title"])
        if opts.get("regions") and norm_lang(v["lang"]) in ("", "fr"):
            if re.search(r"\b(vfq|quebec\w*|canad\w*)\b", title):
                v["lang"] = "fr-CA"
            elif re.search(r"\b(vff|truefrench)\b", title):
                v["lang"] = "fr-FR"
        if not norm_lang(v["lang"]) or not is_known(v["lang"]):
            v["lang"] = opts.get("audio_lang" if kind == "audio" else "sub_lang") or v["lang"]
        if opts.get("title_flags") and kind == "subtitle":
            v["flags"] += [f for f in expected_flags(v["title"]) if f not in v["flags"]]
    if opts.get("one_default"):
        for kind in ("audio", "subtitle"):
            group = [v for (k, _), v in target.items() if k == kind]
            defaults = [v for v in group if "default" in v["flags"]]
            for v in defaults[1:]:
                v["flags"].remove("default")
            if kind == "audio" and group and not defaults:
                group[0]["flags"].append("default")
    if opts.get("rules"):
        kept = [{**t, **target[t["type"], t["n"]]} for t in media["tracks"] if t["type"] != "video"]
        target, change["remove"], _ = fixrules.apply(kept, opts["rules"])
        target = {k: v for k, v in target.items() if k not in change["remove"]}
    change["edits"] = diff(media, target)
    return change


def diff(media, target):
    """Ne garde que ce qui change réellement."""
    edits = {}
    for t in media["tracks"]:
        want = target.get((t["type"], t["n"]))
        if not want:
            continue
        d = {}
        if norm_lang(want["lang"]) != norm_lang(t["lang"]):
            d["lang"] = want["lang"]
        if want["title"] != t["title"]:
            d["title"] = want["title"]
        if set(want["flags"]) != set(t["flags"]):
            d["flags"] = [f for f in FLAGS if f in want["flags"]]
        if d:
            edits[(t["type"], t["n"])] = d
    return edits


def is_empty(change):
    return not (change["name"] or change["edits"] or change["remove"] or change["add"] or change.get("convert"))


def describe_change(media, change):
    out = []
    if change.get("convert"):
        out.append(f"Convertir en MKV, sans réencodage : « {change['name']} »")
    elif change["name"]:
        out.append(f"Renommer en « {change['name']} »")
    for t in media["tracks"]:
        key = (t["type"], t["n"])
        if key in change["remove"]:
            out.append(f"Supprimer {describe(t)}")
            continue
        e = change["edits"].get(key)
        if not e:
            continue
        parts = []
        if "lang" in e:
            parts.append(f"langue {t['lang'] or 'non définie'} → {e['lang'] or 'non définie'}")
        if "title" in e:
            parts.append(f"titre « {t['title']} » → « {e['title']} »")
        if "flags" in e:
            names = lambda fl: ", ".join(FLAGS[f] for f in fl) or "aucun"
            parts.append(f"flags {names(t['flags'])} → {names(e['flags'])}")
        out.append(f"{KIND_LABEL[t['type']]} n°{t['n']} : " + " ; ".join(parts))
    for a in change["add"]:
        title = f", titre « {a['title']} »" if a["title"] else ""
        flags = ", ".join(FLAGS[f] for f in a["flags"]) or "aucun"
        out.append(f"Ajouter le sous-titre « {os.path.basename(a['path'])} » : "
                   f"langue {a['lang'] or 'non définie'}{title}, flags {flags}")
    return out


# --- Application -------------------------------------------------------------

def _signature(track_list):
    return [(t["type"], t["codec"], norm_lang(t["lang"]), t["title"], frozenset(t["flags"]))
            for t in sorted(track_list, key=lambda t: (t["type"], t["n"]))]


def _added(change):
    """Pistes ajoutées, numérotées après toutes celles d'origine."""
    return [{**a, "type": "subtitle", "n": 10000 + i} for i, a in enumerate(change["add"])]


def _mkv_track(track, mkv):
    """Piste d'un MP4 telle qu'elle doit être dans le MKV ; mkv : la même, vue par mkvmerge."""
    return {**track, "codec": "subrip" if track["codec"] == "mov_text" else track["codec"],
            "lang": track["lang"] if is_known(track["lang"]) else "",
            "title": track["title"] or mkv["properties"].get("track_name") or "",   # ffprobe ne lit pas ceux des MP4
            "flags": [f for f in track["flags"] if f in FLAG_PROPS]}


def _expected(media, change):
    return _added(change) + [{**t, **change["edits"].get((t["type"], t["n"]), {})}
            for t in media["tracks"] if (t["type"], t["n"]) not in change["remove"]]


def read_external(path, tools):
    """Contrôle un fichier de sous-titres externe et renvoie son média. Lève FixError."""
    if os.path.splitext(path)[1].lower() not in EXTERNAL_EXTS:
        raise FixError("Formats acceptés : " + ", ".join(e[1:].upper() for e in EXTERNAL_EXTS))
    try:
        media = probe(path, os.path.getsize(path), tools["ffprobe"])
        _, data, _ = _run_json([tools["mkvmerge"], "-J", path])
    except (OSError, subprocess.SubprocessError) as e:
        raise FixError(str(e)) from e
    if (media["error"] or [t["type"] for t in media["tracks"]] != ["subtitle"]
            or [t["type"] for t in data.get("tracks", [])] != ["subtitles"]):
        raise FixError("Ce fichier n'est pas un sous-titre lisible")
    return media


def _run(cmd, stopped=None, progress=None):
    """stopped : ne le fournir que pour une commande qui peut être tuée sans dégât.
    progress : reçoit l'avancement (0 à 1) des commandes lancées avec --gui-mode."""
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, creationflags=_NO_WINDOW)
    lines, state = [], {"fraction": None}

    def read():
        for raw in p.stdout:
            line = raw.decode("utf-8", "replace").strip()
            m = re.match(r"#GUI#progress (\d+)%", line)
            if m:
                state["fraction"] = int(m[1]) / 100
            elif re.match(r"#GUI#(error|warning) ", line):
                lines.append(line.split(" ", 1)[1])
            elif line and not line.startswith("#GUI#"):
                lines.append(line)
    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    cancelled = False
    while True:
        try:
            p.wait(timeout=0.2)
            break
        except subprocess.TimeoutExpired:
            if stopped and stopped():
                p.kill()
                p.wait()
                cancelled = True
                break
            if progress and state["fraction"] is not None:
                progress(state["fraction"])
    reader.join()
    p.stdout.close()
    if cancelled:
        raise Skipped("Interrompu, original intact")
    return p.returncode, "\n".join(lines)


class Fixer:
    def __init__(self, tools, keep_backup=True, skip_hardlinks=False, stopped=lambda: False,
                 network_copy=True, progress=lambda step, fraction: None):
        self.progress = progress
        self.ffprobe, self.mkvmerge, self.mkvpropedit = (
            tools.get(k) for k in ("ffprobe", "mkvmerge", "mkvpropedit"))
        self.keep_backup, self.skip_hardlinks, self.stopped = keep_backup, skip_hardlinks, stopped
        self.network_copy = network_copy  # modifier une copie quand les hardlinks sont indétectables
        self.unlinked = False  # le dernier apply() a séparé un fichier de ses hardlinks

    def probe(self, path):
        return probe(path, os.path.getsize(path), self.ffprobe, self.mkvmerge)

    def rewrites(self, media, change):
        """Vrai si la correction recopie tout le fichier (long), faux si elle est quasi immédiate."""
        if rewrites_file(change):
            return True
        if not change["edits"]:
            return False
        try:
            return (self.network_copy and is_network(media["path"])) or os.stat(media["path"]).st_nlink > 1
        except OSError:
            return False

    def _mkv_tracks(self, path, wanted):
        """Pistes vues par mkvmerge, par type ; refuse si elles ne correspondent pas à ffprobe."""
        _, data, _ = _run_json([self.mkvmerge, "-J", path])
        out = {k: [t for t in data.get("tracks", []) if t["type"] == v] for k, v in MKV_KIND.items()}
        for kind in ("audio", "subtitle"):
            if len(out[kind]) != sum(t["type"] == kind for t in wanted):
                raise FixError("ffprobe et mkvmerge ne voient pas les mêmes pistes : fichier non modifié")
        return out

    def _edit(self, path, wanted, edits):
        """wanted : pistes présentes dans path, dans l'ordre ; edits indexé par leur (type, n) d'origine."""
        if not edits:
            return
        found, cmd = self._mkv_tracks(path, wanted), [self.mkvpropedit, path]
        for kind in ("audio", "subtitle"):
            for t, mkv in zip([t for t in wanted if t["type"] == kind], found[kind]):
                e = edits.get((kind, t["n"]))
                if not e:
                    continue
                cmd += ["--edit", f"track:@{mkv['properties']['number']}"]
                if "lang" in e:
                    cmd += ["--set", f"language={e['lang'] or 'und'}"]
                if "title" in e:
                    cmd += ["--set", f"name={e['title']}"] if e["title"] else ["--delete", "name"]
                if "flags" in e:
                    before = set(t["_flags"])
                    for f, prop in FLAG_PROPS.items():
                        if (f in before) != (f in e["flags"]):
                            cmd += ["--set", f"{prop}={int(f in e['flags'])}"]
        code, out = _run(cmd)
        if code != 0:
            raise FixError(f"mkvpropedit : {out.splitlines()[-1] if out else code}")

    @staticmethod
    def _tmp(path):
        tmp = path + ".medianc-tmp"
        if os.path.exists(tmp):
            raise FixError(f"Un fichier temporaire existe déjà : {tmp}")
        return tmp

    def _edit_separately(self, media, change, wanted):
        """Fichier lié, ou peut-être lié : modifier une copie puis remplacer ce seul nom ; les autres liens restent intacts."""
        path = media["path"]
        tmp, before = self._tmp(path), os.stat(path)
        if shutil.disk_usage(media["folder"]).free < before.st_size + (64 << 20):
            raise FixError(f"Espace disque insuffisant pour travailler sur une copie "
                           f"({before.st_size / 1073741824:.1f} Go nécessaires)")
        try:
            copy_file(path, tmp, self.stopped, lambda f: self.progress("copie", f))
            self.progress("vérification", 1)
            self._edit(tmp, wanted, change["edits"])
            self._verify(tmp, media, change)
            after = os.stat(path)
            if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
                raise FixError("Le fichier a changé pendant la copie : original conservé")
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def _conversion(self, media, change, found):
        """(média avec ses pistes telles qu'attendues dans le MKV, options mkvmerge).

        Tout est imposé : sinon mkvmerge met « défaut » sur chaque piste et perd « forcé »."""
        if len(found["video"]) != sum(t["type"] == "video" for t in media["tracks"]):
            raise FixError("ffprobe et mkvmerge ne voient pas les mêmes pistes : fichier non modifié")
        base = {**media, "tracks": [_mkv_track(t, found[t["type"]][t["n"] - 1]) for t in media["tracks"]]}
        options = []
        for t in base["tracks"]:
            if (t["type"], t["n"]) in change["remove"]:
                continue
            final, n = {**t, **change["edits"].get((t["type"], t["n"]), {})}, found[t["type"]][t["n"] - 1]["id"]
            options += ["--language", f"{n}:{final['lang'] or 'und'}", "--track-name", f"{n}:{final['title']}",
                        "--default-track-flag", f"{n}:{int('default' in final['flags'])}"]
            for f, opt in ADD_FLAGS.items():
                if f in final["flags"]:
                    options += [opt, f"{n}:1"]
        return base, options

    def _remux(self, media, change, wanted, final=None, before_swap=lambda: None, undo=lambda: None):
        """final : chemin du MKV en cas de conversion ; before_swap / undo : renommages liés, une fois le MKV vérifié."""
        path = media["path"]
        tmp = self._tmp(path)
        found = self._mkv_tracks(path, media["tracks"])
        if final and shutil.disk_usage(media["folder"]).free < media["size"] + (64 << 20):
            raise FixError(f"Espace disque insuffisant pour la conversion ({media['size'] / 1073741824:.1f} Go nécessaires)")
        before = os.stat(path)
        cmd = [self.mkvmerge, "--gui-mode", "-o", tmp]
        for kind, opt in (("audio", "--audio-tracks"), ("subtitle", "--subtitle-tracks")):
            ids = [str(found[kind][n - 1]["id"]) for k, n in sorted(change["remove"]) if k == kind]
            if ids:
                cmd += [opt, "!" + ",".join(ids)]
        if final:
            media, options = self._conversion(media, change, found)
            cmd += options
        try:
            cmd.append(path)
            for a in change["add"]:
                cmd += ["--language", f"0:{a['lang']}", "--track-name", f"0:{a['title']}",
                        "--default-track-flag", f"0:{int('default' in a['flags'])}"]
                for f, opt in ADD_FLAGS.items():
                    if f in a["flags"]:
                        cmd += [opt, "0:1"]
                if os.path.splitext(a["path"])[1].lower() != ".sup":
                    cmd += ["--sub-charset", f"0:{detect_charset(a['path'], a['lang']) or 'UTF-8'}"]
                cmd.append(a["path"])
            code, out = _run(cmd, self.stopped, lambda f: self.progress("conversion" if final else "réécriture", f))
            self.progress("vérification", 1)
            if code not in (0, 1):
                raise FixError(f"mkvmerge : {out.splitlines()[-1] if out else code}")
            if not final:
                self._edit(tmp, wanted, change["edits"])
            self._verify(tmp, media, change)
            if final:
                after = os.stat(path)
                if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
                    raise FixError("Le fichier a changé pendant la conversion : original conservé")
                before_swap()
                try:
                    self._replace_by(tmp, path, final, self.keep_backup or code == 1)
                except OSError:
                    undo()
                    raise
            elif self.keep_backup or code == 1:  # avertissement de mkvmerge : on garde toujours l'original
                backup = self._backup_name(path)
                os.rename(path, backup)
                try:
                    os.rename(tmp, path)
                except OSError:
                    os.rename(backup, path)
                    raise
            else:
                os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    @staticmethod
    def _backup_name(path):
        backup, i = path + ".bak", 2
        while os.path.exists(backup):
            backup, i = f"{path}.bak{i}", i + 1
        return backup

    def _replace_by(self, tmp, path, final, keep):
        """Met le MKV en place, puis écarte l'original ; si celui-ci est verrouillé, tout revient comme avant."""
        if os.path.exists(final):
            raise FixError(f"Existe déjà : {os.path.basename(final)}")
        os.rename(tmp, final)
        try:
            if keep:
                os.rename(path, self._backup_name(path))
            else:
                os.remove(path)
        except OSError:
            os.remove(final)
            raise

    @staticmethod
    def _rename_all(pairs):
        """Tout ou rien."""
        done = []
        try:
            for old, new in pairs:
                os.rename(old, new)
                done.append((old, new))
        except OSError:
            for old, new in reversed(done):
                os.rename(new, old)
            raise

    def _verify(self, path, media, change):
        got = self.probe(path)
        if got["error"] or _signature(got["tracks"]) != _signature(_expected(media, change)):
            raise FixError("Le résultat relu ne correspond pas à la correction demandée")
        gap = got["duration"] - media["duration"]
        if gap > 0 and change["add"]:
            gap = 0  # un sous-titre ajouté peut finir après la vidéo
        if abs(gap) > max(5, media["duration"] * 0.01):
            raise FixError("La durée du résultat diffère de l'original")

    def _companions(self, media, new_stem):
        """Fichiers liés (Film.fr.srt, Film.nfo…) à renommer avec la vidéo."""
        stem = os.path.splitext(media["name"])[0]
        names = os.listdir(media["folder"])
        others = [os.path.splitext(n)[0].lower() for n in names
                  if os.path.splitext(n)[1].lower() in MEDIA_EXTS and n.lower() != media["name"].lower()]
        out = []
        for n in names:
            low = n.lower()
            if (low.startswith(stem.lower() + ".") and low != media["name"].lower()
                    and os.path.splitext(low)[1] not in MEDIA_EXTS
                    and not low.endswith(".medianc-tmp") and not re.search(r"\.bak\d*$", low)
                    # « Film.2.srt » appartient à « Film.2.mkv », pas à « Film.mkv »
                    and not any(len(o) >= len(stem) and low.startswith(o + ".") for o in others)):
                out.append((os.path.join(media["folder"], n),
                            os.path.join(media["folder"], new_stem + n[len(stem):])))
        return out

    def _rename_plan(self, media, name):
        problem = name_error(name)
        if problem:
            raise FixError(problem)
        pairs = [(media["path"], os.path.join(media["folder"], name))]
        pairs += self._companions(media, os.path.splitext(name)[0])
        for old, new in pairs:
            if os.path.exists(new) and os.path.normcase(old) != os.path.normcase(new):
                raise FixError(f"Existe déjà : {os.path.basename(new)}")
        return pairs

    def apply(self, media, change):
        """Renvoie le chemin final. Lève FixError, Skipped ou OSError."""
        path, self.unlinked = media["path"], False
        renames = self._rename_plan(media, change["name"]) if change["name"] else []
        convert = change.get("convert")
        if change["edits"] or rewrites_file(change):
            if convert and not (convertible(media) and change["name"].lower().endswith(".mkv")):
                raise FixError("Ce fichier ne peut pas être converti en MKV")
            if not convert and not tracks_editable(media):
                raise FixError("Seules les pistes des fichiers MKV sont modifiables")
            for a in change["add"]:
                if not os.path.isfile(a["path"]):
                    raise FixError(f"Sous-titre introuvable : {a['path']}")
            for e in [*change["edits"].values(), *change["add"]]:
                if "lang" in e and input_error(e["lang"]):
                    raise FixError(input_error(e["lang"]))
            if not (self.mkvmerge and self.mkvpropedit):
                raise FixError("MKVToolNix est introuvable")
            linked = os.stat(path).st_nlink > 1
            if linked and self.skip_hardlinks:
                raise Skipped("Fichier lié (hardlink), non modifié")
            if _signature(self.probe(path)["tracks"]) != _signature(media["tracks"]):
                raise FixError("Le fichier a changé depuis le scan : relancez un scan")
            if tracks(media, "audio") and all(
                    ("audio", t["n"]) in change["remove"] for t in tracks(media, "audio")):
                raise FixError("Impossible de supprimer toutes les pistes audio")
            wanted = [{**t, "_flags": t["flags"]} for t in media["tracks"]
                      if (t["type"], t["n"]) not in change["remove"]] + _added(change)
            if convert:
                others = [(old, new) for old, new in renames[1:] if old != new]
                self._remux(media, change, wanted, renames[0][1], lambda: self._rename_all(others),
                            lambda: self._rename_all([(new, old) for old, new in others]))
            elif change["remove"] or change["add"]:
                self._remux(media, change, wanted)
            elif linked or (self.network_copy and is_network(path)):
                self._edit_separately(media, change, wanted)
            else:
                self._edit(path, wanted, change["edits"])
                self._verify(path, media, change)
            self.unlinked = linked
        if not convert:
            self._rename_all(renames)
        return renames[0][1] if renames else path


class FixThread(QThread):
    progress = Signal(int, int, str, str, float)  # index, total, nom, étape, avancement global (0 à 1)
    done = Signal(dict)               # ok, skipped, errors, fatal

    def __init__(self, jobs, tools, keep_backup, skip_hardlinks, db_path, log_path, parent=None,
                 network_copy=True):
        super().__init__(parent)
        self.jobs, self.db_path, self.log_path = jobs, db_path, log_path
        self.fixer = Fixer(tools, keep_backup, skip_hardlinks, self.isInterruptionRequested, network_copy, self._step)
        self.weights, self.index, self.last = [], 0, 0.0

    def run(self):
        result = {"ok": 0, "skipped": [], "errors": [], "renamed": [], "unlinked": 0, "fatal": ""}
        try:
            lib = Library(self.db_path, "mkvmerge" if self.fixer.mkvmerge else "ffprobe")
            try:
                # Une correction sans recopie compte comme 2 Mo : presque rien face à un film.
                self.weights = [m["size"] if self.fixer.rewrites(m, c) else 2 << 20 for m, c in self.jobs]
                for i, (media, change) in enumerate(self.jobs):
                    if self.isInterruptionRequested():
                        break
                    self.index = i
                    self._step("", 0)
                    self._one(lib, media, change, result)
            finally:
                lib.close()
        except Exception as e:
            result["fatal"] = f"{type(e).__name__} : {e}"
        self.done.emit(result)

    def _step(self, step, fraction):
        now = time.monotonic()
        if 0 < fraction < 1 and now - self.last < 0.2:
            return
        self.last, i = now, self.index
        overall = (sum(self.weights[:i]) + self.weights[i] * fraction) / max(1, sum(self.weights))
        self.progress.emit(i, len(self.jobs), self.jobs[i][0]["name"], step, overall)

    def _one(self, lib, media, change, result):
        path, outcome = media["path"], "ok"
        try:
            path = self.fixer.apply(media, change)
            result["ok"] += 1
        except Skipped as e:
            outcome = str(e)
            result["skipped"].append((media["path"], outcome))
        except (FixError, OSError, subprocess.SubprocessError) as e:
            outcome = str(e)
            result["errors"].append((media["path"], outcome))
        result["unlinked"] += self.fixer.unlinked
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "date": datetime.now().isoformat(timespec="seconds"), "path": media["path"],
                "final_path": path, "result": outcome, "hardlink_broken": self.fixer.unlinked, "changes": describe_change(media, change),
            }, ensure_ascii=False) + "\n")
        # La bibliothèque reflète toujours l'état réel du disque, même après un échec.
        if os.path.exists(path):
            st = os.stat(path)
            lib.replace(media["path"], path, st.st_size, st.st_mtime_ns, self.fixer.probe(path))
            lib.commit()
            if path != media["path"]:
                result["renamed"].append((media["path"], path))
