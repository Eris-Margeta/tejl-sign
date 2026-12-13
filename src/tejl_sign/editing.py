"""Basic in-place text editing of unsigned PDFs, reusing the fonts already in the document.

PDFs from Word, Chrome, LibreOffice and similar embed *subsets* of their fonts (only the glyphs
the document uses) with no usable Unicode table, so a normal "insert text with this font"
fails. Instead we read each font's /ToUnicode map (glyph code -> character), turn the new text
back into glyph codes and write them with the very same font object. Every character that
already appears anywhere in the document in that font can be typed. If the new text needs a
character the subset never contained, the span is written in a similar system font instead and
the result says so.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .core import SignError, signature_summary

SUPP = "/System/Library/Fonts/Supplemental/"
FALLBACK_FONTS = {
    (False, False): SUPP + "Arial.ttf",
    (False, True): SUPP + "Arial Bold.ttf",
    (True, False): SUPP + "Times New Roman.ttf",
    (True, True): SUPP + "Times New Roman Bold.ttf",
}


@dataclass
class Span:
    page: int
    index: int
    text: str
    font: str
    size: float
    color: int
    flags: int
    bbox: tuple[float, float, float, float]  # top-left page coordinates, points
    origin: tuple[float, float]
    horizontal: bool


def list_spans(pdf_path: Path, page_index: int) -> list[Span]:
    import pymupdf as fitz

    with fitz.open(pdf_path) as doc:
        page = doc[page_index]
        out = []
        for b in page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE)["blocks"]:
            for line in b.get("lines", []):
                horizontal = abs(line["dir"][0] - 1) < 1e-3 and abs(line["dir"][1]) < 1e-3
                for s in line["spans"]:
                    if not s["text"].strip():
                        continue
                    out.append(Span(page_index, len(out), s["text"], s["font"], s["size"], s["color"],
                                    s["flags"], tuple(s["bbox"]), tuple(s["origin"]), horizontal))
        return out


# ---------- fonts ----------

_HEX = re.compile(r"<([0-9A-Fa-f]+)>")


def _utf16(hexstr: str) -> str:
    try:
        return bytes.fromhex(hexstr).decode("utf-16-be")
    except (ValueError, UnicodeDecodeError):
        return ""


def parse_tounicode(cmap: str) -> tuple[dict[str, tuple[int, int]], int]:
    """char -> (code, code_bytes) from a ToUnicode CMap; also returns the code length in bytes."""
    rev: dict[str, tuple[int, int]] = {}
    nbytes = 1
    for sec in re.findall(r"beginbfchar(.*?)endbfchar", cmap, re.S):
        pairs = _HEX.findall(sec)
        for src, dst in zip(pairs[::2], pairs[1::2], strict=False):
            ch = _utf16(dst)
            nbytes = max(nbytes, len(src) // 2)
            if len(ch) == 1:
                rev.setdefault(ch, (int(src, 16), len(src) // 2))
    for sec in re.findall(r"beginbfrange(.*?)endbfrange", cmap, re.S):
        for m in re.finditer(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(<[0-9A-Fa-f]+>|\[[^\]]*\])", sec):
            lo, hi, dst = int(m.group(1), 16), int(m.group(2), 16), m.group(3)
            width = len(m.group(1)) // 2
            nbytes = max(nbytes, width)
            if dst.startswith("["):
                for k, d in enumerate(_HEX.findall(dst)):
                    ch = _utf16(d)
                    if len(ch) == 1 and lo + k <= hi:
                        rev.setdefault(ch, (lo + k, width))
            else:
                base = _utf16(dst[1:-1])
                if len(base) != 1:
                    continue
                for k in range(hi - lo + 1):
                    rev.setdefault(chr(ord(base) + k), (lo + k, width))
    return rev, nbytes


def _strip_subset(name: str) -> str:
    return name.split("+", 1)[1] if re.match(r"^[A-Z]{6}\+", name) else name


def _page_fonts(doc, page) -> list[dict]:
    """Fonts used on the page: xref, base name, and a char->code map when one can be built."""
    out = []
    seen = set()
    for xref, _ext, ftype, basefont, _refname, encoding, *_ in page.get_fonts(full=True):
        if xref in seen:  # the same font object listed under several resource names
            continue
        seen.add(xref)
        info = {"xref": xref, "basefont": basefont, "name": _strip_subset(basefont), "type": ftype,
                "encoding": encoding, "map": None, "nbytes": 1}
        kind, val = doc.xref_get_key(xref, "ToUnicode")
        if kind == "xref":
            try:
                cmap = doc.xref_stream(int(val.split()[0])).decode("latin-1")
                info["map"], info["nbytes"] = parse_tounicode(cmap)
            except Exception:
                pass
        if info["map"] is not None and ftype == "Type0" and encoding not in ("Identity-H", ""):
            info["map"] = None  # vertical / custom CMaps: not supported, fall back
        if info["map"] is not None and ftype == "Type0":
            info["nbytes"] = 2
        out.append(info)
    return out


def _match_font(fonts: list[dict], span_font: str) -> dict | None:
    for f in fonts:
        if f["name"] == span_font or f["basefont"] == span_font:
            return f
    # PyMuPDF truncates long font names in span info
    cands = [f for f in fonts if f["name"].startswith(span_font) or span_font.startswith(f["name"])]
    return cands[0] if len(cands) == 1 else None


def font_coverage(pdf_path: Path, span: Span, text: str) -> dict:
    """Can `text` be written with the span's own embedded font? Lists the missing characters."""
    import pymupdf as fitz

    with fitz.open(pdf_path) as doc:
        page = doc[span.page]
        f = _match_font(_page_fonts(doc, page), span.font)
        if f is None or f["map"] is None:
            return {"font": span.font, "usable": False, "missing": sorted(set(text) - {" "}),
                    "reason": "the document's font has no character map"}
        missing = sorted({c for c in text if c not in f["map"]})
        return {"font": f["name"], "usable": not missing, "missing": missing, "reason": ""}


