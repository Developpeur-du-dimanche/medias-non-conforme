"""Codes de langue : validation, noms et recherche pour l'auto-complétion.

languages.txt vient de « mkvmerge --list-languages » : code ISO 639-2B ou 639-3|code ISO 639-1|nom anglais."""
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QLocale

FRENCH = {
    "fr": "Français", "en": "Anglais", "ja": "Japonais", "es": "Espagnol", "de": "Allemand", "it": "Italien",
    "pt": "Portugais", "nl": "Néerlandais", "ko": "Coréen", "zh": "Chinois", "ru": "Russe", "ar": "Arabe",
    "pl": "Polonais", "sv": "Suédois", "no": "Norvégien", "nb": "Norvégien bokmål", "nn": "Norvégien nynorsk",
    "da": "Danois", "fi": "Finnois", "cs": "Tchèque", "sk": "Slovaque", "hu": "Hongrois", "ro": "Roumain",
    "el": "Grec", "tr": "Turc", "he": "Hébreu", "hi": "Hindi", "th": "Thaï", "vi": "Vietnamien",
    "id": "Indonésien", "ms": "Malais", "uk": "Ukrainien", "bg": "Bulgare", "hr": "Croate", "sr": "Serbe",
    "sl": "Slovène", "et": "Estonien", "lv": "Letton", "lt": "Lituanien", "fa": "Persan", "ca": "Catalan",
    "eu": "Basque", "gl": "Galicien", "is": "Islandais", "ta": "Tamoul", "te": "Télougou", "ml": "Malayalam",
    "bn": "Bengali", "kn": "Kannada", "mr": "Marathi", "ur": "Ourdou", "sq": "Albanais", "mk": "Macédonien",
    "hy": "Arménien", "ka": "Géorgien", "cy": "Gallois", "ga": "Irlandais", "la": "Latin", "br": "Breton",
    "co": "Corse", "oc": "Occitan", "lb": "Luxembourgeois", "fil": "Filipino", "yue": "Cantonais",
    "cmn": "Mandarin", "zxx": "Sans contenu linguistique", "mul": "Plusieurs langues",
}
VARIANTS = {
    "fr-FR": "Français (France, VFF)", "fr-CA": "Français (Canada, VFQ)", "fr-BE": "Français (Belgique)",
    "fr-CH": "Français (Suisse)", "en-US": "Anglais (États-Unis)", "en-GB": "Anglais (Royaume-Uni)",
    "es-ES": "Espagnol (Espagne)", "es-419": "Espagnol (Amérique latine)", "es-MX": "Espagnol (Mexique)",
    "pt-PT": "Portugais (Portugal)", "pt-BR": "Portugais (Brésil)", "zh-Hans": "Chinois simplifié",
    "zh-Hant": "Chinois traditionnel", "zh-TW": "Chinois (Taïwan)", "zh-HK": "Chinois (Hong Kong)",
}
# Codes 639-2T, absents de languages.txt -> 639-1
_T_CODES = dict(x.split(":") for x in (
    "sqi:sq hye:hy eus:eu mya:my zho:zh ces:cs nld:nl fra:fr kat:ka deu:de ell:el isl:is mkd:mk "
    "mri:mi msa:ms fas:fa ron:ro slk:sk bod:bo cym:cy").split())

ALIAS = dict(_T_CODES)  # tout code connu -> code canonique (le plus court)
NAMES = {}              # code canonique -> nom anglais
for _line in Path(__file__).with_name("languages.txt").read_text("utf-8").splitlines():
    _c3, _c1, _name = _line.split("|", 2)
    _code = _c1 or _c3
    ALIAS[_c3] = ALIAS[_code] = _code
    NAMES[_code] = _name


def fold(text):
    """Minuscules, sans accents."""
    text = unicodedata.normalize("NFKD", str(text))
    return "".join(c for c in text if not unicodedata.combining(c)).casefold()


def norm_lang(code):
    """'fre' -> 'fr', 'fr-CA' -> 'fr-ca', indéfini -> ''."""
    code = (code or "").strip().lower().replace("_", "-")
    base, _, rest = code.partition("-")
    if base in ("", "und", "unk", "unknown", "undefined"):
        return ""
    base = ALIAS.get(base, base)
    return f"{base}-{rest}" if rest else base


