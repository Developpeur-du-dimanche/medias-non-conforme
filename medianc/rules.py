"""Critères de non-conformité (intégrés et personnalisés)."""
import re
from dataclasses import dataclass, field

from .arr import comparison, dated, unseen
from .languages import fold, is_known, norm_lang
from .probe import FLAGS

KIND_LABEL = {"audio": "audio", "subtitle": "sous-titre", "video": "vidéo"}


def lang_matches(track_lang, wanted):
    """'fr' accepte fr et fr-CA ; 'fr-CA' n'accepte que fr-CA."""
    have, want = norm_lang(track_lang), norm_lang(wanted)
    return have == want or ("-" not in want and want != "" and have.split("-")[0] == want)


def split_list(text):
    return [x.strip() for x in str(text).split(";") if x.strip()]


def tracks(media, kind):
    return [t for t in media["tracks"] if t["type"] == kind]


def audio_text(t):
    """« 6 canaux · 640 kb/s », sans le débit s'il est inconnu."""
    text = f"{t['channels']} canaux"
    rate = round(t.get("bitrate", 0) / 1000)  # absent des fichiers lus avant l'ajout du débit
    return f"{text} · {rate} kb/s" if rate else text


def size_text(size):
    """« 7,42 Go » ou « 540 Mo »."""
    if size >= 1 << 30:
        return f"{size / (1 << 30):.2f} Go".replace(".", ",")
    return f"{max(1, round(size / (1 << 20)))} Mo" if size else "0 Mo"


def audio_size(t, duration):
    """« ≈ 540 Mo » d'après le débit et la durée du fichier, ou '' si l'un des deux est inconnu."""
    size = t.get("bitrate", 0) * duration / 8
    return f"≈ {size_text(size)}" if size else ""


def lines_text(t):
    """« 1204 lignes », ou '' si le nombre est inconnu."""
    n = t.get("lines")   # absent des fichiers lus avant son ajout
    return "" if n is None else f"{n} ligne{'s' * (n > 1)}"


SCANS = {"interlaced": "entrelacé", "progressive": "progressif"}


def video_text(t):
    """« 1920×1080 · entrelacé », sans le balayage s'il est inconnu."""
    scan = SCANS.get(t.get("scan"))     # absent des fichiers lus avant son ajout
    return f"{t['width']}×{t['height']}" + (f" · {scan}" if scan else "")


def has_scan(media, wanted):
    """Au moins une piste vidéo de ce balayage ; "unknown" : balayage inconnu ou pas encore lu."""
    return any((t.get("scan") or "unknown") == wanted for t in tracks(media, "video"))


def flags_text(t):
    return ", ".join(FLAGS[f] for f in t["flags"])


def describe(t):
    extra = f" « {t['title']} »" if t["title"] else ""
    return f"{KIND_LABEL[t['type']]} n°{t['n']}{extra} ({t['codec']})"


@dataclass
class Param:
    key: str
    label: str
    default: object   # str ou bool
    hint: str = ""
    regex: bool = False
    langs: bool = False


@dataclass
class Rule:
    id: str
    label: str
    check: object     # (media, params) -> liste de détails
    params: list = field(default_factory=list)
    enabled: bool = False


# --- Critères intégrés -------------------------------------------------------

def _name_contains(m, p):
    name = fold(m["name"])
    return [f"Contient « {x} »" for x in split_list(p["texts"]) if fold(x) in name]


def _name_not_regex(m, p):
    if not p["regex"]:
        return []
    stem = m["name"][: len(m["name"]) - len(m["ext"])] if m["ext"] else m["name"]
    return [] if re.search(p["regex"], stem, re.I) else ["Ne respecte pas le modèle"]


def _no_lang(kind):
    def check(m, p):
        return [f"Langue non définie : {describe(t)}"
                for t in tracks(m, kind) if not norm_lang(t["lang"])]
    return check


def _unknown_lang(m, p):
    return [f"Code « {t['lang']} » inconnu : {describe(t)}" for t in m["tracks"]
            if t["type"] != "video" and norm_lang(t["lang"]) and not is_known(t["lang"])]


def _duplicates(kind):
    def check(m, p):
        groups = {}
        for t in tracks(m, kind):
            lang = norm_lang(t["lang"])
            if not lang:
                continue  # signalé par le critère « sans langue »
            if p["ignore_region"]:
                lang = lang.split("-")[0]
            flags = tuple(f for f in t["flags"]
                          if not (p["ignore_default"] and f == "default"))
            key = (lang, flags,
                   t["codec"] if p["codec"] else None,
                   fold(t["title"]) if p["title"] else None)
            groups.setdefault(key, []).append(t)
        return [
            f"{len(g)} pistes « {k[0]} » [{', '.join(FLAGS[f] for f in k[1]) or 'aucun flag'}] : "
            + ", ".join(describe(t) for t in g)
            for k, g in groups.items() if len(g) > 1]
    return check


