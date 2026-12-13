"""tejl-sign core: PAdES signing of final PDFs with the Croatian eOI card (Certilia).

Shared by the CLI (`tejl-sign`), the desktop app (`tejl-sign-app`) and the MCP server
(`tejl-sign-mcp`). Nothing here prints to stdout (the MCP server speaks JSON-RPC there);
progress goes through a `log` callback and failures raise `SignError`.

Design notes
  - Signing happens only on final PDFs: any later change invalidates the signature.
  - The card holds two certificates (authentication and signing). We pick the one
    whose KeyUsage contains non-repudiation (contentCommitment); that is the
    qualified signing certificate. Override with `cert_label` if needed.
  - A PIN can never be automated: qualified signatures require the signer's own act.
    The PIN comes from a `pin_provider` callback (terminal, app dialog or macOS dialog),
    is kept in memory for one batch only, and is never stored or logged.
  - signature="test" signs with a PKCS#12 file instead of the card (stamp says TEST).
"""
from __future__ import annotations

import glob
import hashlib
import subprocess
import sys
from dataclasses import asdict, dataclass, fields as dc_fields
from pathlib import Path
from collections.abc import Callable

DEFAULT_LIB = "/Applications/CertiliaMiddleware.app/Contents/pkcs11/libCertiliaPkcs11.dylib"
CA_DIR = "/Applications/CertiliaMiddleware.app/Contents/certificates"
BOX_W, BOX_H = 300, 96  # points: default seal size, readable at 100 % zoom
MIN_W, MIN_H = 240, 76  # smaller than this the seal text cannot be read
CORNER_MARGIN = 40  # points
FONT = "/System/Library/Fonts/Supplemental/Arial.ttf"  # has Croatian glyphs (č ć đ š ž)
FONT_BOLD = "/System/Library/Fonts/Supplemental/Arial Bold.ttf"
FONT_MONO = "/System/Library/Fonts/Supplemental/Courier New Bold.ttf"

SIGNATURE_KINDS = ("qualified", "test")
PLACEMENTS = ("auto", "anchor", "corner", "exact")
CORNERS = ("bottom-right", "bottom-left", "top-right", "top-left")
LANGS = ("auto", "hr", "en")

Log = Callable[[str], None]
SecretProvider = Callable[[str], "str | None"]


class SignError(Exception):
    """A user-facing failure (no card, bad settings, cancelled PIN, ...)."""


def _nolog(_: str) -> None:
    pass


# ---------- options ----------

@dataclass
class SignOptions:
    """Everything that decides how and where a PDF is signed.

    signature   "qualified" = eOI card (PIN), "test" = PKCS#12 file (p12_path)
    visible     draw the eIDAS seal; False = invisible signature (still a full PAdES signature)
    lock        lock the PDF after signing (DocMDP P=1 + FieldMDP /All); False lets another
                party add a countersignature afterwards
    placement   auto   = signer's Stamp/M.P. box, else next to "M.P.", else bottom right
                anchor = next to `anchor` text (last occurrence)
                corner = `corner` of `page`
                exact  = `page`, `x`, `y` (top-left of the box, from the page's top-left
                         corner, in points; 72 pt = 1 inch), `width` x `height`
    page        1-based page number; -1 = last page (corner / exact only)
    out_dir     output folder; empty = a `signed` folder next to each source PDF
    """

    signature: str = "qualified"
    p12_path: str = ""
    visible: bool = True
    lock: bool = True
    lang: str = "auto"
    placement: str = "auto"
    anchor: str = "M.P."
    corner: str = "bottom-right"
    page: int = -1
    x: float = 0.0
    y: float = 0.0
    width: float = BOX_W
    height: float = BOX_H
    location: str = "Rijeka"
    reason: str = ""
    cert_label: str = ""
    tsa: str = ""
    out_dir: str = ""
    lib: str = DEFAULT_LIB

    @classmethod
    def from_dict(cls, data: dict | None) -> SignOptions:
        known = {f.name: f for f in dc_fields(cls)}
        clean = {}
        for k, v in (data or {}).items():
            if k in known and v is not None:
                clean[k] = v
        opts = cls(**clean)
        opts.validate()
        return opts

    def merged(self, overrides: dict | None) -> SignOptions:
        d = asdict(self)
        d.update({k: v for k, v in (overrides or {}).items() if v is not None})
        return SignOptions.from_dict(d)

    def to_dict(self) -> dict:
        return asdict(self)

    def validate(self) -> None:
        try:
            for name in ("x", "y", "width", "height"):
                setattr(self, name, float(getattr(self, name)))
            self.page = int(self.page)
        except (TypeError, ValueError) as e:
            raise SignError(f"page, x, y, width and height must be numbers ({e})") from None
        for name in ("visible", "lock"):
            v = getattr(self, name)
            if isinstance(v, str):
                setattr(self, name, v.strip().lower() in {"1", "true", "yes", "on"})
        self.location = str(self.location or "").strip()
        if not self.location:
            raise SignError("location is required: every signature states where it was signed (e.g. Rijeka)")
        if self.signature not in SIGNATURE_KINDS:
            raise SignError(f"signature must be one of {SIGNATURE_KINDS}, got {self.signature!r}")
        if self.signature == "test" and not self.p12_path:
            raise SignError("a test signature needs a PKCS#12 file (p12_path)")
        if self.placement not in PLACEMENTS:
            raise SignError(f"placement must be one of {PLACEMENTS}, got {self.placement!r}")
        if self.corner not in CORNERS:
            raise SignError(f"corner must be one of {CORNERS}, got {self.corner!r}")
        if self.lang not in LANGS:
            raise SignError(f"lang must be one of {LANGS}, got {self.lang!r}")
        if self.page == 0:
            raise SignError("page is 1-based (use -1 for the last page)")
        if self.visible and self.placement in ("exact", "corner") and (self.width < MIN_W or self.height < MIN_H):
            raise SignError(f"the seal must be at least {MIN_W} x {MIN_H} points to stay readable "
                            f"(now {self.width:.0f} x {self.height:.0f}); default is {BOX_W} x {BOX_H}")