# ---------- editing ----------

def _pdf_point(page, x: float, y: float) -> tuple[float, float]:
    import pymupdf as fitz

    p = fitz.Point(x, y) * ~page.transformation_matrix
    return p.x, p.y


def _add_font_resource(doc, page, font_xref: int) -> str:
    """Make the existing font object available on the page under a fresh resource name."""
    page.clean_contents(sanitize=False)  # gives the page its own, uninherited /Resources
    name = f"TejlE{font_xref}"
    kind, val = doc.xref_get_key(page.xref, "Resources")
    if kind == "xref":
        res_xref = int(val.split()[0])
        fkind, fval = doc.xref_get_key(res_xref, "Font")
        if fkind == "xref":
            doc.xref_set_key(int(fval.split()[0]), name, f"{font_xref} 0 R")
        elif fkind == "dict":
            doc.xref_set_key(res_xref, f"Font/{name}", f"{font_xref} 0 R")
        else:
            doc.xref_set_key(res_xref, "Font", f"<</{name} {font_xref} 0 R>>")
    else:
        fkind, fval = doc.xref_get_key(page.xref, "Resources/Font")
        if fkind == "xref":
            doc.xref_set_key(int(fval.split()[0]), name, f"{font_xref} 0 R")
        elif fkind == "dict":
            doc.xref_set_key(page.xref, f"Resources/Font/{name}", f"{font_xref} 0 R")
        else:
            doc.xref_set_key(page.xref, "Resources/Font", f"<</{name} {font_xref} 0 R>>")
    return name


def _append_content(doc, page, content: bytes) -> None:
    page.wrap_contents()  # isolate the page's own graphics state (q ... Q)
    new = doc.get_new_xref()
    doc.update_object(new, "<<>>")
    doc.update_stream(new, content)
    xrefs = page.get_contents()
    doc.xref_set_key(page.xref, "Contents", "[" + " ".join(f"{x} 0 R" for x in [*xrefs, new]) + "]")


def _rgb(color: int) -> tuple[float, float, float]:
    return ((color >> 16) & 255) / 255, ((color >> 8) & 255) / 255, (color & 255) / 255


def replace_span(pdf_path: Path, span: Span, new_text: str) -> dict:
    """Replace one text span in place (empty text deletes it). The PDF must not be signed."""
    import pymupdf as fitz

    pdf_path = Path(pdf_path)
    if signature_summary(pdf_path)["signed"]:
        raise SignError("this PDF is signed: unlock it for editing first")
    if not span.horizontal:
        raise SignError("only horizontal text can be edited")
    new_text = new_text.replace("\n", " ")

    with fitz.open(pdf_path) as doc:
        page = doc[span.page]
        # re-find the span (the caller's copy may be stale)
        cur = [s for s in list_spans(pdf_path, span.page) if s.text == span.text and
               all(abs(a - b) < 0.5 for a, b in zip(s.bbox, span.bbox, strict=True))]
        if not cur:
            raise SignError("that text has changed on the page; reload and try again")
        fonts = _page_fonts(doc, page)
        f = _match_font(fonts, span.font)

        # 1) remove the old glyphs only (keep images and drawings, paint nothing)
        x0, y0, x1, y1 = span.bbox
        h = y1 - y0
        rect = fitz.Rect(x0 + 0.2, y0 + 0.3 * h, x1 - 0.2, y1 - 0.3 * h)
        page.add_redact_annot(rect, fill=False)
        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE,
                              text=fitz.PDF_REDACT_TEXT_REMOVE)

        used = "deleted"
        if new_text:
            ox, oy = span.origin
            r, g, b = _rgb(span.color)
            usable = f is not None and f["map"] is not None and all(c in f["map"] for c in new_text)
            if usable:
                codes = []
                for c in new_text:
                    code, _ = f["map"][c]
                    codes.append(f"{code:0{2 * f['nbytes']}X}")
                name = _add_font_resource(doc, page, f["xref"])
                px, py = _pdf_point(page, ox, oy)
                content = (f"q BT /{name} {span.size:.3f} Tf {r:.4f} {g:.4f} {b:.4f} rg "
                           f"1 0 0 1 {px:.3f} {py:.3f} Tm <{''.join(codes)}> Tj ET Q\n").encode()
                _append_content(doc, page, content)
                used = f"document font {f['name']}"
            else:
                fl = span.font.lower()
                if "sans" in fl or "arial" in fl or "helvet" in fl:
                    serif = False
                elif "serif" in fl or "times" in fl or "georgia" in fl:
                    serif = True
                else:
                    serif = bool(span.flags & 4)
                bold = bool(span.flags & 16) or any(k in fl for k in ("bold", "semib", "black", "heavy"))
                fontfile = FALLBACK_FONTS[(serif, bold)]
                page.insert_text((ox, oy), new_text, fontsize=span.size, fontname=f"TejlF{int(serif)}{int(bold)}",
                                 fontfile=fontfile, color=(r, g, b))
                missing = sorted({c for c in new_text if f is None or f["map"] is None or c not in f["map"]})
                used = f"system font {Path(fontfile).stem} (document font lacks: {''.join(missing)})"

        tmp = pdf_path.with_name(pdf_path.name + ".part")
        doc.save(tmp, garbage=3, deflate=True)
    tmp.replace(pdf_path)
    return {"file": str(pdf_path), "page": span.page + 1, "old": span.text, "new": new_text, "font": used}
