"""Export du rapport. rows = [(media, [(id, libellé, détail)])]"""
import csv
from collections import Counter
from datetime import datetime
from html import escape


def export_csv(path, rows):
    # « ; » et BOM : s'ouvre directement dans Excel en français.
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["Fichier", "Dossier", "Critère", "Détail"])
        for m, issues in rows:
            for _, label, detail in issues:
                w.writerow([m["name"], m["folder"], label, detail])


CSS = """
:root{color-scheme:light dark;--line:#8884;--dim:#888}
body{font:15px/1.5 system-ui,sans-serif;max-width:1100px;margin:2rem auto;padding:0 1rem}
h1{margin:0}.dim{color:var(--dim)}table{border-collapse:collapse;margin:1rem 0 2rem}
td,th{padding:.35rem .8rem;border-bottom:1px solid var(--line);text-align:left}
td.n{text-align:right;font-variant-numeric:tabular-nums}
section{border-top:1px solid var(--line);padding:.8rem 0;overflow-wrap:anywhere}
section h2{font-size:1rem;margin:0}ul{margin:.4rem 0;padding-left:1.2rem}
"""


def export_html(path, rows, root, scanned):
    e = escape
    per_rule = Counter(label for _, issues in rows for label in {i[1] for i in issues})
    out = [f"<!doctype html><html lang='fr'><meta charset='utf-8'><title>Médias non conformes</title>"
           f"<style>{CSS}</style><h1>Médias non conformes</h1>"
           f"<p class='dim'>{e(root)}<br>{datetime.now():%d/%m/%Y %H:%M} · "
           f"{len(rows)} fichier(s) listé(s) sur {scanned} analysé(s)</p>"
           "<table><tr><th>Critère</th><th>Fichiers</th></tr>"]
    out += [f"<tr><td>{e(k)}</td><td class='n'>{n}</td></tr>" for k, n in per_rule.most_common()]
    out.append("</table>")
    for m, issues in rows:
        items = "".join(f"<li><b>{e(label)}</b> : {e(d)}</li>" for _, label, d in issues)
        out.append(f"<section><h2>{e(m['name'])}</h2><div class='dim'>{e(m['folder'])}</div>"
                   f"<ul>{items}</ul></section>")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "</html>")
