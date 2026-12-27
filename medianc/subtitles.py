"""Lecture progressive d'une piste de sous-titres : texte, ou images PGS (Blu-ray)."""
import re
import struct

from .languages import FRENCH, fold, is_known, norm_lang, resolve

TEXT_CODECS = {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text", "microdvd", "subviewer", "ttml"}
PGS = "hdmv_pgs_subtitle"


def viewable(codec):
    return codec in TEXT_CODECS or codec == PGS


def command(ffmpeg, path, n, codec, charset=None):
    fmt = ["-c:s", "copy", "-f", "sup"] if codec == PGS else ["-c:s", "srt", "-f", "srt"]
    enc = ["-sub_charenc", charset] if charset and codec != PGS else []
    return [ffmpeg, "-v", "error", "-nostdin", "-copyts", *enc, "-i", path, "-map", f"0:s:{n - 1}",
            *fmt, "-flush_packets", "1", "pipe:1"]


# Fichiers externes ajoutables : une seule piste, sans ambiguïté
EXTERNAL_EXTS = (".srt", ".ass", ".ssa", ".vtt", ".sup")
# Anciens encodages Windows selon la langue ; les autres sont en CP1252
_CHARSETS = {"CP1250": "pl cs sk hu ro hr sl sq", "CP1251": "ru uk bg sr mk", "CP1253": "el",
             "CP1254": "tr", "CP1255": "he", "CP1256": "ar fa ur", "CP1257": "et lv lt"}


def detect_charset(path, lang=""):
    """Encodage à annoncer pour un fichier texte ; None si inutile (UTF-8, BOM, PGS)."""
    if path.lower().endswith(".sup"):
        return None
    with open(path, "rb") as f:
        data = f.read()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return None
    try:
        data.decode("utf-8")
        return None
    except UnicodeDecodeError:
        base = norm_lang(lang).split("-")[0]
        return next((c for c, langs in _CHARSETS.items() if base in langs.split()), "CP1252")


def guess_from_name(name, media_stem=""):
    """'Film.fr.forced.srt' -> ('fr', ['forced'])"""
    stem = name.rpartition(".")[0]
    if media_stem and stem.lower().startswith(media_stem.lower()):
        stem = "." + stem[len(media_stem):]
    lang, flags = "", []
    for token in reversed(re.split(r"[.\s_\[\]()]+", stem)):
        t = fold(token)
        if t in ("forced", "force"):
            flags.append("forced")
        elif t in ("sdh", "cc"):
            flags.append("hearing_impaired")
        elif t:
            code = {"vff": "fr-FR", "vfq": "fr-CA"}.get(t) or resolve(token)
            # Seulement les langues courantes : « the » est aussi un code ISO.
            if is_known(code) and norm_lang(code).split("-")[0] in FRENCH:
                lang = code
            break
    return lang, flags


def clean_text(text):
    text = re.sub(r"\{\\[^}]*\}", "", text)                      # {\an8}
    text = re.sub(r"</?(?:i|b|u|s|font)\b[^>]*>", "", text, flags=re.I)
    return text.replace("\\h", " ").strip()


class SrtParser:
    """feed(octets) -> répliques complètes [{"start", "end", "text"}] (secondes)."""
    TIME = re.compile(r"(\d+):(\d\d):(\d\d)[,.](\d{3}) --> (\d+):(\d\d):(\d\d)[,.](\d{3})")

    def __init__(self):
        self.rest, self.cue, self.lines = b"", None, []

    def feed(self, data):
        *lines, self.rest = (self.rest + data).split(b"\n")
        out = []
        for raw in lines:
            line = raw.decode("utf-8", "replace").rstrip("\r")
            m = self.TIME.match(line)
            if m:
                if self.lines and self.lines[-1].strip().isdigit():
                    self.lines.pop()  # numéro de la réplique qui commence
                out += self._close()
                g = [int(x) for x in m.groups()]
                self.cue = {"start": g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000,
                            "end": g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000}
            else:
                self.lines.append(line)
        return out

    def _close(self):
        cue, text, self.cue, self.lines = self.cue, clean_text("\n".join(self.lines)), None, []
        return [{**cue, "text": text}] if cue and text else []

    def finish(self):
        return self.feed(b"\n") + self._close()


class PgsParser:
    """feed(octets) -> [{"start", "end", "objects": [(x, y, l, h, rle)], "palette"}]"""

    def __init__(self):
        self.buf = b""
        self.objects, self.palettes = {}, {}
        self.comp, self.cue = None, None

    def feed(self, data):
        self.buf += data
        out, pos = [], 0
        while len(self.buf) - pos >= 13:
            if self.buf[pos:pos + 2] != b"PG":
                raise ValueError("Flux PGS invalide")
            pts, _, kind, size = struct.unpack_from(">IIBH", self.buf, pos + 2)
            if len(self.buf) - pos < 13 + size:
                break
            try:
                out += self._segment(kind, pts / 90000, self.buf[pos + 13:pos + 13 + size])
            except (struct.error, IndexError):
                pass  # segment abîmé : on continue avec le suivant
            pos += 13 + size
        self.buf = self.buf[pos:]
        return out

    def _segment(self, kind, time, d):
        if kind == 0x16:  # composition
            state, palette, count = d[7], d[9], d[10]
            if state == 0x80:
                self.objects, self.palettes = {}, {}
            refs, p = [], 11
            for _ in range(count):
                oid, _, flags, x, y = struct.unpack_from(">HBBHH", d, p)
                refs.append((oid, x, y))
                p += 16 if flags & 0x80 else 8
            self.comp = (time, palette, refs)
        elif kind == 0x14:  # palette
            pal = self.palettes.setdefault(d[0], {})
            for i in range(2, len(d) - 4, 5):
                pal[d[i]] = tuple(d[i + 1:i + 5])
        elif kind == 0x15:  # image, éventuellement en plusieurs segments
            oid, flags = struct.unpack_from(">H", d)[0], d[3]
            if flags & 0x80:
                w, h = struct.unpack_from(">HH", d, 7)
                self.objects[oid] = (w, h, d[11:])
            elif oid in self.objects:
                w, h, rle = self.objects[oid]
                self.objects[oid] = (w, h, rle + d[4:])
        elif kind == 0x80 and self.comp:
            return self._display()
        return []

    def _display(self):
        (time, palette, refs), self.comp = self.comp, None
        objects = [(x, y, *self.objects[o]) for o, x, y in refs if o in self.objects]
        pal = dict(self.palettes.get(palette, {}))
        if self.cue and objects and objects == self.cue["objects"]:
            # Même image (fondu, point de reprise) : garder la palette la plus opaque.
            if sum(c[3] for c in pal.values()) > sum(c[3] for c in self.cue["palette"].values()):
                self.cue["palette"] = pal
            return []
        out = self._close(time)
        if objects:
            self.cue = {"start": time, "end": time, "objects": objects, "palette": pal}
        return out

    def _close(self, time):
        cue, self.cue = self.cue, None
        if not cue:
            return []
        cue["end"] = time
        return [cue]

    def finish(self):
        return self._close(self.cue["start"]) if self.cue else []


def decode_rle(rle, w, h):
    """Indices de palette, une ligne de w octets par ligne d'image."""
    rows, row, i, n = [], bytearray(), 0, len(rle)
    while i < n and len(rows) < h:
        b = rle[i]
        i += 1
        if b:
            row.append(b)
            continue
        if i >= n:
            break
        b = rle[i]
        i += 1
        if b == 0:
            rows.append(bytes(row[:w]).ljust(w, b"\0"))
            row = bytearray()
            continue
        length = b & 0x3F
        if b & 0x40:
            if i >= n:
                break
            length = length << 8 | rle[i]
            i += 1
        color = 0
        if b & 0x80:
            if i >= n:
                break
            color = rle[i]
            i += 1
        row += bytes([color]) * length
    return b"".join(rows).ljust(w * h, b"\0")


def argb(entry):
    """Palette PGS (Y, Cr, Cb, alpha), BT.709 -> 0xAARRGGBB."""
    y, cr, cb, a = entry
    y, cr, cb = 1.164 * (y - 16), cr - 128, cb - 128
    r, g, b = (max(0, min(255, round(v))) for v in
               (y + 1.793 * cr, y - 0.213 * cb - 0.533 * cr, y + 2.112 * cb))
    return a << 24 | r << 16 | g << 8 | b