# ---------- language & placement ----------

_EN_WORDS = {
    "the", "and", "of", "to", "in", "for", "this", "is", "with", "under",
    "agreement", "offer", "shall", "client", "supplier", "executor",
    "signature", "between", "parties", "terms", "valid", "until",
}
_HR_WORDS = {
    "je", "se", "su", "za", "na", "od", "iz", "ili", "koji", "koje",
    "ugovor", "ponuda", "naručitelj", "izvršitelj", "članak", "potpis",
    "između", "stranke", "uvjeti", "vrijedi", "dobavljač", "datum",
}


def detect_lang(pdf_path: Path) -> str:
    """Detect whether a PDF is predominantly English ('en') or Croatian ('hr')."""
    import pymupdf as fitz

    doc = fitz.open(pdf_path)
    try:
        txt = "\n".join(page.get_text() for page in doc).lower()
    finally:
        doc.close()
    words = [w.strip(".,;:()\"'–—-/") for w in txt.split()]
    en_c = sum(1 for w in words if w in _EN_WORDS)
    hr_c = sum(1 for w in words if w in _HR_WORDS)
    # English TEJL docs still include Croatian company legal name ("obrt za proizvodnju softvera")
    # in headers/footers, so require a clear English majority (4:1) to select English.
    if en_c >= 15 and en_c >= 4 * hr_c:
        return "en"
    return "hr"


def _find_signer_stamp_box(page, signer_cn: str) -> tuple[float, float, float, float] | None:
    """Find the Stamp / M.P. box in the signer's own column on a TEJL signature page."""
    h = page.rect.height
    name_hits = [r for r in page.search_for(signer_cn) if r.y0 < h - 60]
    if not name_hits:
        return None

    stamp_hits = []
    for kw in ("Stamp", "M.P.", "Pečat"):
        stamp_hits.extend(page.search_for(kw))
    if not stamp_hits:
        return None

    # Prefer the lowest signer occurrence above the page footer (signature block)
    for nr in reversed(name_hits):
        col_stamps = [
            sr for sr in stamp_hits
            if 20 < (sr.y0 - nr.y1) < 130 and (nr.x0 - 20) <= sr.x0 <= (nr.x0 + 230)
        ]
        if not col_stamps:
            continue
        sr = col_stamps[0]
        # Look for top/bottom horizontal lines of the dashed stamp box in this column
        hlines = []
        for d in page.get_drawings():
            r = d["rect"]
            if r.width >= 150 and r.height <= 3 and r.x0 <= sr.x0 and r.x1 >= sr.x1:
                hlines.append(r)
        above = [r for r in hlines if 0 < (sr.y0 - r.y1) <= 25]
        below = [r for r in hlines if 0 < (r.y0 - sr.y1) <= 25]
        if above and below:
            top = max(above, key=lambda r: r.y1)
            bot = min(below, key=lambda r: r.y0)
            x1 = max(top.x0, bot.x0)
            x2 = min(top.x1, bot.x1)
            y1 = h - bot.y0
            # Span from the bottom of the Stamp box up to just below the signer's name line,
            # cleanly replacing the empty "Date and signature" + "Stamp" placeholder block.
            max_y2 = h - nr.y1 - 5.0
            y2 = min(max_y2, y1 + BOX_H)
            if x2 - x1 >= 150 and y2 - y1 >= 52:
                return (x1, y1, x2, y2)
        x1 = min(nr.x0, page.rect.width - BOX_W - 20)
        yb = h - sr.y1 - 10
        return (x1, yb, x1 + BOX_W, yb + BOX_H)
    return None


def _page_index(n_pages: int, page: int) -> int:
    idx = n_pages + page if page < 0 else page - 1
    if not 0 <= idx < n_pages:
        raise SignError(f"page {page} does not exist (document has {n_pages} pages)")
    return idx


def find_box(
    pdf_path: Path,
    opts: SignOptions,
    *,
    signer_cn: str | None = None,
) -> tuple[int, tuple[float, float, float, float], str]:
    """Return (page_index, (x1, y1, x2, y2) in PDF user space (origin bottom-left), how)."""
    import pymupdf as fitz

    doc = fitz.open(pdf_path)
    try:
        n = len(doc)
        if opts.placement == "exact":
            pno = _page_index(n, opts.page)
            h = doc[pno].rect.height
            x1, top = opts.x, opts.y
            return pno, (x1, h - top - opts.height, x1 + opts.width, h - top), "exact position"
        if opts.placement == "corner":
            pno = _page_index(n, opts.page)
            r = doc[pno].rect
            m, bw, bh = CORNER_MARGIN, opts.width, opts.height
            x1 = m if opts.corner.endswith("left") else r.width - m - bw
            y1 = m if opts.corner.startswith("bottom") else r.height - m - bh
            return pno, (x1, y1, x1 + bw, y1 + bh), f"{opts.corner} corner"
        if opts.placement == "auto" and signer_cn:
            for pno in range(n - 1, -1, -1):
                found = _find_signer_stamp_box(doc[pno], signer_cn)
                if found is not None:
                    x1, y1, x2, y2 = found
                    pw = doc[pno].rect.width
                    x2 = max(x2, min(x1 + MIN_W, pw - 10))
                    x1 = min(x1, x2 - MIN_W)
                    y2 = max(y2, y1 + MIN_H)
                    return pno, (x1, y1, x2, y2), "signer's Stamp / M.P. box"
        anchor = opts.anchor if opts.placement == "anchor" else "M.P."
        for pno in range(n - 1, -1, -1):
            page = doc[pno]
            hits = page.search_for(anchor) if anchor else []
            if hits:
                r = hits[-1]
                h = page.rect.height
                x1 = min(r.x1 + 4, page.rect.width - BOX_W - 20)
                # PyMuPDF y grows downwards; put the box just above the signature line
                yb = h - r.y0 + 4
                return pno, (x1, yb, x1 + BOX_W, yb + BOX_H), f"next to {anchor!r}"
        if opts.placement == "anchor":
            raise SignError(f"anchor text {anchor!r} not found in {pdf_path.name}")
        page = doc[-1]
        w = page.rect.width
        return n - 1, (w - BOX_W - CORNER_MARGIN, CORNER_MARGIN, w - CORNER_MARGIN, CORNER_MARGIN + BOX_H), "bottom right of last page (fallback)"
    finally:
        doc.close()