@lru_cache(maxsize=4096)
def is_known(code):
    """Vrai si la langue, l'écriture et le pays existent (fr, fre, fr-CA, zh-Hant-TW…)."""
    base, *rest = norm_lang(code).split("-")
    if base not in ALIAS or code.strip()[-1] in "-_":
        return False
    if rest and re.fullmatch(r"[a-z]{4}", rest[0]):
        if QLocale.codeToScript(rest.pop(0).capitalize()) == QLocale.Script.AnyScript:
            return False
    if rest and re.fullmatch(r"[a-z]{2}|\d{3}", rest[0]):
        if QLocale.codeToTerritory(rest.pop(0).upper()) == QLocale.Country.AnyTerritory:
            return False
    # Reste : variantes (« 1996 », « valencia ») ou extensions privées (« x-… »)
    return rest[:1] == ["x"] and len(rest) > 1 or all(re.fullmatch(r"[a-z0-9]{5,8}|\d[a-z0-9]{3}", r) for r in rest)


def input_error(code):
    """Message si ce code ne doit pas être écrit dans un fichier, sinon ''."""
    if not norm_lang(code):
        return "Langue non définie : choisissez une langue (ex. fr, en, fr-CA)"
    return "" if is_known(code) else f"Langue inconnue : « {code} » (ex. fr, en, fr-CA)"


def list_error(text):
    bad = [x.strip() for x in str(text).split(";") if x.strip() and not is_known(x)]
    return "Langue inconnue : " + ", ".join(bad) if bad else ""


def canonical(code):
    """'FRE' -> 'fr', 'fr_ca' -> 'fr-CA', 'zh-hant' -> 'zh-Hant'."""
    base, *rest = norm_lang(code).split("-")
    return "-".join([base] + [r.upper() if len(r) == 2 else r.capitalize() if re.fullmatch("[a-z]{4}", r) else r
                              for r in rest])


def name(code):
    c = canonical(code)
    if not c or not is_known(c):
        return ""
    if c in VARIANTS:
        return VARIANTS[c]
    base, _, rest = c.partition("-")
    return (FRENCH.get(base) or NAMES[base]) + (f" ({rest})" if rest else "")


def resolve(text):
    """Texte saisi -> code. Accepte un nom exact (« français ») ; sinon rend le texte tel quel."""
    text = text.strip()
    if is_known(text):
        return canonical(text)
    return _BY_NAME.get(fold(text), text)


# (code, libellé, codes repliés, noms repliés), langues courantes et variantes d'abord
_ENTRIES, _BY_NAME = [], {}


def _index():
    codes = {}
    for alias, code in ALIAS.items():
        codes.setdefault(code, []).append(alias)
    order = []
    for c in FRENCH:
        order += [c] + [v for v in VARIANTS if v.split("-")[0] == c]
    order += [c for c in NAMES if c not in FRENCH]
    for c in order:
        label = name(c) if c in VARIANTS else FRENCH.get(c) or NAMES[c]
        names = [fold(label)] + ([fold(NAMES[c])] if c in NAMES else [])
        _ENTRIES.append((c, label, [fold(c)] + codes.get(c, []), names))
        for n in names:
            _BY_NAME.setdefault(n, c)


_index()


def search(text, limit=30):
    """[(code, libellé)] : code exact, puis début de code ou de nom, puis contenu."""
    q = fold(text.strip())
    if not q:
        return [(c, label) for c, label, _, _ in _ENTRIES[:limit]]
    ranks = ([], [], [], [])
    for c, label, codes, names in _ENTRIES:
        if q in codes:
            ranks[0].append((c, label))
        elif any(n.startswith(q) for n in names) or codes[0].startswith(q + "-"):
            ranks[1].append((c, label))
        elif any(x.startswith(q) for x in codes) or any(" " + q in n or "(" + q in n for n in names):
            ranks[2].append((c, label))
        elif len(q) > 2 and any(q in n for n in names):
            ranks[3].append((c, label))
    return [x for r in ranks for x in r][:limit]
