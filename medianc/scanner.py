"""Parcours du dossier et lecture parallèle des médias nouveaux ou modifiés."""
import os
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from PySide6.QtCore import QThread, Signal

from .library import MODIFIED, NEW, Library, normalize
from .probe import MEDIA_EXTS, probe

WORKERS = 6


def list_media(root, recursive, stopped, errors):
    """[(chemin, taille, mtime_ns)] ; errors reçoit {chemin: message}."""
    if os.path.isfile(root):
        st = os.stat(root)
        return [(root, st.st_size, st.st_mtime_ns)]
    found, stack = [], [root]
    while stack and not stopped():
        folder = stack.pop()
        try:
            with os.scandir(folder) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if recursive and e.name not in ("$RECYCLE.BIN", "System Volume Information"):
                                stack.append(e.path)
                        elif os.path.splitext(e.name)[1].lower() in MEDIA_EXTS and e.is_file():
                            st = e.stat()
                            found.append((e.path, st.st_size, st.st_mtime_ns))
                    except OSError as ex:
                        errors[e.path] = ex.strerror or str(ex)
        except OSError as ex:
            errors[folder] = ex.strerror or str(ex)
    return sorted(found, key=lambda f: f[0].casefold())


class ScanThread(QThread):
    batch = Signal(list, int, int)  # médias, faits, total
    done = Signal(dict)             # stopped, errors, fatal, new, modified, removed

    def __init__(self, roots, reread, ffprobe, mkvmerge, db_path, parent=None):
        """roots : [(dossier, sous-dossiers)]"""
        super().__init__(parent)
        self.args = ([(normalize(r), sub) for r, sub in roots], reread, ffprobe, mkvmerge, db_path)

    def run(self):
        result = {"errors": {}, "fatal": "", "new": 0, "modified": 0, "removed": []}
        try:
            self._scan(result)
        except Exception as e:  # remonté à l'interface plutôt que perdu dans le thread
            result["fatal"] = f"{type(e).__name__} : {e}"
        result["stopped"] = self.isInterruptionRequested()
        self.done.emit(result)

    def _scan(self, result):
        roots, reread, ffprobe, mkvmerge, db_path = self.args
        stopped = self.isInterruptionRequested
        files = {}      # sans doublon si deux dossiers se recouvrent
        for root, recursive in roots:
            files.update((f[0], f) for f in list_media(root, recursive, stopped, result["errors"]))
        files = list(files.values())
        if stopped():
            return
        # Un dossier inaccessible n'empêche pas de scanner les autres ; prune() garde ce qu'on en connaît.
        if all(root in result["errors"] for root, _ in roots):
            raise OSError("\n".join(f"{root} : {result['errors'][root]}" for root, _ in roots))
        total, done, out, last = len(files), 0, [], time.monotonic()
        self.batch.emit([], 0, total)
        lib = Library(db_path, "mkvmerge" if mkvmerge else "ffprobe")
        pool = ThreadPoolExecutor(WORKERS)

        def add(media, status, mtime):
            nonlocal out, done, last
            result["new"] += status == NEW
            result["modified"] += status == MODIFIED
            out.append({**media, "status": status, "mtime": mtime})
            done += 1
            if time.monotonic() - last > 0.25:
                self.batch.emit(out, done, total)
                lib.commit()
                out, last = [], time.monotonic()

        try:
            for root in roots:
                lib.begin(*root)
            pending, todo, exhausted = {}, iter(files), False
            while not stopped():
                while not exhausted and len(pending) < WORKERS * 2 and not stopped():
                    f = next(todo, None)
                    if f is None:
                        exhausted = True
                        break
                    media, status = lib.lookup(*f)
                    if media and not reread:
                        if status == NEW:   # connu sous un autre chemin
                            lib.put(*f, status, media)
                        add(media, status, f[2])
                    else:
                        pending[pool.submit(probe, f[0], f[1], ffprobe, mkvmerge)] = (f, status)
                if not pending:
                    break
                ready, _ = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
                for fut in ready:
                    f, status = pending.pop(fut)
                    media = fut.result()
                    lib.put(*f, status, media)
                    add(media, status, f[2])
            self.batch.emit(out, done, total)
            if not stopped():
                seen = {f[0] for f in files}
                for root in roots:
                    result["removed"] += lib.prune(*root, seen, result["errors"])
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
            lib.close()