def render_preview(pdf_path: Path, page_index: int, box=None, *, max_px: int = 900) -> tuple[bytes, float, tuple[float, float]]:
    """PNG of one page (with the signature box drawn, if given). Returns (png, scale, page size)."""
    import pymupdf as fitz

    doc = fitz.open(pdf_path)
    try:
        page = doc[page_index]
        w, h = page.rect.width, page.rect.height
        scale = max_px / max(w, h)
        if box is not None:
            x1, y1, x2, y2 = box
            rect = fitz.Rect(x1, h - y2, x2, h - y1)
            page.draw_rect(rect, color=(0.86, 0.15, 0.15), width=1.5, dashes="[6 4] 0")
        png = page.get_pixmap(matrix=fitz.Matrix(scale, scale)).tobytes("png")
        return png, scale, (w, h)
    finally:
        doc.close()


def pdf_info(pdf_path: Path) -> dict:
    import pymupdf as fitz

    doc = fitz.open(pdf_path)
    try:
        return {
            "path": str(pdf_path),
            "pages": len(doc),
            "page_sizes_pt": [[round(p.rect.width, 1), round(p.rect.height, 1)] for p in doc],
        }
    finally:
        doc.close()


# ---------- card ----------

def _key_usage(cert) -> set[str]:
    try:
        ku = cert.key_usage_value
        return set(ku.native) if ku is not None else set()
    except Exception:
        return set()


def card_certs(session):
    from asn1crypto import x509
    from pkcs11 import Attribute, ObjectClass

    out = []
    for obj in session.get_objects({Attribute.CLASS: ObjectClass.CERTIFICATE}):
        der = obj[Attribute.VALUE]
        cert = x509.Certificate.load(der)
        try:
            label = obj[Attribute.LABEL]
        except Exception:
            label = None
        try:
            cid = obj[Attribute.ID]
        except Exception:
            cid = None
        out.append({"label": label, "id": cid, "cert": cert, "ku": _key_usage(cert)})
    return out


def _is_signing(c) -> bool:
    return bool({"non_repudiation", "content_commitment"} & c["ku"])


def list_card(lib_path: str = DEFAULT_LIB) -> dict:
    """Readers, tokens and certificates on the card (no PIN needed)."""
    import pkcs11

    if not Path(lib_path).exists():
        raise SignError(f"Certilia middleware not found at {lib_path}")
    lib = pkcs11.lib(lib_path)
    out = {"library": f"{lib.manufacturer_id} / {lib.library_description}", "slots": []}
    for s in lib.get_slots():
        slot = {"slot": s.slot_description.strip(), "token": None, "certificates": []}
        out["slots"].append(slot)
        try:
            tok = s.get_token()
        except Exception:
            continue
        serial = tok.serial.decode(errors="ignore").strip() if isinstance(tok.serial, bytes) else tok.serial
        slot["token"] = {"label": tok.label.strip(), "serial": serial}
        try:
            with tok.open() as session:
                for c in card_certs(session):
                    cert = c["cert"]
                    slot["certificates"].append({
                        "label": c["label"],
                        "subject": cert.subject.human_friendly,
                        "common_name": cert.subject.native.get("common_name"),
                        "valid_to": f"{cert['tbs_certificate']['validity']['not_after'].native:%d.%m.%Y}",
                        "signing": _is_signing(c),
                    })
        except pkcs11.PKCS11Error as e:
            slot["error"] = type(e).__name__
    return out


def card_signer_cn(lib_path: str = DEFAULT_LIB, cert_label: str = "") -> str | None:
    """Common name on the card's signing certificate, or None (no card / no middleware)."""
    try:
        info = list_card(lib_path)
    except Exception:
        return None
    for slot in info["slots"]:
        for c in slot["certificates"]:
            if (cert_label and c["label"] == cert_label) or (not cert_label and c["signing"]):
                return c["common_name"]
    return None


def make_signer_card(opts: SignOptions, pin_provider: SecretProvider, log: Log = _nolog):
    import pkcs11

    if not Path(opts.lib).exists():
        raise SignError(f"Certilia middleware not found at {opts.lib}")
    lib = pkcs11.lib(opts.lib)
    slots = lib.get_slots(token_present=True)
    if not slots:
        raise SignError("no eOI card found: connect the reader and insert the card")
    # eOI exposes two tokens (Sign / Iden) in separate slots; certificates are readable
    # without login, so find the token that holds the signing certificate before the PIN
    token = chosen = None
    for slot in slots:
        try:
            tok = slot.get_token()
            with tok.open() as s0:
                certs = card_certs(s0)
        except pkcs11.PKCS11Error:
            continue  # unreadable slot (e.g. busy identification token): try the next one
        if opts.cert_label:
            wanted = [c for c in certs if c["label"] == opts.cert_label]
        else:
            wanted = [c for c in certs if _is_signing(c)]
        if wanted:
            token, chosen = tok, wanted[0]
            break
    if token is None:
        raise SignError("no signing (non-repudiation) certificate found on the card; see `list`")
    log(f"Token: {token.label.strip()} | signing as: {chosen['cert'].subject.human_friendly}")
    if token.flags & pkcs11.TokenFlag.PROTECTED_AUTHENTICATION_PATH:
        raise SignError("this card uses a PIN pad; PIN-pad signing is not supported yet")
    pin = pin_provider("eOI signing PIN (kept in memory for this batch only, never stored):")
    if not pin:
        raise SignError("signing cancelled (no PIN entered)")
    return EoiSigner(token, chosen["id"], chosen["cert"], pin)


