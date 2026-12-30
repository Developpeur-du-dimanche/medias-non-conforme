"""Radarr / Sonarr (API v3) : custom formats, releases téléchargées, comparaison avec les noms de fichiers.

Les custom formats d'une release viennent du serveur (historique, sinon /parse) : c'est lui qui applique ses
règles (langue, taille, qualité…). Les regex récupérées servent à expliquer un écart."""
import hashlib
import http.client
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import lru_cache

import regex

from .languages import fold

PAGE = 500
EDIT = 100  # fiches modifiées par requête
TAG_LABEL = re.compile(r"[a-z0-9-]+")  # imposé par Radarr/Sonarr à la création
REGEX_SPECS = {"ReleaseTitleSpecification": "titre", "ReleaseGroupSpecification": "groupe",
               "EditionSpecification": "édition"}


class ArrError(Exception):
    pass


class Stopped(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Une redirection enverrait la clé API ailleurs."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ArrError(f"Le serveur redirige vers {newurl} : indiquez l'adresse complète (ex. …/radarr)")


def base_url(url):
    url = url.strip().rstrip("/")
    return url if re.match(r"https?://", url, re.I) else "http://" + url


def _reason(error):
    """Explication donnée par le serveur : [{"errorMessage"}] ou {"message"}."""
    try:
        data = json.loads(error.read().decode("utf-8"))
        items = data if isinstance(data, list) else [data]
        text = ", ".join(str(x.get("errorMessage") or x.get("message") or "") for x in items)
    except (OSError, ValueError, AttributeError):
        text = ""
    return f" : {text[:300]}" if text else ""


class Client:
    def __init__(self, url, key, timeout=120):
        self.url = base_url(url)
        self.key, self.timeout = key.strip(), timeout
        self.opener = urllib.request.build_opener(_NoRedirect)

    def get(self, path, **params):
        return self._request("GET", path + ("?" + urllib.parse.urlencode(params) if params else ""))

    def send(self, method, path, body):
        return self._request(method, path, json.dumps(body).encode())

    def _request(self, method, path, body=None):
        headers = {"X-Api-Key": self.key, "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            req = urllib.request.Request(f"{self.url}/api/v3/{path}", body, headers, method=method)
            with self.opener.open(req, timeout=self.timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise ArrError({401: "Clé API refusée", 403: "Accès refusé",
                            404: f"Introuvable : /api/v3/{path} (adresse ou version ?)"}
                           .get(e.code, f"Erreur HTTP {e.code} sur /api/v3/{path}{_reason(e)}")) from e
        except urllib.error.URLError as e:
            raise ArrError(f"Connexion impossible : {e.reason}") from e
        except (OSError, ValueError, http.client.HTTPException) as e:  # délai dépassé, page HTML, adresse invalide…
            raise ArrError(f"Réponse inutilisable : {e}") from e

    def status(self):
        s = self.get("system/status")
        app = s.get("appName") if isinstance(s, dict) else None
        if app not in ("Radarr", "Sonarr"):
            raise ArrError("Ce serveur n'est ni Radarr ni Sonarr")
        return app, s.get("version", "")


# --- Synchronisation ---------------------------------------------------------

def _names(resource):
    return [f["name"] for f in resource.get("customFormats") or []]


def _parts(path):
    """Éléments d'un chemin, comparables entre Windows, Linux et macOS."""
    return re.split(r"[\\/]+", unicodedata.normalize("NFC", path).lower().rstrip("\\/"))


def _quality(resource):
    return ((resource.get("quality") or {}).get("quality") or {}).get("name")


def _origin(grab):
    """Ce que la prise apprend du fichier : release, date, custom formats, fiche sur le tracker."""
    data = {k.lower(): v for k, v in (grab.get("data") or {}).items()}
    url = str(data.get("nzbinfourl") or "")  # nom d'API commun aux torrents et à Usenet
    return {"release": grab["sourceTitle"], "grabbed": grab["date"], "formats": _names(grab),
            "indexer": str(data.get("indexer") or ""),
            "url": url if re.match(r"https?://", url, re.I) else ""}


# Un import fait à la main porte le nom du fichier : « Film (2007) » ne dit rien de la release.
_RELEASE = re.compile(r"\b(\d{3,4}[pi]|web|web-?dl|web-?rip|blu-?ray|b[dr]-?rip|hd-?light|remux|dvd-?rip|hdtv)\b", re.I)


def _from_import(done):
    """Origine d'un fichier importé à la main, sans prise ; None si son nom n'est pas celui d'une release."""
    if not done or not _RELEASE.search(re.sub(r"[._]", " ", done.get("sourceTitle") or "")):
        return None
    out = _origin(done)
    out["imported"] = out.pop("grabbed")
    return out


def _formats(raw):
    out = []
    for f in raw:
        specs = []
        for s in f.get("specifications") or []:
            value = next((x.get("value") for x in s.get("fields") or [] if x.get("name") == "value"), None)
            specs.append({"name": s.get("name", ""), "type": s.get("implementation", ""), "value": value,
                          "negate": bool(s.get("negate")), "required": bool(s.get("required"))})
        out.append({"name": f["name"], "include": bool(f.get("includeCustomFormatWhenRenaming")), "specs": specs})
    return out


def _profiles(raw):
    """Custom formats appliqués par chaque profil de qualité (score non nul). Clés en texte : passage par JSON."""
    return {str(p["id"]): {"name": p.get("name") or "", "scores": {
        x["name"]: x["score"] for x in p.get("formatItems") or [] if x.get("name") and x.get("score")}} for p in raw}


def sync(client, previous=None, progress=lambda text: None, stopped=lambda: False):
    """Tout ce qu'il faut pour comparer, sous forme sérialisable."""
    def get(path, **params):
        if stopped():
            raise Stopped
        return client.get(path, **params)

    app, version = client.status()
    movies = app == "Radarr"
    owner = "movieId" if movies else "seriesId"
    progress(f"{app} : custom formats…")
    raw_formats = get("customformat")
    naming = get("config/naming")
    profiles = _profiles(get("qualityprofile"))
    digest = hashlib.sha1(json.dumps(raw_formats, sort_keys=True).encode()).hexdigest()

    progress(f"{app} : fichiers…")
    files = []
    labels = {t["id"]: t["label"] for t in get("tag")}

    def add(f, item, kind):
        info = f.get("mediaInfo") or {}
        quality = _quality(f)
        files.append({
            "id": f.get("id"), "owner": f.get(owner), "path": f.get("path", ""), "title": item.get("title", ""), "naming": kind,
            "quality": quality, "slug": str(item.get("titleSlug") or ""),
            "profile": str(item.get("qualityProfileId", "")),
            "tags": sorted(labels[t] for t in item.get("tags") or [] if t in labels),
            "scene": f.get("sceneName") or "",
            # Textes du nom qui peuvent être confondus avec un custom format (ex. « HDR10 »)
            "other": [str(x) for x in (quality, f.get("releaseGroup"), f.get("edition"), info.get("videoCodec"),
                                       info.get("videoDynamicRange"), info.get("videoDynamicRangeType"),
                                       info.get("audioCodec")) if x]})
    if movies:
        for m in get("movie"):
            # Un film sans fichier est gardé : son dossier suffit à le relier (voir ArrStore.attach).
            add({"movieId": m["id"], "path": m.get("path") or "", **(m.get("movieFile") or {})}, m, "movie")
            files[-1].update(folder=_parts(m.get("path") or "")[-1], missing=not m.get("movieFile"))
    else:
        series = [s for s in get("series") if (s.get("statistics") or {}).get("episodeFileCount", 1)]
        with ThreadPoolExecutor(4) as pool:
            jobs = [(s, pool.submit(get, "episodefile", seriesId=s["id"])) for s in series]
            try:
                for i, (s, job) in enumerate(jobs, 1):
                    for f in job.result():
                        add(f, s, s.get("seriesType") or "standard")
                    progress(f"{app} : fichiers, série {i} / {len(jobs)}")
            except BaseException:
                pool.shutdown(wait=False, cancel_futures=True)
                raise

    def history(code, name):
        page = seen = 0
        while True:
            page += 1
            r = get("history", page=page, pageSize=PAGE, sortKey="date", sortDirection="descending", eventType=code)
            records = r.get("records") or []
            seen += len(records)
            progress(f"{app} : historique, {seen} / {r.get('totalRecords', '?')}")
            yield from (x for x in records if x.get("eventType") == name)
            if len(records) < PAGE:
                return

    imports = {}  # id du fichier -> import le plus récent
    by_owner = {} # film -> ses imports, du plus récent au plus ancien
    for h in history(3, "downloadFolderImported"):
        data = {k.lower(): v for k, v in (h.get("data") or {}).items()}
        imports.setdefault(str(data.get("fileid", "")), h)
        by_owner.setdefault(h.get(owner), []).append(h)
    grabs = {}    # (téléchargement, film ou série) -> prises, de la plus récente à la plus ancienne
    for h in history(1, "grabbed"):
        if h.get("downloadId"):
            grabs.setdefault((h["downloadId"].lower(), h.get(owner)), []).append(h)

    def grab_of(done, owner_id):
        """Prise à l'origine de cet import."""
        if not done or not done.get("downloadId"):
            return None
        found = grabs.get((done["downloadId"].lower(), owner_id), [])
        return next((g for g in found if g["date"] <= done["date"]), found[0] if found else None)

    cache = dict(previous["parsed"]) if previous and previous.get("digest") == digest else {}
    used = {}
    for i, f in enumerate(files, 1):
        scene, owner_id, quality = f.pop("scene"), f["owner"], f.pop("quality")
        done = imports.get(str(f.pop("id")))
        grab = grab_of(done, owner_id)
        if grab:
            f.update(_origin(grab), source="historique")
        elif scene:
            if scene not in cache:
                progress(f"{app} : releases sans historique, fichier {i} / {len(files)}")
                cache[scene] = _names(get("parse", title=scene))
            used[scene] = cache[scene]
            f.update(release=scene, source="nom d'origine", formats=cache[scene])
        else:
            # Radarr donne un nouvel identifiant au fichier s'il l'a cru disparu (renommage, conversion, déplacement).
            # Son dernier import dans la même qualité est alors le plus plausible (une version 4K a pu passer depuis).
            # Une série a un import par épisode : le dernier n'y prouverait rien.
            manual, guess = _from_import(done), False
            if not done and movies and quality:
                done = next((h for h in by_owner.get(owner_id, []) if _quality(h) == quality), None)
                grab, manual, guess = grab_of(done, owner_id), _from_import(done), True
            if grab or manual:
                f.update(_origin(grab) if grab else manual, source="import manuel" if not grab else "historique")
                if guess:
                    f.update(source="probable : fichier réenregistré depuis l'import", guess=True)
            else:
                f.update(release="", source="", formats=[])
    formats = {"movie": naming.get("standardMovieFormat")} if movies else {
        k: naming.get(k + "EpisodeFormat") for k in ("standard", "daily", "anime")}
    return {"app": app, "version": version, "digest": digest, "formats": _formats(raw_formats),
            "profiles": profiles, "labels": sorted(labels.values()),
            "naming": {k: v or "" for k, v in formats.items()}, "files": files, "parsed": used,
            "synced": datetime.now().isoformat(timespec="seconds")}


# --- Modification des tags ----------------------------------------------------

def new_tag_result():
    return {"tags": {}, "changed": set(), "gone": 0, "created": []}


def apply_tags(client, items, add, remove, out, progress=lambda text: None, stopped=lambda: False):
    """Ajoute et retire des tags sur des fiches {id: slug} ; out (new_tag_result) est rempli au fur et à mesure.

    L'état réel est relu avant d'écrire : le serveur refuse tout le lot si une fiche n'existe plus, et un
    identifiant peut désigner un autre film si sa base a été recréée (d'où la vérification du slug)."""
    app, _ = client.status()
    path, key = ("movie", "movieIds") if app == "Radarr" else ("series", "seriesIds")
    progress(f"{app} : lecture des fiches…")
    live = {m["id"]: set(m.get("tags") or []) for m in client.get(path)
            if m["id"] in items and str(m.get("titleSlug") or "") == items[m["id"]]}
    out["gone"] = len(items) - len(live)
    ids = {t["label"]: t["id"] for t in client.get("tag")}

    def edit(action, tags, targets):
        for i in range(0, len(targets), EDIT):
            if stopped():
                raise Stopped
            progress(f"{app} : tags, {i} / {len(targets)} ({'ajout' if action == 'add' else 'retrait'})")
            labels = {n: label for label, n in ids.items()}
            for m in client.send("PUT", f"{path}/editor", {key: targets[i:i + EDIT], "tags": tags, "applyTags": action}):
                live[m["id"]] = set(m.get("tags") or [])
                out["changed"].add(m["id"])
                out["tags"][m["id"]] = sorted(labels[t] for t in live[m["id"]] if t in labels)

    if stopped():
        raise Stopped
    if live:
        for label in add:
            if label not in ids:
                ids[label] = client.send("POST", "tag", {"label": label})["id"]
                out["created"].append(label)
    for action, wanted in (("add", add), ("remove", remove)):
        tags = [ids[label] for label in wanted if label in ids]
        targets = [n for n, has in live.items() if (set(tags) - has if action == "add" else has & set(tags))]
        if targets:
            edit(action, tags, targets)


# --- Renommage par Radarr/Sonarr ----------------------------------------------

COMMAND_WAIT = 120  # secondes laissées au serveur : la commande peut attendre derrière une autre tâche


def rename_preview(client, owners, progress=lambda text: None, stopped=lambda: False):
    """owners : {fiche: [médias]}. Produit (média, {"id", "old", "new"}), ou (média, None) si son nom convient déjà.

    Les chemins sont relatifs au dossier du film ou de la série. Rien n'est modifié."""
    app, _ = client.status()
    movies = app == "Radarr"
    if client.get("config/naming").get("renameMovies" if movies else "renameEpisodes") is False:
        raise ArrError(f"le renommage est désactivé dans {app} (Settings → Media Management)")
    for i, (owner, medias) in enumerate(owners.items(), 1):
        if stopped():
            raise Stopped
        progress(f"{app} : noms proposés, {i} / {len(owners)}")
        found = [{"id": r["movieFileId" if movies else "episodeFileId"], "old": r["existingPath"], "new": r["newPath"]}
                 for r in client.get("rename", **{"movieId" if movies else "seriesId": owner})]
        for m in medias:
            parts = _parts(m["path"])
            # Le chemin entier doit concorder : l'identifiant seul pourrait désigner un autre fichier.
            yield m, next((r for r in found if parts[-len(_parts(r["old"])):] == _parts(r["old"])), None)


def rename_files(client, owner, renames, stopped=lambda: False):
    """Fait renommer ces fichiers d'une même fiche ; [(chemin vu du serveur, erreur ou "")], dans l'ordre."""
    app, _ = client.status()
    movies = app == "Radarr"
    command = client.send("POST", "command", {"name": "RenameFiles", "movieId" if movies else "seriesId": owner,
                                              "files": [r["id"] for r in renames]})
    end = time.monotonic() + COMMAND_WAIT
    while command.get("status") in ("queued", "started") and time.monotonic() < end and not stopped():
        time.sleep(0.3)
        command = client.get(f"command/{command['id']}")
    pending = command.get("status") in ("queued", "started")
    out = []
    for r in renames:
        # Le serveur dit « completed » même si un fichier n'a pas pu être renommé : on relit son chemin.
        path = client.get(f"{'moviefile' if movies else 'episodefile'}/{r['id']}").get("path") or ""
        if re.split(r"[\\/]+", path)[-1] == re.split(r"[\\/]+", r["new"])[-1]:
            out.append((path, ""))
        elif pending:
            out.append((path, f"{app} n'a pas encore terminé, il peut le renommer plus tard : relancez un scan"))
        else:
            out.append((path, f"{app} n'a pas renommé ce fichier (voir ses journaux)"))
    return out


def local_path(path, rename):
    """Chemin local après renommage : seule la partie sous le dossier du film ou de la série change."""
    for _ in _parts(rename["old"]):
        path = os.path.dirname(path)
    return os.path.join(path, *re.split(r"[\\/]+", rename["new"]))


def rename_effect(media, new):
    """(vrai si le nom perd un custom format qu'il devrait garder, description des changements)"""
    ctx, f = media["arr"]["ctx"], media["arr"]["file"]
    new = re.split(r"[\\/]+", new)[-1]

    def written(name):  # sans format attendu, tous ceux du nom et du profil sont « en trop »
        c = ctx.compare(name, {**f, "release": "-", "formats": []})
        return set(c["extra"]) if c else set()
    before, after, wanted = written(media["name"]), written(new), ctx.compare(new, f)
    lost = before - after
    if wanted:
        lost &= set(wanted["expected"])
    parts = [("perd", lost), ("retire", before - after - lost), ("ajoute", after - before),
             ("manque encore", set(wanted["missing"]) - lost if wanted else set())]
    return bool(lost), " ; ".join(f"{text} {', '.join(sorted(names))}" for text, names in parts if names)


# --- Comparaison avec le nom du fichier --------------------------------------

_TOKEN = re.compile(r"(?P<before>[\[({]?)\{(?P<prefix>[-\[({ ._]*)Custom[- ._]+Format(?P<many>s?)"
                    r"(?::(?P<filter>[^{}\])]*?))?(?P<suffix>[-} ._)\]]*)\}", re.I)
_CLOSE = {"[": "]", "(": ")", "{": "}"}


@lru_cache(maxsize=64)
def parse_naming(fmt):
    """None si les custom formats ne sont pas dans le format de nommage ; sinon (parenthèse ouvrante, filtres)."""
    opening, filters = None, []
    for m in _TOKEN.finditer(fmt):
        text = m["filter"] or ""
        if not m["many"]:
            filters.append(("only", (text,)))
        elif text.startswith("-"):
            filters.append(("not", tuple(text[1:].split(","))))
        else:
            filters.append(("only", tuple(text.split(","))) if text.strip() else ("not", ()))
        bracket = next((c for c in reversed(m["before"] + m["prefix"]) if c in _CLOSE), "")
        opening = bracket if opening in (None, bracket) else ""
    return (opening, filters) if filters else None


def _norm(text):
    return re.sub(r"[\s._-]+", " ", fold(text)).strip()


def _written_forms(name):
    """Un nom de custom format tel qu'il peut être écrit dans un nom de fichier (caractères interdits)."""
    table = {"\\": "+", "/": "+", "?": "!", "*": "-", "<": "", ">": "", "|": "", '"': ""}
    replaced = "".join(table.get(c, c) for c in name)
    removed = "".join("" if c in table else c for c in name)
    return {f for t in (replaced, removed) for f in (_norm(t.replace(":", " ")), _norm(t.replace(":", ""))) if f}


class Context:
    """Une instance synchronisée, prête pour les comparaisons."""

    def __init__(self, name, data, url="", instance=""):
        self.name, self.data, self.url, self.instance = name, data, url, instance
        self.formats = {f["name"]: f for f in data["formats"]}
        self.by_naming = {}
        for kind, fmt in data["naming"].items():
            parsed = parse_naming(fmt)
            if parsed:
                names = [n for n, f in self.formats.items() if f["include"] and any(
                    (n in v) == (mode == "only") for mode, v in parsed[1])]
                forms = sorted(((form, n) for n in names for form in _written_forms(n)), key=lambda x: -len(x[0]))
                self.by_naming[kind] = (parsed[0], set(names), forms)

    def profile(self, f):
        """Profil de qualité du film ou de la série ; None s'il est inconnu (synchronisation antérieure aux profils)."""
        return self.data.get("profiles", {}).get(f.get("profile"))

    def compare(self, filename, f):
        """{"expected", "missing", "extra", "ignored"} ou None si rien n'est comparable.

        Radarr écrit dans le nom tous les custom formats détectés, même ceux que le profil n'applique pas :
        ces derniers ("ignored") ne sont donc jamais un écart, qu'ils soient présents ou absents."""
        if f["naming"] not in self.by_naming or not f["release"]:
            return None
        opening, allowed, forms = self.by_naming[f["naming"]]
        expected = [n for n in f["formats"] if n in allowed]
        # À longueur de texte ambiguë, privilégier la lecture qui donne les formats attendus.
        forms = [x for x in forms if x[1] in expected] + [x for x in forms if x[1] not in expected]
        stem = os.path.splitext(filename)[0]
        other = {_norm(x) for x in f["other"]}
        present = _bracketed(stem, opening, forms, expected, other) if opening else None
        if present is None:
            text, title = _norm(stem), _norm(re.sub(r'[\\/:*?"<>|]', "", f["title"]))
            if title and text.startswith(title):
                text = text[len(title):]
            present = _search(text, forms)
            if opening:  # pas de bloc reconnaissable : impossible d'affirmer qu'un format est en trop
                present &= set(expected)
            present -= {n for form, n in forms if form in other and n not in expected}
        profile = self.profile(f)
        applied = allowed if profile is None else allowed & set(profile["scores"])
        return {"expected": [n for n in expected if n in applied],
                "missing": [n for n in expected if n in applied and n not in present],
                "extra": sorted((present - set(expected)) & applied),
                "ignored": sorted((present ^ set(expected)) - applied)}

    def explain(self, name, release):
        """Conditions du custom format, évaluées sur le nom de la release quand c'est une regex."""
        out = []
        for s in self.formats.get(name, {}).get("specs", []):
            label = s["name"] or s["type"]
            hint = " (ne doit pas correspondre)" if s["negate"] else ""
            if s["type"] in REGEX_SPECS and s["value"]:
                mark = "?"
                if s["type"] == "ReleaseTitleSpecification":
                    try:
                        hit = regex.search(s["value"], release, regex.I, timeout=1)
                        mark = "✓" if bool(hit) != s["negate"] else "✗"
                    except (regex.error, TimeoutError):
                        pass  # syntaxe propre à .NET
                out.append(f"{mark} {label}{hint} : {s['value']}")
            else:
                out.append(f"– {label}{hint} : évalué par {self.data['app']}")
        return out


def _search(text, forms):
    found = set()
    for form, name in forms:
        if form in text:
            new = re.sub(rf"(?<!\w){re.escape(form)}(?!\w)", "\0", text)
            if new != text:
                found.add(name)
                text = new
    return found


def _tile(text, forms):
    """Découpe tout le texte en noms de custom formats ; None si impossible."""
    dead = set()

    def walk(pos):
        if pos >= len(text):
            return []
        if pos in dead:
            return None
        for form, name in forms:
            end = pos + len(form)
            if text.startswith(form, pos) and (end == len(text) or text[end] == " "):
                rest = walk(end + 1)
                if rest is not None:
                    return [name] + rest
        dead.add(pos)
        return None
    return walk(0) if text else None


def _bracketed(stem, opening, forms, expected, other):
    """Contenu du bloc [custom formats] ; None si aucun bloc n'est entièrement composé de custom formats."""
    a, b = re.escape(opening), re.escape(_CLOSE[opening])
    best, score = None, (0, 0)
    for text in re.findall(rf"{a}([^{a}{b}]*){b}", stem):
        names = _tile(_norm(text), forms)
        if not names:
            continue
        hits = len(set(names) & set(expected))
        if not hits and _norm(text) in other:
            continue
        if (hits, len(names)) > score:
            best, score = set(names), (hits, len(names))
    return best


# --- Conservation et association aux médias ----------------------------------

class ArrStore:
    """Dernière synchronisation de chaque instance, gardée dans arr.json."""

    def __init__(self, path):
        self.path = path
        try:
            self.data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            self.data = {}
        self.contexts, self.index, self.folders = {}, {}, {}

    def configure(self, instances):
        """À rappeler quand les instances ou leurs données changent."""
        self.contexts, self.index, self.folders = {}, {}, {}
        for i in instances:
            data = self.data.get(i["id"])
            if not data:
                continue
            ctx = self.contexts[i["id"]] = Context(i["name"] or data["app"], data, base_url(i["url"]), i["id"])
            for f in data["files"]:
                parts = _parts(f["path"])
                if not f.get("missing"):
                    self.index.setdefault(parts[-1], []).append((parts, ctx, f))
                if f.get("folder"):     # films seulement : « Season 1 » ne désigne pas une série
                    folder = parts if f["missing"] else parts[:-1]
                    if folder[-1] == f["folder"]:
                        self.folders.setdefault(f["folder"], []).append((folder, ctx, f))

    def attach(self, media):
        """media["arr"] : None si rien n'est synchronisé, sinon {"ctx", "file", "folder"} (file None si non suivi).

        Le nom du fichier d'abord ; à défaut ("folder" vrai), le dossier du film : Radarr peut ignorer un renommage
        récent ou croire le fichier disparu."""
        media["arr"] = None
        if not self.contexts:
            return
        parts = _parts(media["path"])
        found, folder = self._closest(parts, self.index.get(parts[-1], [])), False
        if not found and parts[-1] not in self.index:
            found, folder = self._closest(parts[:-1], self.folders.get(parts[-2] if len(parts) > 1 else "", [])), True
        media["arr"] = {"ctx": found[0], "file": found[1], "folder": folder} if found else {
            "ctx": None, "file": None, "folder": False}

    def attach_all(self, medias):
        """Un fichier que Radarr suit déjà ailleurs n'est pas aussi celui d'un doublon ou d'un bonus voisin."""
        for m in medias:
            self.attach(m)
        exact = {id(m["arr"]["file"]) for m in medias if m["arr"] and m["arr"]["file"] and not m["arr"]["folder"]}
        for m in medias:
            if m["arr"] and m["arr"]["folder"] and id(m["arr"]["file"]) in exact:
                m["arr"] = {"ctx": None, "file": None, "folder": False}

    @staticmethod
    def _closest(parts, candidates):
        """(contexte, fichier) dont le chemin ressemble le plus ; None si aucun ou si plusieurs se valent.

        Les chemins vus par Radarr (Docker, NAS…) diffèrent souvent : on compare à partir de la fin."""
        scored = []
        for theirs, ctx, f in candidates:
            n = 0
            for a, b in zip(reversed(parts), reversed(theirs)):
                if a != b:
                    break
                n += 1
            scored.append((n, ctx, f))
        scored.sort(key=lambda x: -x[0])
        return scored[0][1:] if scored and (len(scored) == 1 or scored[0][0] > scored[1][0]) else None

    def labels(self):
        """Tous les tags connus, même inutilisés."""
        return {t for c in self.contexts.values()
                for t in [*c.data.get("labels", []), *(t for f in c.data["files"] for t in f.get("tags", []))]}

    def set_tags(self, instance, result):
        """Reporte ici des tags modifiés dans Radarr/Sonarr, sans attendre une synchronisation."""
        data = self.data[instance]
        for f in data["files"]:
            if f.get("owner") in result["tags"]:
                f["tags"] = result["tags"][f["owner"]]
        data["labels"] = sorted({*data.get("labels", []), *result["created"]})

    def renamed(self, media, new_path):
        """Suit un renommage fait ici, en attendant que Radarr rescanne."""
        f = (media.get("arr") or {}).get("file")
        if f and not f.get("missing"):      # sans fichier, le chemin est celui du dossier
            f["path"] = re.sub(r"[^\\/]*$", lambda _: os.path.basename(new_path), f["path"], count=1)

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False), "utf-8")
        tmp.replace(self.path)


def unseen(media):
    """Ce que Radarr ignore du fichier d'un film relié par son dossier ; "" s'il est à jour."""
    link = media.get("arr") or {}
    if not link.get("folder"):
        return ""
    if link["file"]["missing"]:
        return f"{link['ctx'].name} connaît ce film mais le croit sans fichier"
    name = re.split(r"[\\/]+", link["file"]["path"])[-1]
    return f"{link['ctx'].name} connaît ce fichier sous un autre nom : {name}"


def dated(f):
    """« téléchargée le … », « importée le … » (import manuel) ou ""."""
    for key, text in (("grabbed", "téléchargée"), ("imported", "importée")):
        date = grab_date(f, key)
        if date:
            return f"{text} le {date}"
    return ""


def grab_date(f, key="grabbed"):
    """Date et heure locales du téléchargement ; '' si inconnues (nom d'origine seul, synchronisation ancienne)."""
    try:
        # Python 3.10 ne lit pas le « Z » final ; les fractions de seconde sont inutiles ici.
        utc = datetime.strptime(f.get(key, "")[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        return utc.astimezone().strftime("%d/%m/%Y %H:%M")
    except (ValueError, OSError):
        return ""


def tags(media):
    """Tags du film ou de la série dans Radarr/Sonarr."""
    f = (media.get("arr") or {}).get("file")
    return f.get("tags", []) if f else []  # absent des synchronisations antérieures aux tags


def targets(medias):
    """({(instance, fiche): {"slug", "tags", "app"}}, {"unlinked", "old"}) : fiches de ces fichiers, et fichiers sans fiche."""
    found, left_out = {}, {"unlinked": 0, "old": 0}
    for m in medias:
        link = m.get("arr") or {}
        f = link.get("file")
        if not f:
            left_out["unlinked"] += 1
        elif f.get("owner") is None or not f.get("slug"):   # synchronisation antérieure à cette fonction
            left_out["old"] += 1
        else:
            found[(link["ctx"].instance, f["owner"])] = {"slug": f["slug"], "tags": f.get("tags", []),
                                                         "app": link["ctx"].data["app"]}
    return found, left_out


def torrent_url(media):
    """Fiche, sur le tracker, du torrent d'où vient le fichier ; "" si elle est inconnue."""
    f = (media.get("arr") or {}).get("file")
    return f.get("url", "") if f else ""  # absent des synchronisations antérieures aux liens


def page_url(media):
    """Fiche du film ou de la série dans Radarr/Sonarr ; "" si elle est inconnue."""
    link = media.get("arr") or {}
    slug = link["file"].get("slug") if link.get("file") else ""  # absent des synchronisations antérieures aux liens
    if not slug:
        return ""
    kind = "movie" if link["ctx"].data["app"] == "Radarr" else "series"
    return f"{link['ctx'].url}/{kind}/{urllib.parse.quote(slug)}"


def comparison(media):
    link = media.get("arr")
    if not link or not link["file"]:
        return None
    return link["ctx"].compare(media["name"], link["file"])
