"""Règles de correction : « si une piste remplit ces conditions, alors faire ceci ».

{"id", "label", "enabled", "scope": "track"|"audio"|"subtitle", "match": "all"|"any",
 "conditions": [{"field", "op", "value"}],      # celles des critères personnalisés
 "actions": [{"do", "value"}]}

Les règles s'appliquent dans l'ordre, chacune sur le résultat des précédentes. Rien n'est écrit ici :
apply() ne fait que proposer des valeurs, validées ensuite dans les fenêtres de correction.
"""
import copy
import re

from .languages import input_error, name as lang_name, norm_lang
from .probe import FLAGS
from .rules import describe_conditions, matches, split_list, validate_condition, with_siblings

SCOPES = {"track": "Une piste audio ou de sous-titres", "audio": "Une piste audio",
          "subtitle": "Une piste de sous-titres"}
ACTIONS = {
    "lang": "Définir la langue", "title": "Remplacer le titre par", "strip": "Retirer du titre",
    "flag_on": "Cocher le flag", "flag_off": "Décocher le flag",
    "only_default": "En faire la seule piste par défaut", "remove": "Supprimer la piste",
}
NO_VALUE = {"only_default", "remove"}
FLAG_CHOICES = [f for f in FLAGS if f not in ("dub", "descriptions", "captions")]   # les autres ne s'écrivent pas
TITLE_FIELDS = "{langue} {code} {codec} {canaux} {lignes} {titre}"

_CODECS = {"subrip": "SRT", "mov_text": "SRT", "hdmv_pgs_subtitle": "PGS", "dvd_subtitle": "VobSub",
           "truehd": "TrueHD", "opus": "Opus", "vorbis": "Vorbis", "webvtt": "VTT"}
_LAYOUTS = {1: "1.0", 2: "2.0", 6: "5.1", 7: "6.1", 8: "7.1"}


def _example(rid, label, scope, conditions, *actions):
    return {"id": "exemple-" + rid, "label": label, "enabled": False, "scope": scope, "match": "all",
            "conditions": [dict(zip(("field", "op", "value"), c)) for c in conditions],
            "actions": [{"do": d, "value": v} for d, v in actions]}


def examples():
    """Règles proposées au départ, toutes désactivées."""
    return [
        _example("vff", "Titre VFF → langue fr-FR", "track",
                 [("title", "regex", r"\b(VFF|TrueFrench)\b")], ("lang", "fr-FR")),
        _example("vfq", "Titre VFQ → langue fr-CA", "track",
                 [("title", "regex", r"\bVFQ\b")], ("lang", "fr-CA")),
        _example("force-titre", "Titre « forcé » → flag forcé", "subtitle",
                 [("title", "regex", r"^(?!.*\b(non|not|un)[ -]?forc).*\bforc(ed|é)")], ("flag_on", "forced")),
        _example("force-lignes", "Sous-titre bien plus court que l'autre de même langue → flag forcé", "subtitle",
                 [("lines_pct", "lt", "30")], ("flag_on", "forced")),
        _example("sdh", "Titre SDH → flag malentendants", "subtitle",
                 [("title", "regex", r"\bSDH\b|malentendant|hearing")], ("flag_on", "hearing_impaired")),
        _example("commentaire", "Titre « commentaire » → flag commentaire", "audio",
                 [("title", "regex", "commentary|commentaire")], ("flag_on", "comment")),
        _example("titre", "Titre vide → nom de la langue", "track",
                 [("title", "empty", ""), ("lang", "not_empty", "")], ("title", "{langue}")),
    ]


def action_problem(a):
    value = str(a["value"]).strip()
    if a["do"] not in ACTIONS:
        return f"Action inconnue : {a['do']}"
    if a["do"] == "lang":
        return input_error(value)
    if a["do"] == "strip" and not split_list(value):
        return "Retirer du titre : texte manquant"
    if a["do"] in ("flag_on", "flag_off") and value not in FLAG_CHOICES:
        return "Flag inconnu"
    return ""