def macos_secret_dialog(prompt: str) -> str | None:
    """Native macOS hidden-answer dialog. Returns None if cancelled."""
    if sys.platform != "darwin":
        raise SignError("a PIN dialog is only available on macOS; use the terminal CLI")
    msg = prompt.replace("\\", "\\\\").replace('"', '\\"')
    dialog = f'text returned of (display dialog "{msg}" default answer "" with hidden answer with title "tejl-sign")'
    res = subprocess.run(["osascript", "-e", f'tell application "System Events" to activate\n{dialog}'],
                         capture_output=True, text=True)
    if res.returncode != 0 and "User canceled" not in res.stderr and "(-128)" not in res.stderr:
        # Fallback without System Events activate in case Automation permission is denied
        res = subprocess.run(["osascript", "-e", dialog], capture_output=True, text=True)
    if res.returncode != 0:
        return None
    return res.stdout.rstrip("\r\n") or None


def _make_eoi_signer_class():
    from pyhanko.sign.signers import Signer
    from pyhanko_certvalidator.registry import SimpleCertificateStore

    class _EoiSigner(Signer):
        """Signs one digest per fresh, logged-in card session.

        The Certilia/AKD eOI middleware drops the user login before pyHanko's own
        PKCS11Signer reaches C_SignInit (CKR_USER_NOT_LOGGED_IN), and the qualified
        key may also require a context-specific login. So for every signature we:
        open a session with the PIN, find the key, and sign immediately (raw CKM_ECDSA
        over a host-side hash). If the card still says "not logged in", we retry once
        with the context-specific login (CKU_CONTEXT_SPECIFIC) before signing.
        """

        def __init__(self, token, key_id, cert, pin):
            self._token, self._key_id, self._pin = token, key_id, pin
            super().__init__(signing_cert=cert, cert_registry=SimpleCertificateStore.from_certs([cert]))

        async def async_sign_raw(self, data: bytes, digest_algorithm: str, dry_run=False) -> bytes:
            import pkcs11
            from asn1crypto.algos import DSASignature

            if dry_run:
                return b"0" * 110  # DER ECDSA P-384 signature is at most ~104 bytes
            digest = hashlib.new(digest_algorithm.lower(), data).digest()
            s = self._token.open(user_pin=self._pin)
            try:
                key = s.get_key(object_class=pkcs11.ObjectClass.PRIVATE_KEY, id=self._key_id)
                try:
                    raw = key.sign(digest, mechanism=pkcs11.Mechanism.ECDSA)
                except pkcs11.exceptions.UserNotLoggedIn:
                    s.reaffirm_credentials(self._pin)
                    raw = key.sign(digest, mechanism=pkcs11.Mechanism.ECDSA)
            finally:
                try:
                    s.close()
                except pkcs11.exceptions.UserNotLoggedIn:
                    pass  # the middleware already logged out after the signature
            return DSASignature.from_p1363(raw).dump()

    return _EoiSigner


def EoiSigner(token, key_id, cert, pin):
    return _make_eoi_signer_class()(token, key_id, cert, pin)


def make_signer_p12(path: str, password_provider: SecretProvider):
    from pyhanko.sign import signers

    if not Path(path).is_file():
        raise SignError(f"PKCS#12 file not found: {path}")
    signer = signers.SimpleSigner.load_pkcs12(path, passphrase=None)
    if signer is None:
        pw = password_provider("PKCS#12 password (test certificate):")
        signer = signers.SimpleSigner.load_pkcs12(path, passphrase=pw.encode() if pw else None)
    if signer is None:
        raise SignError("could not open the PKCS#12 file (wrong password?)")
    return signer


def open_signer(opts: SignOptions, secret_provider: SecretProvider, log: Log = _nolog):
    if opts.signature == "test":
        return make_signer_p12(opts.p12_path, secret_provider)
    return make_signer_card(opts, secret_provider, log)


# ---------- visible seal ----------

def extract_cert_info(cert, doc_sha256: str) -> dict[str, str]:
    """Extract structured X.509 certificate metadata for the visible seal and QR payload."""
    subj = cert.subject.native
    iss = cert.issuer.native
    cn = subj.get("common_name") or cert.subject.human_friendly
    serial_id = subj.get("serial_number") or ""
    oib = serial_id.removeprefix("PNOHR-") if serial_id.startswith("PNOHR-") else ""
    iss_org = iss.get("organization_name") or ""
    iss_cn = iss.get("common_name") or ""
    iss_c = iss.get("country_name") or ""
    if iss_org and iss_cn and iss_cn != iss_org:
        issuer = f"{iss_org} · {iss_cn}"
    else:
        issuer = iss_org or iss_cn or cert.issuer.human_friendly
    if iss_c:
        issuer = f"{issuer} ({iss_c})"

    val = cert["tbs_certificate"]["validity"]
    not_before = val["not_before"].native
    not_after = val["not_after"].native
    cert_serial = format(cert.serial_number, "X")
    pub = cert.public_key
    alg = pub.algorithm.upper()
    bits = getattr(pub, "bit_size", None)
    if alg == "EC" and bits:
        algo_str = f"ECDSA P-{bits}"
    elif bits:
        algo_str = f"{alg}-{bits}"
    else:
        algo_str = alg

    return {
        "cn": cn,
        "serial_id": serial_id,
        "oib": oib,
        "issuer": issuer,
        "cert_serial": cert_serial,
        "valid_from_en": not_before.strftime("%d.%m.%Y"),
        "valid_to_en": not_after.strftime("%d.%m.%Y"),
        "valid_from_hr": not_before.strftime("%d.%m.%Y."),
        "valid_to_hr": not_after.strftime("%d.%m.%Y."),
        "algo": algo_str,
        "cert_fp": cert.sha256.hex()[:16].upper(),
        "doc_sha256": doc_sha256.upper(),
    }