_DUP_PARAMS = [
    Param("ignore_default", "Ignorer le flag « défaut »", False),
    Param("ignore_region", "Confondre les variantes (fr-FR = fr-CA)", False),
    Param("codec", "Seulement si même codec", False),
    Param("title", "Seulement si même titre", False),
]


def _missing_lang(kind):
    def check(m, p):
        if m["error"]:
            return []
        langs = [t["lang"] for t in tracks(m, kind)]
        return [f"Langue absente : {w}" for w in split_list(p["langs"])
                if not any(lang_matches(x, w) for x in langs)]
    return check


def _extra_lang(m, p):
    allowed = split_list(p["langs"])
    if not allowed:
        return []
    return [f"Langue non autorisée « {t['lang']} » : {describe(t)}"
            for t in m["tracks"] if t["type"] != "video" and norm_lang(t["lang"])
            and not any(lang_matches(t["lang"], a) for a in allowed)]


def _no_audio(m, p):
    return ["Aucune piste audio"] if not m["error"] and not tracks(m, "audio") else []


def _interlaced(m, p):
    return [f"Entrelacée : {describe(t)}" for t in tracks(m, "video") if t.get("scan") == "interlaced"]


def _multi_default(m, p):
    out = []
    for kind in ("audio", "subtitle"):
        d = [t for t in tracks(m, kind) if "default" in t["flags"]]
        if len(d) > 1:
            out.append(f"{len(d)} pistes par défaut : " + ", ".join(describe(t) for t in d))
    return out


def _no_default_audio(m, p):
    a = tracks(m, "audio")
    return ["Aucune piste audio par défaut"] if a and not any("default" in t["flags"] for t in a) else []


def expected_flags(title):
    """Flags annoncés par le titre d'un sous-titre."""
    title, out = fold(title), []
    if re.search(r"\bforce(d|s|e|es)?\b", title) and not re.search(r"\b(non|not|un)[ -]?force", title):
        out.append("forced")
    if re.search(r"\bsdh\b|malentendant|hearing", title):
        out.append("hearing_impaired")
    return out


def _title_flag(m, p):
    return [f"Titre « {FLAGS[f]} » sans le flag : {describe(t)}"
            for t in tracks(m, "subtitle") for f in expected_flags(t["title"]) if f not in t["flags"]]


def _custom_formats(m, p):
    c = comparison(m)
    if not c:
        return []
    ignored = {fold(x) for x in split_list(p["ignore"])}
    f = m["arr"]["file"]
    release = ("release probable : " if f.get("guess") else "release : ") + f["release"]
    if dated(f):
        release += ", " + dated(f)
    out = []
    for key, text in (("missing", "Manquant dans le nom"), ("extra", "En trop dans le nom")):
        names = [n for n in c[key] if fold(n) not in ignored]
        if p[key] and names:
            out.append(f"{text} : {', '.join(names)} ({release})")
    return out


def _arr_untracked(m, p):
    return ["Ni ce fichier ni son dossier ne sont connus de Radarr/Sonarr, ou c'est un doublon"] if m.get("arr") and not m["arr"]["file"] else []


def _arr_no_release(m, p):
    f = (m.get("arr") or {}).get("file")
    known = not f or f["release"] or f.get("missing")   # sans fichier côté Radarr, voir _arr_unseen
    return [] if known else [f"{m['arr']['ctx'].name} ne connaît pas la release d'origine"]


def _arr_unseen(m, p):
    text = unseen(m)
    return [text] if text else []


def _unreadable(m, p):
    return [m["error"]] if m["error"] else []