def problem(rule):
    """Message d'erreur, ou ''."""
    if not rule["conditions"] or not rule["actions"]:
        return "Il faut au moins une condition et une action"
    found = [validate_condition(rule["scope"], c) for c in rule["conditions"]] + list(map(action_problem, rule["actions"]))
    return next(filter(None, found), "")


def describe_rule(rule):
    parts = []
    for a in rule["actions"]:
        value = FLAGS.get(a["value"], a["value"]) if a["do"].startswith("flag") else f"« {a['value']} »"
        parts.append(ACTIONS[a["do"]] + ("" if a["do"] in NO_VALUE else f" {value}"))
    return f"{SCOPES[rule['scope']]} : {describe_conditions(rule)} → " + " ; ".join(parts)


def uses_lines(rules):
    return any(c["field"].startswith("lines") for r in rules for c in r["conditions"]) or any(
        a["do"] == "title" and "{lignes}" in a["value"] for r in rules for a in r["actions"])


def render_title(template, t):
    lines = t.get("lines")
    values = {"langue": lang_name(t["lang"]).capitalize(), "code": norm_lang(t["lang"]) and t["lang"],
              "codec": _CODECS.get(t["codec"], t["codec"].upper()),
              "canaux": _LAYOUTS.get(t.get("channels"), str(t.get("channels") or "")),
              "lignes": "" if lines is None else str(lines), "titre": t["title"]}
    text = re.sub(r"\{(\w+)\}", lambda m: values.get(m[1].lower(), m[0]), template)
    return re.sub(r"\s{2,}", " ", text).strip()


def _act(a, t, group, matched):
    """group : toutes les pistes restantes du même type ; matched : celles que la règle vise."""
    do, value = a["do"], a["value"]
    if do == "lang":
        if norm_lang(value) != norm_lang(t["lang"]):
            t["lang"] = value.strip()
    elif do == "title":
        t["title"] = render_title(value, t)
    elif do == "strip":
        for x in split_list(value):
            t["title"] = re.sub(re.escape(x), "", t["title"], flags=re.I)
        t["title"] = re.sub(r"\s{2,}", " ", t["title"]).strip(" -_|")
    elif do == "flag_on" and value not in t["flags"]:
        t["flags"].append(value)
    elif do == "flag_off" and value in t["flags"]:
        t["flags"].remove(value)
    elif do == "only_default" and t is matched[0]:
        for other in group:
            other["flags"] = [f for f in other["flags"] if f != "default"]
        t["flags"].append("default")
    elif do == "remove":
        # Un film garde toujours au moins une piste audio.
        if t["type"] != "audio" or sum(not x["removed"] for x in group) > 1:
            t["removed"] = True


def apply(tracks, rules):
    """-> ({(type, n): {"lang", "title", "flags"}}, {(type, n) à supprimer}, {id de règle: pistes changées})"""
    state = [{**copy.deepcopy(t), "removed": False} for t in tracks if t["type"] != "video"]
    hits = {}
    view = lambda: [(t["lang"], t["title"], frozenset(t["flags"]), t["removed"]) for t in state]
    for rule in rules:
        before = view()
        for kind in ("audio", "subtitle") if rule["scope"] == "track" else (rule["scope"],):
            group = [t for t in state if t["type"] == kind and not t["removed"]]
            matched = [t for t, seen in zip(group, with_siblings(group)) if matches(rule, seen)]
            for a in rule["actions"]:
                for t in matched:
                    _act(a, t, group, matched)
        hits[rule["id"]] = sum(a != b for a, b in zip(before, view()))
    key = lambda t: (t["type"], t["n"])
    return ({key(t): {k: t[k] for k in ("lang", "title", "flags")} for t in state},
            {key(t) for t in state if t["removed"]}, hits)
