"""Lecture d'un fichier média -> dictionnaire simple (sérialisable en JSON)."""
import json
import os
import shutil
import subprocess
from pathlib import Path

MEDIA_EXTS = {
    ".mkv", ".mp4", ".m4v", ".avi", ".mov", ".wmv", ".ts", ".m2ts", ".mts",
    ".webm", ".mpg", ".mpeg", ".flv", ".vob", ".ogm", ".divx", ".3gp", ".asf",
}
MATROSKA_EXTS = {".mkv", ".webm"}

# disposition ffprobe -> libellé affiché
FLAGS = {
    "default": "défaut",
    "forced": "forcé",
    "hearing_impaired": "malentendants",
    "visual_impaired": "malvoyants",
    "original": "original",
    "comment": "commentaire",
    "dub": "doublage",
    "descriptions": "descriptions",
    "captions": "captions",
}

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_tool(name):
    found = shutil.which(name)
    if found:
        return found
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if base:
            for sub in ("MKVToolNix", "ffmpeg/bin"):
                exe = Path(base, sub, name + ".exe")
                if exe.is_file():
                    return str(exe)
    return None


def _run_json(cmd):
    p = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL,
                       timeout=180, creationflags=_NO_WINDOW)
    try:
        data = json.loads(p.stdout.decode("utf-8", "replace") or "{}")
    except ValueError:
        data = {}
    return p.returncode, data, p.stderr.decode("utf-8", "replace").strip()


def _num(value, cast=float):
    try:
        return cast(value)
    except (TypeError, ValueError):
        return 0


def _bitrate(stream, tags):
    """Débit en bit/s, 0 si inconnu. Selon le codec, un MKV ne l'indique que dans les statistiques de mkvmerge."""
    stats = next((v for k, v in tags.items() if k == "bps" or k.startswith("bps-")), 0)
    return _num(stream.get("bit_rate"), int) or _num(stats, int)


def video_scan(stream, path, ffprobe):
    """"progressive", "interlaced", ou "" si inconnu, d'après ce que le fichier déclare (l'image n'est pas examinée)."""
    order = stream.get("field_order", "unknown")
    if order != "unknown":
        return "progressive" if order == "progressive" else "interlaced"
    # Rarement indiqué pour le HEVC : la première image décodée le dit.
    try:
        _, data, _ = _run_json([ffprobe, "-v", "error", "-print_format", "json", "-select_streams", str(stream["index"]),
                                "-read_intervals", "%+#1", "-show_entries", "frame=interlaced_frame", path])
    except (subprocess.TimeoutExpired, OSError):
        return ""
    flag = next((f["interlaced_frame"] for f in data.get("frames", []) if "interlaced_frame" in f), None)
    return "" if flag is None else "interlaced" if flag else "progressive"


def subtitle_lines(stream, count=None):
    """Nombre de répliques, None si inconnu. mkvmerge l'enregistre dans ses statistiques, comme le débit."""
    tags = {k.lower(): v for k, v in stream.get("tags", {}).items()}
    stats = next((v for k, v in tags.items() if k == "number_of_frames" or k.startswith("number_of_frames-")), 0)
    n = _num(count, int) or _num(stream.get("nb_frames"), int) or _num(stats, int)
    if stream.get("codec_name") in ("hdmv_pgs_subtitle", "mov_text"):
        n = (n + 1) // 2    # chaque réplique y est suivie d'un effacement
    return n or None


def read_lines(path, ffprobe, count=False, stopped=lambda: False):
    """Nombre de lignes de chaque sous-titre, sans relire le reste. count : parcourt tout le fichier pour les compter.
    None si interrompu ou illisible."""
    cmd = [ffprobe, "-v", "error", "-print_format", "json", "-show_streams", "-select_streams", "s"]
    try:
        p = subprocess.Popen(cmd + ["-count_packets"] * count + [path], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, creationflags=_NO_WINDOW)
    except OSError:
        return None
    while True:
        try:
            out, _ = p.communicate(timeout=0.2)
            break
        except subprocess.TimeoutExpired:
            if stopped():
                p.kill()
                p.communicate()
                return None
    try:
        streams = json.loads(out.decode("utf-8", "replace") or "{}").get("streams", [])
    except ValueError:
        return None
    return [subtitle_lines(s, s.get("nb_read_packets")) for s in streams]


def probe(path, size, ffprobe, mkvmerge=None):
    p = Path(path)
    media = {
        "path": str(p), "name": p.name, "folder": str(p.parent),
        "ext": p.suffix.lower(), "size": size, "duration": 0,
        "container": "", "error": "", "tracks": [],
    }
    try:
        code, data, err = _run_json([
            ffprobe, "-v", "error", "-print_format", "json",
            "-show_format", "-show_streams", str(p)])
    except subprocess.TimeoutExpired:
        media["error"] = "Délai de lecture dépassé"
        return media
    except OSError as e:
        media["error"] = f"ffprobe : {e}"
        return media
    if code != 0 or not data.get("streams"):
        media["error"] = err.splitlines()[-1] if err else "Aucune piste lisible"
        return media

    fmt = data.get("format", {})
    media["duration"] = _num(fmt.get("duration"))
    media["container"] = fmt.get("format_name", "")
    matroska = "matroska" in media["container"]

    counts = {}
    for s in data["streams"]:
        kind = s.get("codec_type")
        disp = s.get("disposition", {})
        if kind not in ("video", "audio", "subtitle") or disp.get("attached_pic"):
            continue
        counts[kind] = counts.get(kind, 0) + 1
        tags = {k.lower(): v for k, v in s.get("tags", {}).items()}
        flags = [f for f in FLAGS if disp.get(f)]
        if matroska and "dub" in flags:
            # ffmpeg le déduit d'un FlagOriginal=0 explicite : ce n'est pas un vrai flag.
            flags.remove("dub")
        media["tracks"].append({
            "type": kind, "n": counts[kind],
            "codec": s.get("codec_name", "") or "inconnu",
            "lang": tags.get("language", ""),
            "title": tags.get("title", ""),
            "flags": flags,
            "channels": _num(s.get("channels"), int),
            "bitrate": _bitrate(s, tags) if kind == "audio" else 0,
            **({"lines": subtitle_lines(s)} if kind == "subtitle" else {}),
            **({"scan": video_scan(s, str(p), ffprobe)} if kind == "video" else {}),
            "width": _num(s.get("width"), int),
            "height": _num(s.get("height"), int),
        })
    if matroska and mkvmerge:
        _add_ietf(media, mkvmerge)
    return media


def _add_ietf(media, mkvmerge):
    """ffprobe ignore la langue régionale (fr-FR / fr-CA) : mkvmerge la donne."""
    try:
        _, data, _ = _run_json([mkvmerge, "-J", media["path"]])
    except (subprocess.TimeoutExpired, OSError):
        return
    for ours, theirs in (("audio", "audio"), ("subtitle", "subtitles")):
        a = [t for t in media["tracks"] if t["type"] == ours]
        b = [t for t in data.get("tracks", []) if t.get("type") == theirs]
        if len(a) != len(b):
            continue
        for t, m in zip(a, b):
            ietf = m.get("properties", {}).get("language_ietf")
            if ietf and ietf != "und":
                t["lang"] = ietf