BUILTIN = [
    Rule("name_contains", "Nom du fichier contient…", _name_contains,
         [Param("texts", "Textes (séparés par ;)", "[]", "[] ; sample")], True),
    Rule("audio_no_lang", "Piste audio sans langue", _no_lang("audio"), [], True),
    Rule("sub_no_lang", "Sous-titre sans langue", _no_lang("subtitle"), [], True),
    Rule("unknown_lang", "Langue inconnue (code invalide)", _unknown_lang, [], True),
    Rule("audio_dup", "Audios de même langue et mêmes flags", _duplicates("audio"), _DUP_PARAMS, True),
    Rule("sub_dup", "Sous-titres de même langue et mêmes flags", _duplicates("subtitle"), _DUP_PARAMS, True),
    Rule("unreadable", "Fichier illisible ou corrompu", _unreadable, [], True),
    Rule("no_audio", "Aucune piste audio", _no_audio, [], True),
    Rule("custom_formats", "Custom formats du nom ≠ release téléchargée", _custom_formats,
         [Param("missing", "Signaler les manquants", True), Param("extra", "Signaler ceux en trop", True),
          Param("ignore", "À ignorer (séparés par ;)", "", "Nom du custom format")], True),
    Rule("arr_untracked", "Fichier non suivi par Radarr/Sonarr", _arr_untracked),
    Rule("arr_unseen", "Radarr à actualiser (fichier absent ou renommé)", _arr_unseen),
    Rule("arr_no_release", "Release d'origine inconnue de Radarr/Sonarr", _arr_no_release),
    Rule("interlaced", "Vidéo entrelacée", _interlaced),
    Rule("multi_default", "Plusieurs pistes par défaut", _multi_default),
    Rule("no_default_audio", "Aucun audio par défaut", _no_default_audio),
    Rule("title_flag", "Titre forcé/SDH sans le flag correspondant", _title_flag),
    Rule("audio_missing", "Langue audio obligatoire absente", _missing_lang("audio"),
         [Param("langs", "Langues (séparées par ;)", "fr", "fr ; en", langs=True)]),
    Rule("sub_missing", "Langue de sous-titre obligatoire absente", _missing_lang("subtitle"),
         [Param("langs", "Langues (séparées par ;)", "fr", "fr ; en", langs=True)]),
    Rule("extra_lang", "Langue audio/sous-titre non autorisée", _extra_lang,
         [Param("langs", "Langues autorisées (séparées par ;)", "fr;en", "fr ; en", langs=True)]),
    Rule("name_not_regex", "Nom ne respectant pas un modèle (regex)", _name_not_regex,
         [Param("regex", "Regex, sans l'extension", r"\(\d{4}\)", regex=True)]),
]


# --- Critères personnalisés --------------------------------------------------
# {"id","label","enabled","scope","match":"all"|"any","conditions":[{"field","op","value"}]}

SCOPES = {"file": "Fichier", "audio": "Une piste audio",
          "subtitle": "Une piste de sous-titres", "video": "Une piste vidéo"}

_TRACK_FIELDS = {
    "lang": ("Langue", "text", lambda t: norm_lang(t["lang"])),
    "title": ("Titre", "text", lambda t: t["title"]),
    "codec": ("Codec", "text", lambda t: t["codec"]),
    "flags": ("Flags", "text", flags_text),
}
# Comparaison avec les autres pistes du même type : valeurs calculées par with_siblings().
_SIBLING_FIELDS = {
    "same": ("Pistes de même langue", "num", lambda t: t["same"]),
    "same_base": ("Pistes de même langue (toutes régions)", "num", lambda t: t["same_base"]),
    "rank": ("Rang parmi celles de même langue", "num", lambda t: t["rank"]),
}
FIELDS = {
    "file": {
        "name": ("Nom du fichier", "text", lambda m: m["name"]),
        "folder": ("Dossier", "text", lambda m: m["folder"]),
        "ext": ("Extension", "text", lambda m: m["ext"].lstrip(".")),
        "size": ("Taille (Mo)", "num", lambda m: m["size"] / 1048576),
        "duration": ("Durée (min)", "num", lambda m: m["duration"] / 60),
        "bitrate": ("Débit global (kb/s)", "num",
                    lambda m: m["size"] * 8 / 1000 / m["duration"] if m["duration"] else 0),
        "nb_audio": ("Nombre d'audios", "num", lambda m: len(tracks(m, "audio"))),
        "nb_sub": ("Nombre de sous-titres", "num", lambda m: len(tracks(m, "subtitle"))),
        "nb_video": ("Nombre de vidéos", "num", lambda m: len(tracks(m, "video"))),
    },
    "audio": {**_TRACK_FIELDS, "channels": ("Canaux", "num", lambda t: t["channels"]), **_SIBLING_FIELDS},
    "subtitle": {**_TRACK_FIELDS,
                 "lines": ("Nombre de lignes", "num", lambda t: t.get("lines")),
                 "lines_pct": ("Lignes, en % de la plus longue de même langue", "num", lambda t: t["lines_pct"]),
                 **_SIBLING_FIELDS},
    "track": {**_TRACK_FIELDS, **_SIBLING_FIELDS},   # audio ou sous-titre : règles de correction seulement
    "video": {**_TRACK_FIELDS,
              "width": ("Largeur (px)", "num", lambda t: t["width"]),
              "height": ("Hauteur (px)", "num", lambda t: t["height"]),
              "scan": ("Balayage (entrelacé / progressif)", "text", lambda t: SCANS.get(t.get("scan")))},
}
OPS = {
    "text": {"contains": "contient", "not_contains": "ne contient pas", "eq": "est égal à",
             "ne": "est différent de", "regex": "correspond à la regex",
             "empty": "est vide", "not_empty": "n'est pas vide"},
    "num": {"eq": "=", "ne": "≠", "lt": "<", "le": "≤", "gt": ">", "ge": "≥"},
}
NO_VALUE_OPS = {"empty", "not_empty"}


