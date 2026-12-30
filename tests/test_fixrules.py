"""Règles de correction : moteur, puis fenêtres sur de vrais MKV."""
import copy
import os
import subprocess
import time
import unittest
from unittest import mock

from test_fix import TOOLS, Fix as _Fix
from test_app import make
from medianc import fixer, fixrules, rules
from medianc.fixdialogs import BatchFixDialog, EditDialog
from medianc.ruledialog import ActionRow, FixRuleDialog, FixRulesDialog
from medianc.ui import MainWindow, load_config, make_app
from PySide6.QtCore import Qt


def track(kind, n, lang="fre", title="", flags=(), **more):
    return {"type": kind, "n": n, "codec": "subrip" if kind == "subtitle" else "eac3", "lang": lang, "title": title,
            "flags": list(flags), "channels": 6, **more}


def rule(scope, conditions, *actions, match="all", rid="r"):
    return {"id": rid, "label": rid, "enabled": True, "scope": scope, "match": match,
            "conditions": [dict(zip(("field", "op", "value"), c)) for c in conditions],
            "actions": [{"do": d, "value": v} for d, v in actions]}


class Engine(unittest.TestCase):
    def test_examples(self):
        ex = {r["id"][8:]: r for r in fixrules.examples()}
        self.assertFalse([fixrules.problem(r) for r in ex.values() if fixrules.problem(r)])
        self.assertFalse(any(r["enabled"] for r in ex.values()))
        tracks = [track("audio", 1, title="VFF"), track("audio", 2, title="VFQ 5.1"), track("audio", 3, "eng"),
                  track("subtitle", 1, title="Forcé", lines=40), track("subtitle", 2, title="Non forcé", lines=900),
                  track("subtitle", 3, "eng", "", lines=1000), track("subtitle", 4, "eng", "English SDH", lines=1200),
                  track("subtitle", 5, "ger", "Kurz", lines=20)]
        target, removed, hits = fixrules.apply(tracks, list(ex.values()))
        self.assertEqual(removed, set())
        got = {k: (v["lang"], v["title"], v["flags"]) for k, v in target.items()}
        self.assertEqual(got, {
            ("audio", 1): ("fr-FR", "VFF", []), ("audio", 2): ("fr-CA", "VFQ 5.1", []), ("audio", 3): ("eng", "Anglais", []),
            ("subtitle", 1): ("fre", "Forcé", ["forced"]), ("subtitle", 2): ("fre", "Non forcé", []),
            ("subtitle", 3): ("eng", "Anglais", []), ("subtitle", 4): ("eng", "English SDH", ["hearing_impaired"]),
            ("subtitle", 5): ("ger", "Kurz", [])})
        self.assertEqual(hits["exemple-force-titre"], 1)
        self.assertEqual(hits["exemple-force-lignes"], 0)      # déjà coché par la règle précédente

    def test_lines(self):
        short = rule("subtitle", [("lines", "lt", "100"), ("same", "ge", "2")], ("flag_on", "forced"), ("title", "Forcé {lignes}"))
        subs = [track("subtitle", 1, lines=30), track("subtitle", 2, lines=800), track("subtitle", 3, "eng", lines=30),
                track("subtitle", 4, lines=None), track("subtitle", 5)]
        target, _, hits = fixrules.apply(subs, [short])
        self.assertEqual(hits, {"r": 1})        # inconnu ou seul dans sa langue : pas concerné
        self.assertEqual(target["subtitle", 1], {"lang": "fre", "title": "Forcé 30", "flags": ["forced"]})
        self.assertEqual(subs[0]["flags"], [])  # les pistes d'origine ne bougent pas
        self.assertTrue(fixrules.uses_lines([short]))
        # Mêmes champs dans les critères de scan.
        custom = {**short, "conditions": short["conditions"]}
        self.assertEqual(len(rules.check_custom(custom, {"error": "", "tracks": subs})), 1)

    def test_remove_and_order(self):
        audio = [track("audio", 1, title="VFF"), track("audio", 2, title="VFF"), track("audio", 3, "eng", "[TEAM] VO", ["default"])]
        dup = rule("audio", [("rank", "gt", "1")], ("remove", ""), rid="dup")
        lang = rule("audio", [("title", "contains", "vff")], ("lang", "fr-FR"), rid="lang")
        clean = rule("audio", [("lang", "eq", "en")], ("strip", "[team]"), rid="clean")
        first = rule("audio", [("lang", "eq", "fr")], ("only_default", ""), rid="first")
        target, removed, hits = fixrules.apply(audio, [dup, lang, clean, first])
        self.assertEqual(removed, {("audio", 2)})
        self.assertEqual(hits, {"dup": 1, "lang": 1, "clean": 1, "first": 2})
        self.assertEqual(target["audio", 1], {"lang": "fr-FR", "title": "VFF", "flags": ["default"]})
        self.assertEqual(target["audio", 3], {"lang": "eng", "title": "VO", "flags": []})
        # Tout supprimer laisse une piste audio, même en plusieurs règles.
        both = [rule("audio", [("lang", "eq", x)], ("remove", ""), rid=x) for x in ("fr", "en")]
        self.assertEqual(len(fixrules.apply(audio, both)[1]), 2)

    def test_dialogs(self):
        make_app()
        d = FixRuleDialog(None)
        d.accept()
        self.assertIn("valeur manquante", d.error.text())
        d.rows[0].value.setText("forced")
        d._add_action({"do": "lang", "value": "xyz"})
        d.accept()
        self.assertIn("xyz", d.error.text())
        d.action_rows[1].value.setText("français")
        d.accept()
        self.assertEqual(d.rule["actions"], [{"do": "flag_on", "value": "forced"}, {"do": "lang", "value": "fr"}])
        self.assertEqual(d.result(), 1)
        self.assertEqual(ActionRow({"do": "remove", "value": ""}).get(), {"do": "remove", "value": ""})
        mine = fixrules.examples()
        m = FixRulesDialog(None, mine)
        m.list.item(0).setCheckState(Qt.Checked)
        m.move_rule(1)
        self.assertEqual(mine, fixrules.examples())     # rien avant l'enregistrement
        if os.environ.get("SHOT_RULES"):
            for w, name in ((m, "liste"), (FixRuleDialog(None, mine[3]), "regle")):
                w.show(); make_app().processEvents(); w.grab().save(f"{os.environ['SHOT_RULES']}-{name}.png")
        m.accept()
        self.assertEqual([r["enabled"] for r in mine[:2]], [False, True])


