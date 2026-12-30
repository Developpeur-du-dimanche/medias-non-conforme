"""Radarr / Sonarr : faux serveurs locaux reproduisant l'API v3."""
import copy
import json
import os
import threading
import time
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

from PySide6.QtCore import Qt, QUrl
from PySide6.QtWidgets import QMenu
from test_app import TMP, make
from medianc import arr, rules
from medianc.arrdialog import ArrDialog
from medianc.fixdialogs import EditDialog
from medianc.tagdialog import TagDialog
from medianc.ui import MainWindow, make_app
from test_fix import TOOLS


def cf(name, pattern, include=True, kind="ReleaseTitleSpecification", negate=False):
    return {"id": 1, "name": name, "includeCustomFormatWhenRenaming": include, "specifications": [
        {"name": name, "implementation": kind, "negate": negate, "required": False,
         "fields": [{"name": "value", "value": pattern}]}]}


FORMATS = [cf("VFF", r"\b(VFF|TRUEFRENCH)\b"), cf("VFQ", r"\bVFQ\b"), cf("HDR10", r"(?<=\.)HDR10?\b"),
           cf("Rejet", "CAM", include=False), cf("WEB/DL", r"WEB[-.]DL")]


def named(*names):
    return [{"id": 1, "name": n} for n in names]


def profile(i, name, **scores):
    return {"id": i, "name": name, "formatItems": [
        {"format": n, "name": f["name"], "score": scores.get(f["name"].replace("/", ""), 0)} for n, f in enumerate(FORMATS)]}


def quality(name):
    return {"quality": {"quality": {"name": name}}}


def movie(i, title, file, scene="", tags=(), prof=1, **extra):
    return {"id": i, "title": title, "titleSlug": str(1000 + i), "tags": list(tags), "qualityProfileId": prof, "movieFile": {
        "id": 100 + i, "path": f"/movies/{title}/{file}", "sceneName": scene, **extra}}


def event(kind, i, title, download, date, formats=(), file_id=None, **data):
    return {"movieId": i, "seriesId": i, "eventType": kind, "sourceTitle": title, "downloadId": download, "date": date,
            "customFormats": named(*formats), "data": {"fileId": str(file_id)} if file_id else data}


RADARR = {
    "system/status": {"appName": "Radarr", "version": "5.1"},
    "tag": [{"id": 1, "label": "4k"}, {"id": 2, "label": "enfants"}],
    "customformat": FORMATS,
    "config/naming": {"renameMovies": True, "standardMovieFormat": "{Movie CleanTitle} ({Release Year}) {[Custom Formats]}"},
    "qualityprofile": [profile(1, "Tout", VFF=100, VFQ=-50, HDR10=10, WEBDL=5), profile(2, "Léger", VFF=100)],
    "movie": [
        movie(8, "Refait", "Refait (2020) [VFF].mkv", **quality("Bluray-1080p")),
        movie(9, "Autre", "Autre (2020) [VFF].mkv", **quality("WEBDL-1080p")),
        movie(6, "Leger", "Leger (2020) [VFF WEB+DL].mkv", prof=2),
        movie(7, "Lourd", "Lourd (2020) [VFF WEB+DL].mkv"),
        movie(1, "Bon", "Bon (2020) [VFF HDR10].mkv"),
        movie(2, "Ecart", "Ecart (2020) [VFQ].mkv", "Ecart.2020.vieux", tags=[2, 1, 99]),
        movie(3, "Scene", "Scene (2020) [WEB+DL].mkv", "Scene.2020.VFF.WEB-DL"),
        movie(4, "Inconnu", "Inconnu (2020) [VFF].mkv"),
        {"id": 5, "title": "Sans fichier"}],
    "grabbed": [
        event("grabbed", 2, "Ecart.2021.JAMAIS.IMPORTE", "zz", "2024-05-01T00:00:00Z", ["VFQ"],
              nzbInfoUrl="https://tracker.test/jamais"),
        event("grabbed", 2, "Ecart.2020.VFF.HDR10-GRP", "AB", "2024-03-01T00:00:00Z", ["VFF", "HDR10", "Rejet"],
              nzbInfoUrl="https://tracker.test/fiche?id=2&t='x'", indexer="Tracker <1>"),
        event("grabbed", 1, "Bon.2020.TRUEFRENCH.HDR10", "cd", "2024-02-01T00:00:00Z", ["VFF", "HDR10"],
              nzbInfoUrl="file:///C:/Windows/notepad.exe"),
        event("grabbed", 8, "Refait.2020.VFF.HDR10", "l8", "2024-01-01T00:00:00Z", ["VFF", "HDR10"],
              nzbInfoUrl="https://tracker.test/8"),
        event("grabbed", 9, "Autre.2020.VFF.HDR10", "l9", "2024-01-01T00:00:00Z", ["VFF", "HDR10"]),
        event("grabbed", 6, "Leger.2020.VFF.HDR10", "l6", "2024-01-01T00:00:00Z", ["VFF", "HDR10"]),
        event("grabbed", 7, "Lourd.2020.VFF.HDR10", "l7", "2024-01-01T00:00:00Z", ["VFF", "HDR10"]),
        event("grabbed", 2, "Ecart.2020.VFQ", "ef", "2024-01-01T00:00:00Z", ["VFQ"])],
    "downloadFolderImported": [
        event("downloadFolderImported", 2, "x", "ab", "2024-03-02T00:00:00Z", file_id=102),
        event("downloadFolderImported", 1, "x", "CD", "2024-02-02T00:00:00Z", file_id=101),
        # Identifiants différents des fichiers actuels (108 et 109)
        event("downloadFolderImported", 8, "x", "l8", "2024-01-02T00:00:00Z", file_id=88) | quality("Bluray-1080p"),
        event("downloadFolderImported", 9, "x", "l9", "2024-01-02T00:00:00Z", file_id=89) | quality("Bluray-1080p"),
        event("downloadFolderImported", 6, "x", "l6", "2024-01-02T00:00:00Z", file_id=106),
        event("downloadFolderImported", 7, "x", "l7", "2024-01-02T00:00:00Z", file_id=107),
        event("downloadFolderImported", 2, "x", "ef", "2024-01-02T00:00:00Z", file_id=99)],
}
SONARR = {
    "system/status": {"appName": "Sonarr", "version": "4.0"},
    "tag": [{"id": 1, "label": "anime"}],
    "qualityprofile": [profile(3, "Séries", VFF=1, HDR10=1, WEBDL=1)],
    "customformat": FORMATS,
    "config/naming": {"standardEpisodeFormat": "{Series Title} - S{season:00}E{episode:00} {Custom Formats:-HDR10} {Release Group}",
                      "dailyEpisodeFormat": "{Series Title}", "animeEpisodeFormat": "{Series Title}"},
    "series": [{"id": 7, "title": "VFQ Story", "titleSlug": "vfq-story", "tags": [1], "qualityProfileId": 3, "seriesType": "standard", "statistics": {"episodeFileCount": 1}},
               {"id": 8, "title": "Vide", "statistics": {"episodeFileCount": 0}}],
    "episodefile": [{"id": 107, "seriesId": 7, "path": "/tv/VFQ Story/Season 1/VFQ Story - S01E01 WEB+DL GRP.mkv"}],
    "grabbed": [event("grabbed", 7, "VFQ.Story.S01.VFF.HDR10.WEB-DL", "p", "2024-01-01T00:00:00Z", ["VFF", "HDR10", "WEB/DL"])],
    "downloadFolderImported": [event("downloadFolderImported", 7, "x", "p", "2024-01-02T00:00:00Z", file_id=107)],
}


