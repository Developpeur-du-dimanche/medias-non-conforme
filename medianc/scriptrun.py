"""Exécute un script de filtre dans son propre processus : {"code", "medias"} en JSON sur une ligne de l'entrée ;
sur la sortie, le numéro de ce processus puis le résultat en JSON, une ligne chacun.

Une boucle sans fin ou un plantage du script ne touche ainsi pas l'application, qui peut toujours l'arrêter.
"""
import json
import os
import sys
import threading
import traceback

FILE = "<script>"
OUTPUT_MAX = 20000      # caractères affichés par print() conservés


class _Output:
    def __init__(self):
        self.parts, self.size = [], 0

    def write(self, text):
        if self.size < OUTPUT_MAX:
            self.parts.append(text[:OUTPUT_MAX - self.size])
            if self.size + len(text) > OUTPUT_MAX:
                self.parts.append("\n… (suite non affichée)")
        self.size += len(text)
        return len(text)

    def flush(self):
        pass


def describe(error):
    """« ligne 3 : KeyError: 'x' », avec la ligne du script et non celle de la bibliothèque appelée."""
    if isinstance(error, SyntaxError) and error.filename == FILE:
        return f"ligne {error.lineno} : {error.msg}"
    lines = [f.lineno for f in traceback.extract_tb(error.__traceback__) if f.filename == FILE]
    text = f"{type(error).__name__}: {error}" if str(error) else type(error).__name__
    return f"ligne {lines[-1]} : {text}" if lines else text


def run(code, medias):
    """{"kept": rangs gardés, "errors": nombre de fichiers en erreur, "error": première erreur, "fatal": script inutilisable}"""
    result = {"kept": [], "errors": 0, "error": "", "fatal": ""}
    try:
        scope = {"__name__": "script", "medias": medias}
        exec(compile(code, FILE, "exec"), scope)
        keep = scope.get("garder")
        if not callable(keep):
            result["fatal"] = "le script doit définir une fonction garder(media)"
            return result
        for i, m in enumerate(medias):
            name = m["name"]
            try:
                if keep(m):
                    result["kept"].append(i)
            except Exception as e:
                result["errors"] += 1
                result["error"] = result["error"] or f"{describe(e)} ({name})"
    except BaseException as e:      # y compris sys.exit() dans le script
        result["fatal"] = describe(e)
    return result


def _quit_with_parent(pipe):
    pipe.read()     # ne se termine que lorsque l'application ferme le tube, ou disparaît
    os._exit(1)


def main():
    source = os.fdopen(os.dup(0), "rb")
    line = source.readline()
    if not line.endswith(b"\n"):
        os._exit(1)     # arrêté avant d'avoir tout reçu
    request = json.loads(line)
    threading.Thread(target=_quit_with_parent, args=(source,), daemon=True).start()
    # Le vrai canal de sortie est mis de côté : ce qu'écrit le script, ou un programme qu'il lance, ne doit pas s'y mêler.
    channel = os.fdopen(os.dup(1), "wb")
    null = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(null, fd)
    channel.write(b"%d\n" % os.getpid())
    channel.flush()
    out = sys.stdout = sys.stderr = _Output()
    result = run(request["code"], request["medias"])
    result["output"] = "".join(out.parts)
    channel.write(json.dumps(result).encode() + b"\n")
    channel.close()
    os._exit(0)     # sans attendre d'éventuels threads laissés par le script