def with_siblings(group):
    """Copies de ces pistes (toutes du même type), complétées de leur place parmi celles de même langue."""
    langs = [norm_lang(t["lang"]) for t in group]
    out = []
    for i, (t, lang) in enumerate(zip(group, langs)):
        base = lang.split("-")[0]
        same = [j for j, x in enumerate(langs) if x == lang] if lang else [i]   # sans langue : rien à comparer
        family = [j for j, x in enumerate(langs) if x.split("-")[0] == base] if lang else [i]
        counts = [group[j]["lines"] for j in family if group[j].get("lines") is not None]
        known = t.get("lines") is not None and len(counts) > 1 and max(counts) > 0
        out.append({**t, "same": len(same), "same_base": len(family), "rank": same.index(i) + 1,
                    "lines_pct": 100 * t["lines"] / max(counts) if known else None})
    return out


def _num(text):
    return float(str(text).replace(",", ".").strip())


def validate_condition(scope, c):
    """Renvoie un message d'erreur, ou ''."""
    label, kind, _ = FIELDS[scope][c["field"]]
    if c["op"] in NO_VALUE_OPS:
        return ""
    if not str(c["value"]).strip():
        return f"{label} : valeur manquante"
    if kind == "num":
        try:
            _num(c["value"])
        except ValueError:
            return f"{label} : « {c['value']} » n'est pas un nombre"
    elif c["op"] == "regex":
        try:
            re.compile(c["value"])
        except re.error as e:
            return f"{label} : regex invalide ({e})"
    return ""


def _test(scope, c, obj):
    _, kind, getter = FIELDS[scope][c["field"]]
    have, op, want = getter(obj), c["op"], c["value"]
    if have is None:
        return False    # valeur inconnue : aucune condition n'est remplie
    if kind == "num":
        a, b = round(float(have), 3), _num(want)
        return {"eq": a == b, "ne": a != b, "lt": a < b, "le": a <= b, "gt": a > b, "ge": a >= b}[op]
    if op == "empty":
        return not have.strip()
    if op == "not_empty":
        return bool(have.strip())
    if op == "regex":
        return bool(re.search(want, have, re.I))
    if op in ("eq", "ne"):
        same = lang_matches(have, want) if c["field"] == "lang" else fold(have) == fold(want).strip()
        return same == (op == "eq")
    return (fold(want) in fold(have)) == (op == "contains")


def matches(rule, obj):
    combine = all if rule["match"] == "all" else any
    return combine(_test(rule["scope"], c, obj) for c in rule["conditions"])


def describe_conditions(rule):
    link = " ET " if rule["match"] == "all" else " OU "
    parts = []
    for c in rule["conditions"]:
        label, kind, _ = FIELDS[rule["scope"]][c["field"]]
        value = "" if c["op"] in NO_VALUE_OPS else f" {c['value']}"
        parts.append(f"{label} {OPS[kind][c['op']]}{value}")
    return link.join(parts)


def describe_custom(rule):
    return f"{SCOPES[rule['scope']]} : {describe_conditions(rule)}"


def check_custom(rule, m):
    # Sans lecture possible, seuls nom/dossier/extension/taille ont un sens.
    if m["error"] and (rule["scope"] != "file" or
                       any(c["field"] not in ("name", "folder", "ext", "size") for c in rule["conditions"])):
        return []
    if rule["scope"] == "file":
        return [describe_custom(rule)] if matches(rule, m) else []
    return [describe(t) for t in with_siblings(tracks(m, rule["scope"])) if matches(rule, t)]


# --- Évaluation --------------------------------------------------------------

def default_config():
    return {"builtin": {r.id: {"enabled": r.enabled, "params": {p.key: p.default for p in r.params}}
                        for r in BUILTIN},
            "custom": []}


def active_rules(config):
    """[(id, libellé, fonction(media) -> détails)] ; les regex invalides sont ignorées."""
    out = []
    for r in BUILTIN:
        c = config["builtin"][r.id]
        if not c["enabled"]:
            continue
        try:
            for p in r.params:
                if p.regex:
                    re.compile(c["params"][p.key])
        except re.error:
            continue
        label = r.label
        if r.id == "name_contains":
            label = f"Nom du fichier contient : {c['params']['texts']}"
        out.append((r.id, label, lambda m, r=r, ps=c["params"]: r.check(m, ps)))
    for r in config["custom"]:
        if r["enabled"]:
            out.append((r["id"], r["label"], lambda m, r=r: check_custom(r, m)))
    return out


def evaluate(media, rules):
    """[(id, libellé, détail)]"""
    return [(rid, label, d) for rid, label, fn in rules for d in fn(media)]