class Fake(BaseHTTPRequestHandler):
    def do_GET(self):
        url, api = urlparse(self.path), self.server.api
        self.server.calls.append(url.path)
        q = parse_qs(url.query)
        name = url.path.removeprefix("/api/v3/")
        code, body = 200, api.get(name)
        if name == "history":
            rows = api[{"1": "grabbed", "3": "downloadFolderImported"}[q["eventType"][0]]]
            size, page = int(q["pageSize"][0]), int(q["page"][0])
            body = {"totalRecords": len(rows), "records": rows[(page - 1) * size:page * size]}
        elif name == "rename":
            owner = int((q.get("movieId") or q["seriesId"])[0])
            body = [r for r in api.get("renames", []) if owner in (r.get("movieId"), r.get("seriesId"))]
        elif name.startswith(("moviefile/", "episodefile/")):
            body = {"path": api["paths"][int(name.split("/")[1])]}
        elif name.startswith("command/"):
            self.server.rename()
            body = {"id": 5, "status": "completed"}
        elif name == "parse":
            body = {"title": q["title"][0], "customFormats": named("VFF", "WEB/DL")}
        if self.headers.get("X-Api-Key") != "cle":
            code, body = 401, {}
        elif body is None:
            code, body = 404, {}
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_PUT(self):
        self.write("PUT")

    def do_POST(self):
        self.write("POST")

    def write(self, method):
        """Reproduit l'éditeur groupé : tout le lot échoue si une fiche manque."""
        api, name = self.server.api, urlparse(self.path).path.removeprefix("/api/v3/")
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.writes.append((method, name, body))
        code, answer = 404, {}
        if self.headers.get("X-Api-Key") != "cle":
            code = 401
        elif self.server.refuse:
            code, answer = 400, [{"errorMessage": "Dossier racine invalide"}]
        elif (method, name) == ("POST", "tag"):
            code, answer = 201, {"id": max(t["id"] for t in api["tag"]) + 1, "label": body["label"]}
            api["tag"].append(answer)
        elif (method, name) == ("POST", "command"):
            code, answer = 201, {"id": 5, "status": "queued"}
        elif method == "PUT" and name in ("movie/editor", "series/editor"):
            kind = name.split("/")[0]
            ids = body["movieIds" if kind == "movie" else "seriesIds"]
            rows = [m for m in api[kind] if m["id"] in ids]
            code, answer = (202, rows) if len(rows) == len(ids) else (500, {"message": "Expected query to return more rows"})
            for m in rows if code == 202 else ():
                tags = set(m.get("tags", []))
                m["tags"] = sorted(tags | set(body["tags"]) if body["applyTags"] == "add" else tags - set(body["tags"]))
        data = json.dumps(answer).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