def _fit_font(draw, text: str, max_w: float, start_px: float, min_px: float, font_path: str = FONT):
    from PIL import ImageFont

    size = start_px
    while size > min_px:
        font = ImageFont.truetype(font_path, int(round(size)))
        if draw.textlength(text, font=font) <= max_w:
            return font
        size -= 2
    return ImageFont.truetype(font_path, int(round(min_px)))


def _render_qr_pil(payload: str, size_px: int, dark: tuple[int, int, int]):
    import segno
    from PIL import Image, ImageDraw

    qr = segno.make(payload, error="m")
    mat = list(qr.matrix)
    n = len(mat)
    border = 2  # quiet zone modules
    total = n + 2 * border
    cell = max(1, size_px // total)
    actual = cell * total
    qr_img = Image.new("RGB", (size_px, size_px), "white")
    draw = ImageDraw.Draw(qr_img)
    ox = (size_px - actual) // 2
    oy = (size_px - actual) // 2
    for r, row in enumerate(mat):
        for c, bit in enumerate(row):
            if bit:
                x0 = ox + (c + border) * cell
                y0 = oy + (r + border) * cell
                draw.rectangle((x0, y0, x0 + cell - 1, y0 + cell - 1), fill=dark)
    return qr_img


def stamp_image(
    cert_info: dict[str, str],
    location: str,
    qualified: bool,
    *,
    lang: str = "hr",
    box_w: float = BOX_W,
    box_h: float = BOX_H,
):
    """Official eIDAS / Certilia-style visible signature block with QR code and certificate data."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from PIL import Image, ImageDraw, ImageFont

    scale = 8  # 576 DPI (px per point)
    w_px = int(round(box_w * scale))
    h_px = int(round(box_h * scale))
    s = scale

    # TEJL brand palette (from house.css) + verified emerald seal
    ink = (29, 21, 64)        # #1d1540
    ink2 = (74, 67, 112)      # #4a4370
    soft = (247, 246, 251)    # #f7f6fb
    line_col = (214, 210, 228)
    hdr_bg = ink if qualified else (153, 27, 27)
    badge_green = (22, 163, 74) if qualified else (234, 88, 12)
    tag_col = (199, 194, 224) if qualified else (254, 202, 202)

    img = Image.new("RGB", (w_px, h_px), soft)
    d = ImageDraw.Draw(img)

    tz = ZoneInfo("Europe/Zagreb")
    now_dt = datetime.now(tz)
    loc_str = f"{location}, HR" if "," not in location and location.lower() in {"rijeka", "čavle", "cavle", "zagreb", "split", "osijek", "zadar", "pula"} else location

    if lang == "en":
        now_str = now_dt.strftime("%d.%m.%Y %H:%M:%S %Z")
        hdr_title = "QUALIFIED ELECTRONIC SIGNATURE · EU eIDAS" if qualified else "TEST ELECTRONIC SIGNATURE · NOT QUALIFIED"
        hdr_tag = "eOI · PAdES" if qualified else "TEST"
        place_line = f"Place: {loc_str}   ·   Time: {now_str}"
        rows = [
            ("Subject ID:", f"{cert_info['serial_id']}" + (f" (OIB {cert_info['oib']})" if cert_info["oib"] else ""), FONT, ink),
            ("Issuer (CA):", cert_info["issuer"], FONT, ink2),
            ("Cert S/N:", cert_info["cert_serial"], FONT_MONO, ink2),
            ("Validity:", f"{cert_info['valid_from_en']} – {cert_info['valid_to_en']} · {cert_info['algo']}", FONT, ink2),
        ]
        qr_lines = [
            "QUALIFIED ELECTRONIC SIGNATURE (EU eIDAS / eOI)" if qualified else "TEST ELECTRONIC SIGNATURE",
            f"Signer: {cert_info['cn']}",
            f"ID: {cert_info['serial_id'] or 'N/A'}",
            f"Date: {now_str}",
            f"Location: {loc_str}",
            f"Issuer: {cert_info['issuer']}",
            f"Cert S/N: {cert_info['cert_serial']}",
            f"Valid: {cert_info['valid_from_en']} - {cert_info['valid_to_en']} ({cert_info['algo']})",
            f"Doc SHA-256: {cert_info['doc_sha256'][:24]}",
        ]
    else:
        now_str = now_dt.strftime("%d.%m.%Y. %H:%M:%S %Z")
        hdr_title = "KVALIFICIRANI ELEKTRONIČKI POTPIS · EU eIDAS" if qualified else "TESTNI ELEKTRONIČKI POTPIS · NIJE KVALIFICIRAN"
        hdr_tag = "eOI · PAdES" if qualified else "TEST"
        place_line = f"Mjesto: {loc_str}   ·   Vrijeme: {now_str}"
        rows = [
            ("ID / OIB:", f"{cert_info['serial_id']}" + (f" (OIB {cert_info['oib']})" if cert_info["oib"] else ""), FONT, ink),
            ("Izdavatelj:", cert_info["issuer"], FONT, ink2),
            ("Ser. br.:", cert_info["cert_serial"], FONT_MONO, ink2),
            ("Vrijedi:", f"{cert_info['valid_from_hr']} – {cert_info['valid_to_hr']} · {cert_info['algo']}", FONT, ink2),
        ]
        qr_lines = [
            "KVALIFICIRANI ELEKTRONIČKI POTPIS (EU eIDAS / eOI)" if qualified else "TESTNI ELEKTRONIČKI POTPIS",
            f"Potpisnik: {cert_info['cn']}",
            f"ID: {cert_info['serial_id'] or 'N/A'}",
            f"Datum: {now_str}",
            f"Mjesto: {loc_str}",
            f"Izdavatelj: {cert_info['issuer']}",
            f"Ser. br.: {cert_info['cert_serial']}",
            f"Vrijedi: {cert_info['valid_from_hr']} - {cert_info['valid_to_hr']} ({cert_info['algo']})",
            f"Dok. SHA-256: {cert_info['doc_sha256'][:24]}",
        ]

    # --- Top header bar ---
    hdr_h = int(round(min(14.5 * s, h_px * 0.21)))
    d.rectangle((0, 0, w_px - 1, hdr_h), fill=hdr_bg)

    # Verified green circle + crisp vector checkmark
    cr = int(round(hdr_h * 0.31))
    cx = int(round(4.5 * s + cr))
    cy = hdr_h // 2
    d.ellipse((cx - cr, cy - cr, cx + cr, cy + cr), fill=badge_green)
    chk_w = max(2, int(round(cr * 0.28)))
    d.line(
        [
            (cx - int(cr * 0.45), cy + int(cr * 0.02)),
            (cx - int(cr * 0.08), cy + int(cr * 0.38)),
            (cx + int(cr * 0.50), cy - int(cr * 0.34)),
        ],
        fill="white",
        width=chk_w,
        joint="curve",
    )

    # Header tag on right & title on left
    f_tag = ImageFont.truetype(FONT_BOLD, int(round(hdr_h * 0.37)))
    tag_w = d.textlength(hdr_tag, font=f_tag)
    tag_x = w_px - int(round(4.5 * s)) - tag_w
    title_x = cx + cr + int(round(3.5 * s))
    title_max_w = max(20, tag_x - title_x - int(round(4 * s)))
    f_title = _fit_font(d, hdr_title, title_max_w, hdr_h * 0.43, hdr_h * 0.28, FONT_BOLD)
    d.text((title_x, cy), hdr_title, font=f_title, fill="white", anchor="lm")
    d.text((tag_x, cy), hdr_tag, font=f_tag, fill=tag_col, anchor="lm")

    # --- Body area: Left QR code + vertical rule + Right certificate table ---
    body_top = hdr_h + int(round(1.0 * s))
    body_h = h_px - body_top - int(round(1.0 * s))

    qr_pad = int(round(3.5 * s))
    qr_size = min(body_h - 2 * qr_pad, int(round(box_h * 0.72 * s)))
    qr_x = int(round(4.0 * s))
    qr_y = body_top + (body_h - qr_size) // 2
    qr_img = _render_qr_pil("\n".join(qr_lines), qr_size, ink)
    img.paste(qr_img, (qr_x, qr_y))
    d.rectangle((qr_x - 1, qr_y - 1, qr_x + qr_size, qr_y + qr_size), outline=line_col, width=max(1, s // 2))

    div_x = qr_x + qr_size + int(round(4.0 * s))
    d.line((div_x, body_top + qr_pad, div_x, h_px - qr_pad), fill=line_col, width=max(1, s // 2))

    # --- Right column: Signer CN + hairline + structured certificate fields ---
    tx = div_x + int(round(4.5 * s))
    tr_pad = int(round(4.5 * s))
    col_w = w_px - tx - tr_pad

    # Signer Name (prominent bold)
    name_y = body_top + int(round(2.6 * s))
    f_name = _fit_font(d, cert_info["cn"], col_w, 8.2 * s, 5.8 * s, FONT_BOLD)
    d.text((tx, name_y), cert_info["cn"], font=f_name, fill=ink)

    # Place and time of signing: always shown, on its own highlighted line
    place_y = name_y + int(round(10.2 * s))
    place_h = int(round(8.2 * s))
    d.rectangle((tx - int(round(1.5 * s)), place_y, w_px - tr_pad + int(round(1.5 * s)), place_y + place_h),
                fill=(232, 229, 245))
    f_place = _fit_font(d, place_line, col_w - int(round(1 * s)), 6.4 * s, 3.8 * s, FONT_BOLD)
    d.text((tx, place_y + place_h // 2), place_line, font=f_place, fill=ink, anchor="lm")

    # Hairline under signer name + place/time
    rule_y = place_y + place_h + int(round(1.6 * s))
    d.line((tx, rule_y, w_px - tr_pad, rule_y), fill=line_col, width=max(1, s // 2))

    # Structured key-value certificate rows
    rows_top = rule_y + int(round(2.4 * s))
    rows_avail = (h_px - int(round(3.0 * s))) - rows_top
    step_y = rows_avail / len(rows)

    label_px = min(5.6 * s, step_y * 0.72)
    f_lbl = ImageFont.truetype(FONT_BOLD, int(round(label_px)))
    lbl_col_w = max(d.textlength(lbl, font=f_lbl) for lbl, _, _, _ in rows) + int(round(2.5 * s))
    val_x = tx + lbl_col_w
    val_max_w = max(20, (w_px - tr_pad) - val_x)

    for idx, (lbl, val_txt, val_font_path, val_col) in enumerate(rows):
        ry = int(round(rows_top + idx * step_y))
        start_val_px = min(5.7 * s, step_y * 0.74) if val_font_path != FONT_MONO else min(5.2 * s, step_y * 0.70)
        f_val = _fit_font(d, val_txt, val_max_w, start_val_px, 3.6 * s, val_font_path)
        d.text((tx, ry), lbl, font=f_lbl, fill=ink2)
        d.text((val_x, ry), val_txt, font=f_val, fill=val_col)

    # Crisp outer card border
    bw = max(2, int(round(0.9 * s)))
    d.rectangle((0, 0, w_px - 1, h_px - 1), outline=hdr_bg, width=bw)
    return img


# ---------- signing ----------

UNLOCKED_DIR = "unlocked"


def output_path(src: Path, opts: SignOptions) -> Path:
    if opts.out_dir:
        return Path(opts.out_dir).expanduser() / src.name
    if src.parent.name == UNLOCKED_DIR:
        # re-signing an unlocked copy: put it back where the signed version came from
        return src.parent.parent / src.name
    return src.parent / "signed" / src.name


def sign_one(signer, src: Path, dst: Path, opts: SignOptions) -> dict:
    from pyhanko.pdf_utils.images import PdfImage
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.pdf_utils.layout import AxisAlignment, Margins, SimpleBoxLayoutRule
    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko.sign import fields, signers
    from pyhanko.stamp import TextStampStyle

    lang = detect_lang(src) if opts.lang == "auto" else opts.lang
    doc_sha256 = hashlib.sha256(src.read_bytes()).hexdigest()
    info = extract_cert_info(signer.signing_cert, doc_sha256)
    page, box, how = find_box(src, opts, signer_cn=info["cn"])
    lock = opts.lock
    with src.open("rb") as chk:
        prior_sigs = len(PdfFileReader(chk).embedded_signatures)
    base_field = "Signature" if lang == "en" else "Potpis"
    field = base_field if prior_sigs == 0 else f"{base_field}_{prior_sigs + 1}"
    reason = opts.reason or ("Qualified electronic signature" if lang == "en" else "Kvalificirani elektronički potpis")

    style = None
    if opts.visible:
        box_w = max(1.0, box[2] - box[0])
        box_h = max(1.0, box[3] - box[1])
        style = TextStampStyle(
            stamp_text="",
            border_width=0,
            background=PdfImage(
                stamp_image(info, opts.location, qualified=opts.signature == "qualified", lang=lang, box_w=box_w, box_h=box_h)
            ),
            background_layout=SimpleBoxLayoutRule(
                x_align=AxisAlignment.ALIGN_MIN,
                y_align=AxisAlignment.ALIGN_MID,
                margins=Margins.uniform(0),
            ),
            background_opacity=1,
        )
    meta = signers.PdfSignatureMetadata(
        field_name=field,
        reason=reason,
        location=opts.location,
        subfilter=fields.SigSeedSubFilter.PADES,
        md_algorithm="sha384",
        use_pades_lta=False,
        certify=(lock and prior_sigs == 0),
        docmdp_permissions=fields.MDPPerm.NO_CHANGES if lock else fields.MDPPerm.FILL_FORMS,
    )
    timestamper = None
    if opts.tsa:
        from pyhanko.sign.timestamps import HTTPTimeStamper
        timestamper = HTTPTimeStamper(opts.tsa)
    sig_spec = fields.SigFieldSpec(
        field,
        on_page=page,
        box=tuple(int(round(v)) for v in box) if opts.visible else None,
        field_mdp_spec=fields.FieldMDPSpec(fields.FieldMDPAction.ALL) if lock else None,
        doc_mdp_update_value=fields.MDPPerm.NO_CHANGES if lock else None,
    )
    with src.open("rb") as inf:
        w = IncrementalPdfFileWriter(inf)
        fields.append_signature_field(w, sig_field_spec=sig_spec)
        pdf_signer = signers.PdfSigner(meta, signer=signer, stamp_style=style, timestamper=timestamper)
        tmp = dst.with_name(dst.name + ".part")
        try:
            with tmp.open("wb") as outf:
                pdf_signer.sign_pdf(w, output=outf)
            tmp.replace(dst)
        finally:
            tmp.unlink(missing_ok=True)
    return {
        "source": str(src),
        "signed": str(dst),
        "lang": lang,
        "page": page + 1,
        "box_pdf_pt": [round(v, 1) for v in box] if opts.visible else None,
        "placement": how if opts.visible else "invisible",
        "locked": lock,
        "signer": info["cn"],
    }


def expand_pdfs(patterns: list[str]) -> list[Path]:
    files: list[Path] = []
    for pat in patterns:
        p = Path(pat).expanduser()
        matches = sorted(glob.glob(str(p))) or ([str(p)] if p.exists() else [])
        files.extend(Path(m) for m in matches)
    files = [f for f in files if f.suffix.lower() == ".pdf" and f.is_file()]
    if not files:
        raise SignError("no PDF files given (or none of them exist)")
    return files


def sign_files(
    patterns: list[str],
    opts: SignOptions,
    secret_provider: SecretProvider,
    log: Log = _nolog,
) -> list[dict]:
    """Sign PDFs in one batch (one PIN). Sources are never overwritten."""
    opts.validate()
    files = expand_pdfs(patterns)
    plan = []
    for f in files:
        dst = output_path(f, opts)
        if dst.resolve() == f.resolve():
            raise SignError(f"refusing to overwrite the source: {f}")
        plan.append((f, dst))
    signer = open_signer(opts, secret_provider, log)
    results = []
    for f, dst in plan:
        dst.parent.mkdir(parents=True, exist_ok=True)
        r = sign_one(signer, f, dst, opts)
        log(f"signed  [{r['lang']}] {dst}")
        results.append(r)
    return results


# ---------- verification ----------

def load_roots(extra: list[str] | None = None):
    from asn1crypto import pem, x509

    roots = []
    paths = sorted(glob.glob(f"{CA_DIR}/*.pem")) + list(extra or [])
    for p in paths:
        data = Path(p).read_bytes()
        if pem.detect(data):
            for _, _, der in pem.unarmor(data, multiple=True):
                roots.append(x509.Certificate.load(der))
        else:
            roots.append(x509.Certificate.load(data))
    return roots


def _is_sig_locked(sig) -> bool:
    """Return True if the signature forbids future edits (DocMDP P=1 or FieldMDP /All P=1)."""
    refs = sig.sig_object.get("/Reference") or []
    for ref in refs:
        obj = ref.get_object() if hasattr(ref, "get_object") else ref
        method = str(obj.get("/TransformMethod", ""))
        params = obj.get("/TransformParams")
        if hasattr(params, "get_object"):
            params = params.get_object()
        if not params:
            continue
        p_val = params.get("/P")
        if method == "/DocMDP" and p_val == 1:
            return True
        if method == "/FieldMDP" and str(params.get("/Action", "")) == "/All" and p_val == 1:
            return True
    lock = sig.sig_field.get("/Lock")
    if lock is not None:
        lobj = lock.get_object() if hasattr(lock, "get_object") else lock
        if str(lobj.get("/Action", "")) == "/All" and lobj.get("/P") == 1:
            return True
    return False


def verify_files(patterns: list[str], trust: list[str] | None = None, online: bool = False) -> list[dict]:
    """Validate every signature in the given PDFs. status: OK | INTACT | BROKEN | UNSIGNED."""
    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko.sign.validation import validate_pdf_signature
    from pyhanko_certvalidator import ValidationContext

    vc = ValidationContext(trust_roots=load_roots(trust), allow_fetching=online)
    out = []
    for p in expand_pdfs(patterns):
        with open(p, "rb") as f:
            sigs = PdfFileReader(f).embedded_signatures
            if not sigs:
                out.append({"file": str(p), "status": "UNSIGNED"})
                continue
            for s in sigs:
                st = validate_pdf_signature(s, vc)
                ok = st.intact and st.valid and (st.docmdp_ok is not False)
                out.append({
                    "file": str(p),
                    "status": "OK" if ok and st.trusted else "INTACT" if ok else "BROKEN",
                    "signer": st.signing_cert.subject.human_friendly if st.signing_cert else "?",
                    "coverage": st.coverage.name,
                    "locked": _is_sig_locked(s),
                    "trusted": bool(st.trusted),
                })
    return out


# ---------- unlock ----------

def signature_summary(pdf_path: Path) -> dict:
    """Signatures in a PDF and whether any of them locks it (no validation, fast)."""
    from pyhanko.pdf_utils.reader import PdfFileReader

    with open(pdf_path, "rb") as f:
        sigs = PdfFileReader(f, strict=False).embedded_signatures
        out = []
        for s in sigs:
            try:
                cn = s.signer_cert.subject.native.get("common_name") or s.signer_cert.subject.human_friendly
            except Exception:
                cn = "?"
            out.append({"field": s.field_name, "signer": cn, "locked": _is_sig_locked(s), "revision": s.signed_revision})
    return {"signed": bool(out), "locked": any(x["locked"] for x in out), "signatures": out}


def unlocked_path(src: Path) -> Path:
    return src.parent / UNLOCKED_DIR / src.name


def unlock_pdf(src: Path, dst: Path | None = None) -> dict:
    """Make an editable, unsigned copy of a signed (locked) PDF. The signed file is untouched.

    Signatures are added as incremental updates, so the document as it was right before
    the first signature is still inside the file, byte for byte. We cut the file back to
    that revision ("restored"). If the first signature sits in the document's very first
    revision there is nothing to go back to, so we strip the signature fields and the
    lock (/Perms) instead and rewrite the file ("stripped": the visible seal goes away).
    """
    from pyhanko.pdf_utils.reader import PdfFileReader

    src = Path(src).expanduser()
    if not src.is_file() or src.suffix.lower() != ".pdf":
        raise SignError(f"not a PDF: {src}")
    dst = Path(dst) if dst else unlocked_path(src)
    if dst.resolve() == src.resolve():
        raise SignError("refusing to overwrite the signed file; choose another output")
    data = src.read_bytes()
    import io
    r = PdfFileReader(io.BytesIO(data), strict=False)
    sigs = r.embedded_signatures
    if not sigs:
        raise SignError(f"{src.name} is not signed; it is already editable")
    removed = [{"signer": x["signer"], "locked": x["locked"]} for x in signature_summary(src)["signatures"]]
    first_rev = min(s.signed_revision for s in sigs)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".part")
    try:
        if first_rev > 0:
            end = r.xrefs.get_xref_container_info(first_rev - 1).end_location
            eof = data.find(b"%%EOF", end)
            if eof < 0:
                raise SignError("could not find the end of the unsigned revision")
            cut = eof + len(b"%%EOF")
            while cut < len(data) and data[cut:cut + 1] in (b"\r", b"\n"):
                cut += 1
            tmp.write_bytes(data[:cut])
            method = "restored the document as it was before signing"
        else:
            _strip_signatures(src, tmp)
            method = "removed signatures and lock (signed in its first revision, no earlier version inside)"
        with open(tmp, "rb") as f:
            if PdfFileReader(f, strict=False).embedded_signatures:
                raise SignError("unlock failed: the copy still contains signatures")
        tmp.replace(dst)
    finally:
        tmp.unlink(missing_ok=True)
    return {"source": str(src), "unlocked": str(dst), "method": method, "removed_signatures": removed}


def _strip_signatures(src: Path, dst: Path) -> None:
    import pymupdf as fitz

    doc = fitz.open(src)
    try:
        for page in doc:
            for w in list(page.widgets() or []):
                if w.field_type == fitz.PDF_WIDGET_TYPE_SIGNATURE:
                    page.delete_widget(w)
        cat = doc.pdf_catalog()
        doc.xref_set_key(cat, "Perms", "null")
        doc.save(dst, garbage=3, deflate=True)
    finally:
        doc.close()
