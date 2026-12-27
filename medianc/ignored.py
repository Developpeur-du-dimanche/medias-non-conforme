"""Problèmes ignorés : critères que l'utilisateur ne veut plus voir signalés sur un fichier donné."""
import json


class IgnoreStore:
    """chemin -> ensemble d'identifiants de critères, gardé dans ignores.json.

    Les entrées d'un fichier disparu sont conservées : un partage réseau peut être momentanément absent."""

    def __init__(self, path):
        self.path, self.data = path, {}
        try:
            self.data = {p: set(rids) for p, rids in json.loads(path.read_text("utf-8")).items()}
        except FileNotFoundError:
            pass
        except (ValueError, TypeError, AttributeError):
            path.replace(path.with_suffix(".invalide.json"))

    def split(self, path, issues):
        """(problèmes à signaler, problèmes ignorés)"""
        rids = self.data.get(path, ())
        return [i for i in issues if i[0] not in rids], [i for i in issues if i[0] in rids]

    def set(self, path, rids, on):
        kept = self.data.get(path, set()) | set(rids) if on else self.data.get(path, set()) - set(rids)
        if kept:
            self.data[path] = kept
        else:
            self.data.pop(path, None)

    def renamed(self, old, new):
        if old in self.data:
            self.data[new] = self.data.pop(old)

    def forget_rule(self, rid):
        for path in list(self.data):
            self.set(path, [rid], False)

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({p: sorted(r) for p, r in self.data.items()}, ensure_ascii=False, indent=1), "utf-8")
        tmp.replace(self.path)