def serve(api):
    s = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    s.api, s.calls, s.writes, s.refuse = copy.deepcopy(api), [], [], False
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, f"http://127.0.0.1:{s.server_port}"


class Arr(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = make_app()
        cls.radarr, cls.r_url = serve(RADARR)
        cls.sonarr, cls.s_url = serve(SONARR)

    @classmethod
    def tearDownClass(cls):
        for s in (cls.radarr, cls.sonarr):
            s.shutdown()
            s.server_close()
        for name in ("config.json", "arr.json"):    # ne pas laisser ces connexions aux autres modules
            Path(os.environ["MEDIANC_DATA"], name).unlink(missing_ok=True)

    def test_naming(self):
        self.assertIsNone(arr.parse_naming("{Movie Title} {Quality Full}"))
        self.assertEqual(arr.parse_naming("{Movie Title} {[Custom Formats]}{-Release Group}"), ("[", [("not", ())]))
        self.assertEqual(arr.parse_naming("{Movie Title} [{Custom.Formats:-A,B C}]"), ("[", [("not", ("A", "B C"))]))
        self.assertEqual(arr.parse_naming("{Custom Formats:A,B}")[1], [("only", ("A", "B"))])

    def compare(self, fmt, filename, formats, include, **extra):
        ctx = arr.Context("R", {"app": "Radarr", "naming": {"movie": fmt}, "formats": [
            {"name": n, "include": True, "specs": []} for n in include]})
        c = ctx.compare(filename, {"naming": "movie", "release": "r", "title": "Film", "other": [],
                                   "formats": formats, **extra})
        return c["missing"], c["extra"]

    def test_compare(self):
        b, p = "{Movie Title} {[Custom Formats]}", "{Movie Title} {Custom Formats} {Quality}"
        names = ["VFF", "FR", "HDR", "HDR DV", "DV", "HDR10", "A: B"]
        for fmt, file, expected, result, extra in (
            (b, "Film [VFF HDR].mkv", ["VFF", "HDR"], ([], []), {}),
            (b, "Film [VFF][1080p].mkv", ["VFF", "HDR"], (["HDR"], []), {}),
            (b, "Film [HDR DV].mkv", ["HDR", "DV"], ([], []), {}),
            (b, "Film [HDR DV].mkv", ["HDR DV"], ([], []), {}),
            (b, "Film [FR VFF].mkv", ["VFF"], ([], ["FR"]), {}),
            (b, "Film [].mkv", ["VFF"], (["VFF"], []), {}),
            (b, "Film [HDR10].mkv", [], ([], []), {"other": ["HDR10"]}),   # vient de MediaInfo
            (b, "Film [HDR10].mkv", [], ([], ["HDR10"]), {}),
            (b, "Film [VFF Ancien].mkv", ["VFF"], ([], []), {}),
            (b, "Film [A - B].mkv", ["A: B"], ([], []), {}),
            (p, "Film VFF 1080p.mkv", ["VFF"], ([], []), {}),
            (p, "Film VFF.HDR 1080p.mkv", ["VFF"], ([], ["HDR"]), {}),
            (p, "FR Story 1080p.mkv", ["VFF"], (["VFF"], []), {"title": "FR Story"}),
        ):
            self.assertEqual(self.compare(fmt, file, expected, names, **extra), result, (fmt, file, expected))

    def test_profiles(self):
        ctx = arr.Context("R", {"app": "Radarr", "naming": {"movie": "{Movie Title} {[Custom Formats]}"},
                                "formats": [{"name": n, "include": True, "specs": []} for n in ("VFF", "VFQ", "HDR")],
                                "profiles": {"1": {"name": "A", "scores": {"VFF": 10, "VFQ": -5}},
                                             "2": {"name": "B", "scores": {"HDR": 1}}, "3": {"name": "C", "scores": {}}}})
        for number, result in (("1", (["VFF"], ["VFF"], ["VFQ"], ["HDR"])), ("2", (["HDR"], ["HDR"], [], ["VFF", "VFQ"])),
                               ("3", ([], [], [], ["HDR", "VFF", "VFQ"])),
                               ("9", (["VFF", "HDR"], ["VFF", "HDR"], ["VFQ"], []))):   # profil inconnu : tout compte
            c = ctx.compare("Film [VFQ].mkv", {"naming": "movie", "release": "r", "title": "Film", "other": [],
                                               "formats": ["VFF", "HDR"], "profile": number})
            self.assertEqual((c["expected"], c["missing"], c["extra"], c["ignored"]), result, number)

    def test_grab_date(self):
        local = datetime(2026, 12, 23, 1, 7, 15, tzinfo=timezone.utc).astimezone().strftime("%d/%m/%Y %H:%M")
        for text in ("2026-12-23T01:07:15Z", "2026-12-23T01:07:15.1234567Z"):
            self.assertEqual(arr.grab_date({"grabbed": text}), local)
        self.assertEqual((arr.grab_date({}), arr.grab_date({"grabbed": "?"})), ("", ""))

    def test_import_history(self):
        """Release d'un fichier réenregistré : imports manuels, version 4K passée depuis."""
        server, url = serve(RADARR)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        hd, uhd = quality("WEBDL-1080p"), quality("Bluray-2160p")
        done = lambda i, title, download, day, q, file_id: {
            **event("downloadFolderImported", i, title, download, f"2025-01-{day:02}T00:00:00Z", ["VFF"], file_id), **q}
        server.api["movie"] = [movie(i, f"F{i}", f"F{i}.mkv", **hd) for i in range(1, 6)]
        server.api["grabbed"] = [event("grabbed", 1, "F1.2160p-X", "a", "2025-01-08T00:00:00Z")]
        server.api["downloadFolderImported"] = [
            done(1, "F1.2160p-X", "a", 9, uhd, 1), done(1, "F1.1080p.WEB.H265-TyHD", None, 5, hd, 2),   # 4K depuis
            done(1, "F1.720p.WEB-VIEUX", None, 1, hd, 3),
            done(2, "F2.MULTI.1080p.WEB-Y", None, 5, hd, 102),                  # import manuel du fichier actuel
            done(3, "F3 (2007)", None, 5, hd, 5), done(3, "F3.1080p.WEB-Z", None, 1, hd, 6),    # nom sans information
            done(4, "F4.2160p-X", None, 5, uhd, 7),                             # jamais importé dans cette qualité
            done(5, "F5 (2007)", None, 5, hd, 105)]
        files = arr.sync(arr.Client(url, "cle"))["files"]
        self.assertEqual([(f["release"], bool(f.get("guess")), f["formats"]) for f in files], [
            ("F1.1080p.WEB.H265-TyHD", True, ["VFF"]), ("F2.MULTI.1080p.WEB-Y", False, ["VFF"]),
            ("", False, []), ("", False, []), ("", False, [])])
        self.assertEqual(files[1]["source"], "import manuel")
        self.assertTrue(arr.dated(files[0]).startswith("importée le 05/01/2025"), arr.dated(files[0]))
        self.assertEqual(arr.dated(files[2]), "")

    def test_folder_link(self):
        """Radarr en retard : film cru sans fichier, fichier renommé, doublon."""
        server, url = serve(RADARR)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        root = "/movies/Local"
        server.api["movie"] = [
            {**movie(1, "Perdu", ""), "path": f"{root}/Pérdu (1993) [imdbid-tt1]/", "tags": [1]},
            {**movie(2, "Bon", ""), "path": f"{root}/Bon (2020) [imdbid-tt2]"},
            {**movie(3, "Vrac", ""), "path": f"{root}/Vrac (2020) [imdbid-tt3]"}]
        del server.api["movie"][0]["movieFile"]
        server.api["movie"][1]["movieFile"]["path"] = f"{root}/Bon (2020) [imdbid-tt2]/Bon (2020) [VFQ].mkv"
        server.api["movie"][2]["movieFile"]["path"] = f"{root}/Vrac.mkv"        # hors du dossier du film
        store = arr.ArrStore(Path(TMP.name, "absent.json"))
        store.data = {"i": json.loads(json.dumps(arr.sync(arr.Client(url, "cle"))))}
        store.configure([{"id": "i", "name": "Films", "url": url}])

        def link(*paths):
            medias = [{"path": p, "name": os.path.basename(p)} for p in paths]
            store.attach_all(medias)
            return medias
        d = "Z:\\Films\\"
        lost, = link(d + "PE\u0301RDU (1993) [imdbid-tt1]\\Perdu (1993) [VFF].mkv")      # accent décomposé, casse
        self.assertEqual((arr.tags(lost), arr.comparison(lost), arr.unseen(lost)),
                         (["4k"], None, "Films connaît ce film mais le croit sans fichier"))
        self.assertEqual(arr.page_url(lost), url + "/movie/1001")
        self.assertEqual([len(f(lost, {})) for f in (rules._arr_untracked, rules._arr_no_release, rules._arr_unseen)], [0, 0, 1])
        self.assertEqual(list(arr.targets([lost])[0]), [("i", 1)])
        store.renamed(lost, "Z:\\x\\Autre.mkv")
        self.assertTrue(link(lost["path"])[0]["arr"]["file"])                    # le dossier n'a pas été pris pour un fichier
        renamed, = link(d + "Bon (2020) [imdbid-tt2]\\Bon (2020) [VFF HDR10].mkv")
        self.assertEqual(arr.unseen(renamed), "Films connaît ce fichier sous un autre nom : Bon (2020) [VFQ].mkv")
        self.assertEqual(arr.comparison(renamed)["missing"], [])
        exact, double = link(d + "Local\\Bon (2020) [imdbid-tt2]\\Bon (2020) [VFQ].mkv", renamed["path"])
        self.assertEqual((arr.unseen(exact), bool(exact["arr"]["file"]), double["arr"]["file"]), ("", True, None))
        self.assertEqual(len(rules._arr_untracked(double, {})), 1)
        for p in (d + "Local\\Inconnu.mkv", "Z:\\Autre.mkv", "Autre.mkv"):    # une racine n'est pas un dossier de film
            self.assertIsNone(link(p)[0]["arr"]["file"], p)

    def test_errors(self):
        for url, key, text in ((self.r_url, "faux", "Clé API"), ("http://127.0.0.1:9", "cle", "Connexion impossible"),
                               ("pas une adresse", "cle", "")):
            with self.assertRaises(arr.ArrError) as e:
                arr.Client(url, key, 5).status()
            self.assertIn(text, str(e.exception))
            self.assertNotIn("faux", str(e.exception))

    def edit_tags(self, win, wait):
        """Filtrer par critère, puis modifier les tags de ce qui est affiché."""
        self.assertEqual((self.radarr.writes, self.sonarr.writes), ([], []))       # rien n'a été écrit jusqu'ici
        win.rule_filter.setCurrentIndex(win.rule_filter.findData("custom_formats"))
        shown = [m for m, _ in win.model.rows]
        names = lambda d: {d.tree.topLevelItem(i).text(0): d.tree.topLevelItem(i) for i in range(d.tree.topLevelItemCount())}
        ecart = next(m for m in shown if "Ecart" in m["name"])
        d = TagDialog(win, win.arr, shown, [ecart], False)
        rows, total = names(d), len(shown)
        self.assertEqual({t: (r.text(1), r.checkState(0)) for t, r in rows.items()}, {
            "4k": (f"1 / {total}", Qt.PartiallyChecked), "anime": (f"1 / {total}", Qt.PartiallyChecked),
            "enfants": (f"1 / {total}", Qt.PartiallyChecked)})
        self.assertFalse(d.ok.isEnabled())
        self.assertIn("toute la série", d.note.text())
        rows["enfants"].setCheckState(0, Qt.Unchecked)
        self.assertEqual((rows["enfants"].text(2), d.ok.text()), ("retiré de 1", "Appliquer à 1 fiche(s)"))
        d.new.setText("Été")
        d.create()
        self.assertIn("sans accent", d.error.text())
        d.new.setText("A-Refaire")
        d.create()
        rows = names(d)
        self.assertEqual((rows["a-refaire"].text(2), rows["a-refaire"].checkState(0)), (f"ajouté à {total}", Qt.Checked))
        if os.environ.get("SHOT_ARR"):
            d.show()
            self.app.processEvents()
            d.grab().save(os.environ["SHOT_ARR"].replace(".png", "-edit.png"))
        d.radios[1].setChecked(True)                                    # la sélection seule, puis retour
        self.assertEqual({i: list(j["items"]) for i, j in d.jobs().items()}, {win.config["arr"][0]["id"]: [2]})
        d.radios[0].setChecked(True)
        jobs = d.jobs()
        self.assertEqual({k for j in jobs.values() for k in j["items"]}, {m["arr"]["file"]["owner"] for m in shown})
        d.close()
        gone = next(m for m in self.radarr.api["movie"] if m["title"] == "Scene")
        self.radarr.api["movie"].remove(gone)                           # supprimé depuis la synchronisation
        other = next(m for m in self.radarr.api["movie"] if m["title"] == "Lourd")
        other["titleSlug"] = "999"                                      # même identifiant, autre film
        with mock.patch("medianc.arr.EDIT", 1):                         # plusieurs lots
            win.start_tags(jobs)
            wait()
        tags = {m["title"]: arr.tags(next(x for x in shown if m["title"] in x["name"])) for m in self.radarr.api["movie"]
                if any(m["title"] in x["name"] for x in shown)}
        self.assertEqual((tags["Ecart"], tags["Refait"], tags["Lourd"]), (["4k", "a-refaire"], ["a-refaire"], []))
        self.assertEqual(other["tags"], [])
        self.assertEqual(arr.tags(next(m for m in shown if "VFQ Story" in m["name"])), ["a-refaire", "anime"])
        self.assertEqual({k for _, name, body in self.radarr.writes if name == "movie/editor" for k in body},
                         {"movieIds", "tags", "applyTags"})             # aucun autre réglage envoyé
        self.assertEqual([n for m, n, _ in self.radarr.writes if m == "POST"], ["tag"])
        self.assertIn("a-refaire", [win.tag_filter.list.item(i).data(Qt.UserRole) for i in range(win.tag_filter.list.count())])
        box = next(w for w in self.app.topLevelWidgets() if w.metaObject().className() == "QMessageBox" and w.isVisible())
        self.assertIn("2 fiche(s) n'existent plus", box.text())
        box.close()
        self.radarr.refuse = True                                       # refus expliqué, état local inchangé
        first = win.config["arr"][0]["id"]
        win.start_tags({first: {"items": {2: ecart["arr"]["file"]["slug"]}, "add": [], "remove": ["4k"]}})
        wait()
        self.radarr.refuse = False
        self.assertEqual(arr.tags(ecart), ["4k", "a-refaire"])
        box = next(w for w in self.app.topLevelWidgets() if w.metaObject().className() == "QMessageBox" and w.isVisible())
        self.assertIn("Dossier racine invalide", box.text())
        box.close()
        self.assertEqual(arr.targets([{"arr": {"ctx": None, "file": {"tags": []}}}, {"arr": None}]),
                         ({}, {"unlinked": 1, "old": 1}))
        other["titleSlug"] = "1007"
        self.radarr.api["movie"].append(gone)
        win.rule_filter.setCurrentIndex(0)

    def saved_filters(self, win):
        win.view_filter.setCurrentIndex(win.view_filter.findData("all"))
        win.rule_filter.setCurrentIndex(win.rule_filter.findData("custom_formats"))
        win.search.setText("2020")
        win.tag_filter.state = {"4k": "in", "anime": "out", "disparu": "in"}
        win.table.sortByColumn(2, Qt.DescendingOrder)
        win.refresh()
        shown = [m["name"] for m, _ in win.model.rows]
        self.assertEqual(shown, ["Ecart (2020) [VFQ].mkv"])
        win.close()
        again = MainWindow()
        again.close()                                                   # deux ouvertures de suite
        again = MainWindow()
        header = again.table.horizontalHeader()
        self.assertEqual((again.view_filter.currentData(), again.rule_filter.currentData(), again.search.text(),
                          again.tag_filter.state, header.sortIndicatorSection(), header.sortIndicatorOrder()),
                         ("all", "custom_formats", "2020", {"4k": "in", "anime": "out"}, 2, Qt.DescendingOrder))
        self.assertEqual(again.rule_filter.currentText(), win.rule_filter.currentText())
        self.assertEqual(again.tag_filter.text(), "Tags : +4k, −anime")
        self.assertEqual([m["name"] for m, _ in again.model.rows], shown)
        again.config["rules"]["builtin"]["custom_formats"]["enabled"] = False   # critère filtré, puis décoché
        again.close()
        again = MainWindow()
        self.assertIsNone(again.rule_filter.currentData())
        again.config["rules"]["builtin"]["custom_formats"]["enabled"] = True
        for w in (win, again):
            w.view_filter.setCurrentIndex(0)
            w.rule_filter.setCurrentIndex(0)
            w.search.clear()
            w.tag_filter.clear()
            w.table.sortByColumn(0, Qt.AscendingOrder)
            w.refresh()
        again.close()

    def torrent_links(self, win, path):
        urls = {Path(p).name.split(" (")[0]: arr.torrent_url(m) for p, m in win.medias.items()}
        page = "https://tracker.test/fiche?id=2&t='x'"
        self.assertEqual({k: v for k, v in urls.items() if v},      # ni la prise jamais importée, ni file://
                         {"Ecart": page, "Refait": "https://tracker.test/8"})
        self.assertIn("Voir la fiche du torrent", win.arr_html(next(m for p, m in win.medias.items() if "Refait" in p)))
        pages = {Path(p).name.split(" (")[0].split(" - ")[0]: arr.page_url(m) for p, m in win.medias.items()}
        self.assertEqual((pages["Ecart"], pages["VFQ Story"], pages["Seul.mkv"]),
                         (self.r_url + "/movie/1002", self.s_url + "/series/vfq-story", ""))
        unknown = win.arr_html(next(m for p, m in win.medias.items() if "Inconnu" in p))    # sans release non plus
        self.assertIn("Voir la fiche Radarr", unknown)
        self.assertNotIn("torrent:", unknown)
        row = next(i for i in range(win.proxy.rowCount()) if "Ecart" in win.proxy.index(i, 0).data())
        win.table.selectRow(row)
        self.assertIn("Voir la fiche sur Tracker <1>", win.detail.toPlainText())
        doc, links = win.detail.document(), []
        block = doc.begin()
        while block.isValid():
            links += [r.format.anchorHref() for r in block.textFormats() if r.format.isAnchor()]
            block = block.next()
        self.assertIn("torrent:", links)
        self.assertIn("arr:", links)

        def menu(prefix):
            i = next(i for i in range(win.proxy.rowCount()) if prefix in win.proxy.index(i, 0).data())
            index = win.proxy.index(i, 0)
            win.table.scrollTo(index)
            actions = {}

            class Menu(QMenu):
                def exec(self, *_):    # sans l'afficher : il attendrait un clic
                    actions.update({a.text(): a for a in self.actions()})
            with mock.patch("medianc.ui.QMenu", Menu):
                win.context_menu(win.table.visualRect(index).center())
            return actions
        self.assertIn("Copier le chemin", menu("Scene"))
        self.assertNotIn("Ouvrir la fiche du torrent", menu("Scene"))
        with mock.patch("medianc.ui.QDesktopServices.openUrl") as opened:
            win.detail_link(QUrl("torrent:"))
            menu("Ecart")["Ouvrir la fiche du torrent"].trigger()
            win.detail_link(QUrl("arr:"))
            menu("Ecart")["Ouvrir la fiche Radarr"].trigger()
            menu("VFQ Story")["Ouvrir la fiche Sonarr"].trigger()
        self.assertEqual([c.args[0].toString() for c in opened.call_args_list], [page] * 2 + [pages["Ecart"]] * 2 + [pages["VFQ Story"]])
        with mock.patch("medianc.ui.QApplication.clipboard") as clipboard:
            menu("Ecart")["Copier le lien du torrent"].trigger()
        clipboard().setText.assert_called_once_with(page)

    def test_end_to_end(self):
        root = Path(TMP.name, "arr")
        for f in ("Refait/Refait (2020) [VFF].mkv", "Autre/Autre (2020) [VFF].mkv", "Leger/Leger (2020) [VFF WEB+DL].mkv", "Lourd/Lourd (2020) [VFF WEB+DL].mkv",
                  "Bon/Bon (2020) [VFF HDR10].mkv", "Ecart/Ecart (2020) [VFQ].mkv", "Scene/Scene (2020) [WEB+DL].mkv",
                  "Inconnu/Inconnu (2020) [VFF].mkv", "VFQ Story/Season 1/VFQ Story - S01E01 WEB+DL GRP.mkv", "Seul/Seul.mkv"):
            make(root / f, [("fre", "default", "")])
        win = MainWindow()
        d = ArrDialog(win, [], win.arr)
        for i, (name, url) in enumerate((("Films", self.r_url), ("Séries", self.s_url))):
            if i:
                d._add()
            d.rows[i]["name"].setText(name)
            d.rows[i]["url"].setText(url)
            d.rows[i]["key"].setText("cle")
        d._test(d.rows[0])
        d.tests[0].wait()
        self.app.processEvents()
        self.assertIn("Radarr 5.1 : 5", d.rows[0]["status"].text())
        win.config["arr"] = d.instances()
        win.config["rules"]["builtin"]["arr_untracked"]["enabled"] = True
        win.config["rules"]["builtin"]["arr_no_release"]["enabled"] = True
        win.path.setText(str(root))
        win.toggle_scan()                                  # la synchronisation suit le scan

        def wait():
            end = time.time() + 60
            while win.thread and time.time() < end:
                self.app.processEvents()
                time.sleep(0.01)
            self.assertIsNone(win.thread)
        wait()

        def on(date):
            return ", téléchargée le " + arr.grab_date({"grabbed": date}) + ")"

        def found(prefix):
            return [(i[0], i[2]) for p, iss in win.issues.items() if Path(p).name.startswith(prefix) for i in iss]
        self.assertEqual(found("Bon"), [])
        self.assertEqual(found("Leger"), [])                # même nom, même release : seul le profil change
        self.assertEqual(found("Lourd"), [
            ("custom_formats", "Manquant dans le nom : HDR10 (release : Lourd.2020.VFF.HDR10" + on("2024-01-01T00:00:00Z")),
            ("custom_formats", "En trop dans le nom : WEB/DL (release : Lourd.2020.VFF.HDR10" + on("2024-01-01T00:00:00Z"))])
        self.assertEqual(found("Refait"), [
            ("custom_formats", "Manquant dans le nom : HDR10 (release probable : Refait.2020.VFF.HDR10" + on("2024-01-01T00:00:00Z"))])
        self.assertEqual([i[0] for i in found("Autre")], ["arr_no_release"])     # autre qualité : autre fichier
        light = win.arr_html(next(m for p, m in win.medias.items() if "Leger" in p))
        self.assertIn("Profil de qualité : Léger", light)
        self.assertIn("non appliqués par ce profil : HDR10, WEB/DL", light)
        self.assertEqual(found("Ecart"), [
            ("custom_formats", "Manquant dans le nom : VFF, HDR10 (release : Ecart.2020.VFF.HDR10-GRP" + on("2024-03-01T00:00:00Z")),
            ("custom_formats", "En trop dans le nom : VFQ (release : Ecart.2020.VFF.HDR10-GRP" + on("2024-03-01T00:00:00Z"))])
        self.assertEqual(found("Scene"), [("custom_formats", "Manquant dans le nom : VFF (release : Scene.2020.VFF.WEB-DL)")])
        self.assertEqual([i[0] for i in found("Inconnu")], ["arr_no_release"])
        self.assertEqual([i[0] for i in found("Seul")], ["arr_untracked"])
        self.assertEqual(found("VFQ Story"), [
            ("custom_formats", "Manquant dans le nom : VFF (release : VFQ.Story.S01.VFF.HDR10.WEB-DL" + on("2024-01-01T00:00:00Z"))])
        path = next(p for p in win.medias if "Ecart" in p)
        shown = {win.proxy.index(r, 0).data(): win.proxy.index(r, win.model.TAGS).data()
                 for r in range(win.proxy.rowCount())}
        self.assertEqual(shown["Ecart (2020) [VFQ].mkv"], "4k, enfants")
        self.assertEqual(shown["VFQ Story - S01E01 WEB+DL GRP.mkv"], "anime")
        self.assertEqual((shown["Scene (2020) [WEB+DL].mkv"], shown["Seul.mkv"]), ("", ""))
        self.assertFalse(win.table.isColumnHidden(win.model.TAGS))
        def click(tag, times=1):
            items = {win.tag_filter.list.item(i).data(Qt.UserRole): win.tag_filter.list.item(i)
                     for i in range(win.tag_filter.list.count())}
            for _ in range(times):
                win.tag_filter.list.itemClicked.emit(items[tag])
            return {win.proxy.index(r, 0).data().split(" (")[0].split(" - ")[0] for r in range(win.proxy.rowCount())}
        everything = {"Autre", "Refait", "Ecart", "Inconnu", "Lourd", "Scene", "Seul.mkv", "VFQ Story"}
        self.assertFalse(win.tag_filter.isHidden())
        self.assertEqual(click("4k"), {"Ecart"})                       # inclure
        self.assertEqual(click("anime"), {"Ecart", "VFQ Story"})       # l'un ou l'autre
        self.assertEqual(click("enfants", 2), {"VFQ Story"})           # l'exclusion l'emporte
        self.assertEqual(win.tag_filter.text(), "Tags : +4k, +anime, −enfants")
        if os.environ.get("SHOT_ARR"):
            win.show()
            win.tag_filter.menu().popup(win.tag_filter.mapToGlobal(win.tag_filter.rect().bottomLeft()))
            self.app.processEvents()
            win.grab().save(os.environ["SHOT_ARR"].replace(".png", "-bar.png"))
            win.tag_filter.menu().grab().save(os.environ["SHOT_ARR"].replace(".png", "-tags.png"))
            win.tag_filter.menu().close()
        win.reevaluate()                                               # le filtre survit au recalcul
        self.assertEqual(win.proxy.rowCount(), 1)
        win.tag_filter.clear()
        self.assertEqual(click("4k", 2), everything - {"Ecart"})       # exclure
        self.assertEqual(click("4k"), everything)                      # neutre
        self.assertEqual(click(""), {"Autre", "Refait", "Inconnu", "Lourd", "Scene", "Seul.mkv"})  # sans tag
        win.tag_filter.set_tags(["autre"])
        win.tag_filter.set_tags([])
        self.assertEqual(win.tag_filter.state, {})                     # tag disparu : filtre oublié
        win.reevaluate()
        html = win.arr_html(win.medias[path])
        self.assertIn("✓ HDR10 : (?&lt;=\\.)HDR10?\\b", html)
        self.assertIn("✗ VFQ", html)
        self.assertIn("(en trop, score -50)", html)
        self.assertIn("Téléchargée le " + arr.grab_date({"grabbed": "2024-03-01T00:00:00Z"}), html)
        self.assertNotIn("Téléchargée le", win.arr_html(next(m for p, m in win.medias.items() if "Scene" in p)))
        if os.environ.get("SHOT_ARR"):
            win.show()
            win.table.selectRow(next(i for i in range(win.proxy.rowCount()) if "Ecart" in win.proxy.index(i, 0).data()))
            self.app.processEvents()
            win.grab().save(os.environ["SHOT_ARR"])
            d2 = ArrDialog(win, win.config["arr"], win.arr)
            d2.show()
            d2.findChild(type(d2.layout().itemAt(0).widget())).setCurrentIndex(1)
            self.app.processEvents()
            d2.grab().save(os.environ["SHOT_ARR"].replace(".png", "-cf.png"))
            d2.close()

        self.torrent_links(win, path)
        self.saved_filters(win)
        self.edit_tags(win, wait)

        # Renommer ici garde le lien avec Radarr et règle l'écart.
        e = EditDialog(win, win.medias[path], win.issues[path], True)
        e.name.setText("Ecart (2020) [VFF HDR10]")
        win.start_fix(e.jobs(), TOOLS, True, True)
        wait()
        self.assertEqual(win.last_fix["ok"], 1)
        self.assertEqual(found("Ecart"), [])

        # Resynchronisation : /parse n'est pas rappelé tant que les custom formats sont identiques.
        self.radarr.calls.clear()
        win.start_sync()
        wait()
        self.assertNotIn("/api/v3/parse", self.radarr.calls)
        again = MainWindow()                               # tout est conservé, serveur non sollicité
        self.assertEqual({p: i for p, i in again.issues.items() if "Scene" in p},
                         {p: i for p, i in win.issues.items() if "Scene" in p})
        # Serveur en panne : les données précédentes restent.
        win.config["arr"][0]["key"] = "faux"
        win.start_sync()
        wait()
        self.assertTrue(found("Scene"))
        for w in self.app.topLevelWidgets():
            if w.metaObject().className() == "QMessageBox":
                w.close()


if __name__ == "__main__":
    unittest.main()
