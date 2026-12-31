"""Bibliothèque SQLite : l'état connu de chaque média, conservé entre les scans."""
import json
import os
import sqlite3

NEW, MODIFIED = "nouveau", "modifié"
FORMAT = 3  # à incrémenter si le contenu produit par probe() change


def normalize(path):
    path = os.path.normpath(path)
    return path.upper() if len(path) == 2 and path[1] == ":" else path


def in_scope(path, root, recursive):
    path, root = os.path.normcase(path), os.path.normcase(root)
    if path == root:
        return True
    if not path.startswith(root.rstrip(os.sep) + os.sep):
        return False
    return recursive or os.path.dirname(path).rstrip(os.sep) == root.rstrip(os.sep)


class Library:
    def __init__(self, path, tools=""):
        self.variant = f"{FORMAT}:{tools}"
        self.db = sqlite3.connect(path)
        self.db.execute("CREATE TABLE IF NOT EXISTS media("
                        "path TEXT PRIMARY KEY, size INT, mtime INT, variant TEXT,"
                        "status TEXT, data TEXT)")
        self.db.execute("CREATE INDEX IF NOT EXISTS media_size ON media(size, mtime)")

    def _paths(self, root, recursive):
        return [p for (p,) in self.db.execute("SELECT path FROM media") if in_scope(p, root, recursive)]

    def load(self, root, recursive):
        out = []
        for path, status, mtime, data in self.db.execute("SELECT path, status, mtime, data FROM media ORDER BY path"):
            if in_scope(path, root, recursive):
                out.append({**json.loads(data), "status": status, "mtime": mtime})
        return out

    def count(self, root, recursive):
        return len(self._paths(root, recursive))

    def forget(self, root, recursive, kept):
        """Oublie les médias de ce dossier, sauf ceux d'un des dossiers kept : [(dossier, sous-dossiers)]."""
        self.db.executemany("DELETE FROM media WHERE path=?", [
            (p,) for p in self._paths(root, recursive) if not any(in_scope(p, *k) for k in kept)])

    def begin(self, root, recursive):
        """Oublie les marques nouveau/modifié du scan précédent."""
        self.db.executemany("UPDATE media SET status='' WHERE path=?",
                            [(p,) for p in self._paths(root, recursive)])

    def lookup(self, path, size, mtime):
        """(média réutilisable ou None, statut)"""
        row = self.db.execute("SELECT size, mtime, variant, data FROM media WHERE path=?", (path,)).fetchone()
        if not row:
            return self._elsewhere(path, size, mtime), NEW
        if row[:2] != (size, mtime):
            return None, MODIFIED
        media = json.loads(row[3])
        # Un fichier en erreur est retenté à chaque scan.
        return (media if row[2] == self.variant and not media["error"] else None), ""

    def _elsewhere(self, path, size, mtime):
        """Même fichier déjà lu sous un autre chemin (dossier déplacé, lecteur réseau changé) : rien à relire."""
        folder, name = os.path.split(path)
        for old, data in self.db.execute("SELECT path, data FROM media WHERE size=? AND mtime=? AND variant=?",
                                         (size, mtime, self.variant)):
            if os.path.basename(old) == name:
                media = json.loads(data)
                if not media["error"]:
                    return {**media, "path": path, "folder": folder}
        return None

    def put(self, path, size, mtime, status, media):
        self.db.execute("INSERT OR REPLACE INTO media VALUES(?,?,?,?,?,?)",
                        (path, size, mtime, self.variant, status, json.dumps(media, ensure_ascii=False)))

    def replace(self, old, new, size, mtime, media):
        """Après correction (et renommage éventuel) : garde le statut du dernier scan."""
        row = self.db.execute("SELECT status FROM media WHERE path=?", (old,)).fetchone()
        self.db.execute("DELETE FROM media WHERE path=?", (old,))
        self.put(new, size, mtime, row[0] if row else "", media)

    def moved(self, old, new, size, mtime):
        """Fichier renommé sans que son contenu change : rien à relire."""
        row = self.db.execute("SELECT variant, status, data FROM media WHERE path=?", (old,)).fetchone()
        if not row:
            return
        folder, name = os.path.split(new)
        media = {**json.loads(row[2]), "path": new, "name": name, "folder": folder,
                 "ext": os.path.splitext(name)[1].lower()}
        self.db.execute("DELETE FROM media WHERE path=?", (old,))
        self.db.execute("INSERT OR REPLACE INTO media VALUES(?,?,?,?,?,?)",
                        (new, size, mtime, row[0], row[1], json.dumps(media, ensure_ascii=False)))

    def prune(self, root, recursive, seen, unreadable):
        """Retire les fichiers disparus, sauf sous un dossier qui n'a pas pu être lu."""
        gone = [p for p in self._paths(root, recursive)
                if p not in seen and not any(in_scope(p, u, True) for u in unreadable)]
        self.db.executemany("DELETE FROM media WHERE path=?", [(p,) for p in gone])
        return gone

    def commit(self):
        self.db.commit()

    def close(self):
        self.db.commit()
        self.db.close()