@unittest.skipUnless(all(TOOLS.values()), "MKVToolNix absent")
class Windows(unittest.TestCase):
    setUp, open, wait, media, run_fix = _Fix.setUp, _Fix.open, _Fix.wait, _Fix.media, _Fix.run_fix

    def film(self, name):
        """1 audio VFF, 1 audio anglais, 2 sous-titres français de 2 et 20 lignes."""
        base, srt = self.root / "base.mkv", []
        make(base, [("fre", "default", "VFF"), ("eng", "0", "")])
        for i, n in enumerate((2, 20)):
            srt.append(self.root / f"{i}.srt")
            srt[i].write_text("".join(f"{k + 1}\n00:00:00,{k * 20:03} --> 00:00:00,{k * 20 + 9:03}\nx{k}\n\n" for k in range(n)))
        cmd = [TOOLS["mkvmerge"], "-q", "-o", str(self.root / name), str(base)]
        for s in srt:
            cmd += ["--language", "0:fre", "--default-track-flag", "0:no", str(s)]
        subprocess.run(cmd, check=True)
        for p in (base, *srt):
            p.unlink()

    def rules(self, *enabled):
        out = fixrules.examples()
        for r in out:
            r["enabled"] = r["id"][8:] in enabled
        return out

    def pump(self, d):
        end = time.time() + 30
        while d.reader and time.time() < end:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertIsNone(d.reader)

    def test_edit(self):
        self.film("A.mkv")
        self.open()
        media = self.media("A.mkv")
        self.assertEqual([t["lines"] for t in rules.tracks(media, "subtitle")], [2, 20])
        d = EditDialog(self.win, media, [], True, self.rules("vff", "force-lignes", "titre"))
        forced = 6 + d.FLAG_COLS.index("forced")
        self.assertEqual(d.table.item(0, 4).text(), "fr-FR")
        self.assertEqual([d._checked(r, forced) for r in (2, 3)], [True, False])
        self.assertIn("20 lignes", d.table.item(3, 3).text())
        self.assertIn("(1 piste)", d.rule_list.item(0).text())
        # Une saisie à la main survit au recalcul des règles ; décocher une règle annule sa proposition.
        d.table.item(1, 5).setText("VO")
        d.rule_list.item(0).setCheckState(Qt.Unchecked)
        self.assertEqual((rules.norm_lang(d.table.item(0, 4).text()), d.table.item(1, 5).text()), ("fr", "VO"))
        d.table.item(3, 5).setText("")
        d.rule_list.item(0).setCheckState(Qt.Checked)
        self.assertEqual((d.table.item(0, 4).text(), d.table.item(3, 5).text()), ("fr-FR", ""))
        if os.environ.get("SHOT_EDIT_RULES"):
            d.show(); self.app.processEvents(); d.grab().save(os.environ["SHOT_EDIT_RULES"])
        r = self.run_fix(d)
        self.assertEqual((r["ok"], r["errors"]), (1, []))
        got = [(t["lang"], t["title"], "forced" in t["flags"]) for t in self.media("A.mkv")["tracks"] if t["type"] != "video"]
        self.assertEqual(got, [("fr-FR", "VFF", False), ("en" if got[1][0] == "en" else "eng", "VO", False),
                               (got[2][0], "Français", True), (got[3][0], "", False)])
        self.assertEqual([t["lines"] for t in rules.tracks(self.media("A.mkv"), "subtitle")], [2, 20])

    def test_unknown_lines(self):
        """Ancien scan : relu à l'ouverture. Sans statistiques : compté à la demande."""
        self.film("B.mkv")
        self.film("C.mkv")
        subprocess.run([TOOLS["mkvpropedit"], str(self.root / "C.mkv"), "--tags", "all:"], check=True, capture_output=True)
        self.open()
        for m in self.win.medias.values():
            for t in rules.tracks(m, "subtitle"):
                t.pop("lines")
        old = copy.deepcopy(self.win.medias)
        d = EditDialog(self.win, self.media("B.mkv"), [], True, self.rules("force-lignes"))
        self.assertFalse(d.ok.isEnabled())
        self.pump(d)
        self.assertTrue(d.ok.isEnabled())
        self.assertTrue(d.count_btn.isHidden())
        d = EditDialog(self.win, self.media("C.mkv"), [], True, self.rules("force-lignes"))
        self.pump(d)
        self.assertFalse(d.ok.isEnabled() or d.count_btn.isHidden())
        d.count_btn.click()
        self.pump(d)
        self.assertEqual([t["lines"] for t in rules.tracks(self.media("C.mkv"), "subtitle")], [2, 20])
        self.assertTrue(d.ok.isEnabled())
        b = BatchFixDialog(self.win, list(old.values()), "", True, self.rules("force-lignes"))
        self.assertFalse(b.ok.isEnabled())
        self.pump(b)
        self.assertEqual([m["name"] for m, _ in b.jobs()], ["B.mkv"])
        self.assertIn("inconnu pour 1 fichier", b.message.text())
        # Fermer pendant une lecture ne laisse rien tourner.
        d.read_lines([self.media("C.mkv")], count=True)
        d.reject()
        self.assertIsNone(d.reader)

    def test_batch_remove(self):
        self.film("D.mkv")
        self.open()
        mine = [rule("audio", [("lang", "ne", "fr")], ("remove", ""))]
        d = BatchFixDialog(self.win, [self.media("D.mkv")], "", True, mine)
        self.assertFalse(d.backup.isHidden())
        self.assertIn("réécrit", d.message.text())
        if os.environ.get("SHOT_BATCH_RULES"):
            d.show(); self.app.processEvents(); d.grab().save(os.environ["SHOT_BATCH_RULES"])
        r = self.run_fix(d)
        self.assertEqual((r["ok"], r["errors"]), (1, []))
        self.assertEqual(len(rules.tracks(self.media("D.mkv"), "audio")), 1)
        self.assertTrue((self.root / "D.mkv.bak").exists())

    def test_remembered(self):
        """Règles et options cochées une fois : déjà cochées à la correction suivante."""
        for n in ("F.mkv", "G.mkv"):
            make(self.root / n, [("und", "default", "")])
        self.open()
        medias, mine, saved = list(self.win.medias.values()), self.rules(), {}
        d = BatchFixDialog(self.win, medias, "x", True, mine, saved)
        self.assertEqual(d.all_btn.text(), "Tout cocher")
        d.all_btn.click()
        self.assertEqual(d.all_btn.text(), "Tout décocher")
        d.rule_list.item(1).setCheckState(Qt.Unchecked)
        d.opts["audio_lang"][0].setChecked(True)
        d.opts["audio_lang"][1].setText("fr")
        d.reject()
        self.assertEqual(saved, {})
        d.update_preview()
        d.timer.stop()
        d.accept()
        self.win.config["fix_rules"], self.win.config["batch"] = mine, saved
        self.win.save_config()
        config = load_config(self.win.config_path)
        self.win.config_path.unlink()
        self.assertEqual([r["enabled"] for r in config["fix_rules"]], [True, False] + [True] * 5)
        d = BatchFixDialog(self.win, medias, "y", True, config["fix_rules"], config["batch"])
        self.assertEqual((d.values()["audio_lang"], d.values()["name_texts"], d.values()["convert"]), ("fr", "y", ""))
        self.assertEqual(len(d.jobs()), 2)
        self.assertTrue(d.ok.isEnabled())
        e = EditDialog(self.win, medias[0], [], True, config["fix_rules"])
        self.assertEqual(len(e.checked_rules()), 6)

    def test_config(self):
        make(self.root / "E.mkv", [("fre", "default", "VFF")])
        self.open()
        path = self.win.config_path
        saved = path.read_text("utf-8") if path.exists() else None
        try:
            self.assertEqual(load_config(path.with_name("absent.json"))["fix_rules"], fixrules.examples())
            self.win.config["fix_rules"][:] = self.rules("vff")[:1]
            self.win.table.selectRow(0) if self.win.model.rowCount() else self.win.view_filter.setCurrentIndex(3)
            self.win.table.selectRow(0)
            shown = []
            with mock.patch.object(EditDialog, "exec", lambda d: shown.append(d.table.item(0, 4).text()) or 0):
                self.win.fix_selection()
            self.assertEqual(shown, ["fr-FR"])
            self.assertEqual(load_config(path)["fix_rules"], self.rules("vff")[:1])
        finally:
            path.unlink(missing_ok=True) if saved is None else path.write_text(saved, "utf-8")


del _Fix

if __name__ == "__main__":
    unittest.main()
