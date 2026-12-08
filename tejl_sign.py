#!/usr/bin/env python3
"""tejl-sign: batch PAdES signing of final PDFs with the Croatian eOI card (Certilia).

What it does
  list    show readers/tokens and the certificates on the card; marks the signing
          (non-repudiation) certificate, which is the qualified one on eOI.
  sign    sign one or more PDFs in one card session: the PIN is asked once (typed by
          the owner in the terminal, never stored, never logged); each PDF gets a
          visible signature box next to an anchor text (default "M.P.") or, if the
          anchor is absent, at the bottom right of the last page.
  verify  validate signatures in PDFs (integrity, coverage, signer) against the
          Certilia CA certificates shipped with the middleware.

Design notes
  - Signing happens only on final PDFs: any later change invalidates the signature.
  - The card holds two certificates (authentication and signing). We pick the one
    whose KeyUsage contains non-repudiation (contentCommitment); that is the
    qualified signing certificate. Override with --cert-label if needed.
  - A PIN can never be automated: qualified signatures require the signer's own act.
  - --p12 signs with a PKCS#12 file instead of the card (for tests only).

Usage
  uv run tejl_sign.py list
  uv run tejl_sign.py sign out/*.pdf --out signed/ --location Rijeka
  uv run tejl_sign.py verify signed/*.pdf
"""
from __future__ import annotations

import argparse
import getpass
import glob
import hashlib
import subprocess
import sys
from pathlib import Path

DEFAULT_LIB = "/Applications/CertiliaMiddleware.app/Contents/pkcs11/libCertiliaPkcs11.dylib"
CA_DIR = "/Applications/CertiliaMiddleware.app/Contents/certificates"
BOX_W, BOX_H = 236, 72  # points
FONT = "/System/Library/Fonts/Supplemental/Arial.ttf"  # has Croatian glyphs (č ć đ š ž)
FONT_BOLD = "/System/Library/Fonts/Supplemental/Arial Bold.ttf"
FONT_MONO = "/System/Library/Fonts/Supplemental/Courier New Bold.ttf"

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


# ---------- language & placement ----------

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


def find_box(
    pdf_path: Path,
    anchor: str,
    *,
    signer_cn: str | None = None,
    explicit_box: tuple[float, float, float, float] | None = None,
    anchor_explicit: bool = False,
) -> tuple[int, tuple[float, float, float, float]]:
    """Return (page_index, (x1, y1, x2, y2)) in PDF user space (origin bottom-left)."""
    import pymupdf as fitz

    doc = fitz.open(pdf_path)
    try:
        if explicit_box is not None:
            return len(doc) - 1, explicit_box
        if not anchor_explicit and signer_cn:
            for pno in range(len(doc) - 1, -1, -1):
                found = _find_signer_stamp_box(doc[pno], signer_cn)
                if found is not None:
                    return pno, found
        for pno in range(len(doc) - 1, -1, -1):
            page = doc[pno]
            hits = page.search_for(anchor) if anchor else []
            if hits:
                r = hits[-1]
                h = page.rect.height
                x1 = min(r.x1 + 4, page.rect.width - BOX_W - 20)
                # PyMuPDF y grows downwards; put the box just above the signature line
                yb = h - r.y0 + 4
                return pno, (x1, yb, x1 + BOX_W, yb + BOX_H)
        page = doc[-1]
        w = page.rect.width
        return len(doc) - 1, (w - BOX_W - 40, 40, w - 40, 40 + BOX_H)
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


def pick_signing_cert(certs, label: str | None):
    if label:
        for c in certs:
            if c["label"] == label:
                return c
        sys.exit(f"no certificate with label {label!r} on the card")
    nr = [c for c in certs if "non_repudiation" in c["ku"] or "content_commitment" in c["ku"]]
    if len(nr) == 1:
        return nr[0]
    if not nr:
        sys.exit("no non-repudiation (signing) certificate found; use `list` and --cert-label")
    sys.exit("several signing certificates found; choose one with --cert-label (see `list`)")


def cmd_list(args) -> None:
    import pkcs11

    lib = pkcs11.lib(args.lib)
    print(f"library: {lib.manufacturer_id} / {lib.library_description}")
    slots = lib.get_slots()
    if not slots:
        print("no card reader found: connect the reader and insert the eOI card")
        return
    for s in slots:
        print(f"slot: {s.slot_description.strip()}")
        try:
            tok = s.get_token()
        except Exception:
            print("  (no card in this reader)")
            continue
        print(f"  token: {tok.label.strip()}  serial: {tok.serial.decode(errors='ignore').strip() if isinstance(tok.serial, bytes) else tok.serial}")
        with tok.open() as session:
            for c in card_certs(session):
                cert = c["cert"]
                mark = "  <- signing (qualified)" if ({"non_repudiation", "content_commitment"} & c["ku"]) else ""
                print(f"  cert label={c['label']!r}: {cert.subject.human_friendly} | valid to {cert['tbs_certificate']['validity']['not_after'].native:%d.%m.%Y}{mark}")


# ---------- signing ----------

def make_signer_card(args):
    import pkcs11
    from pyhanko.sign import pkcs11 as hp11

    lib = pkcs11.lib(args.lib)
    slots = lib.get_slots(token_present=True)
    if not slots:
        sys.exit("no eOI card found: connect the reader and insert the card")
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
        if args.cert_label:
            wanted = [c for c in certs if c["label"] == args.cert_label]
        else:
            wanted = [c for c in certs if {"non_repudiation", "content_commitment"} & c["ku"]]
        if wanted:
            token, chosen = tok, wanted[0]
            break
    if token is None:
        sys.exit("no signing (non-repudiation) certificate found on the card; see `list`")
    print(f"Token: {token.label.strip()} | signing as: {chosen['cert'].subject.human_friendly}")
    if token.flags & pkcs11.TokenFlag.PROTECTED_AUTHENTICATION_PATH:
        sys.exit("this card uses a PIN pad; PIN-pad signing is not supported yet")
    pin = prompt_pin(use_dialog=args.pin_dialog)
    return EoiSigner(token, chosen["id"], chosen["cert"], pin), None


def prompt_pin(*, use_dialog: bool = False) -> str:
    """Read the eOI signing PIN from TTY, or via native macOS hidden dialog."""
    prompt = "eOI signing PIN (kept in memory for this batch only, never stored): "
    if not use_dialog and sys.stdin.isatty():
        return getpass.getpass(prompt)
    if sys.platform == "darwin":
        script = (
            'tell application "System Events" to activate\n'
            'text returned of (display dialog '
            '"Enter eOI signing PIN (kept in memory for this batch only, never stored):" '
            'default answer "" with hidden answer with title "tejl-sign")'
        )
        res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
        if res.returncode != 0 and "User canceled" not in res.stderr and "(-128)" not in res.stderr:
            # Fallback without System Events activate in case Automation permission is denied
            fallback = (
                'text returned of (display dialog '
                '"Enter eOI signing PIN (kept in memory for this batch only, never stored):" '
                'default answer "" with hidden answer with title "tejl-sign")'
            )
            res = subprocess.run(["osascript", "-e", fallback], capture_output=True, text=True)
        if res.returncode != 0:
            sys.exit("signing cancelled (PIN dialog dismissed)")
        pin = res.stdout.rstrip("\r\n")
        if not pin:
            sys.exit("empty PIN; signing cancelled")
        return pin
    sys.exit("interactive terminal required to enter eOI signing PIN")


def _make_eoi_signer_class():
    from pyhanko.sign.signers import Signer
    from pyhanko_certvalidator.registry import SimpleCertificateStore

    class EoiSigner(Signer):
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
            import hashlib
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

    return EoiSigner


def EoiSigner(token, key_id, cert, pin):
    return _make_eoi_signer_class()(token, key_id, cert, pin)


def make_signer_p12(path: str):
    from pyhanko.sign import signers

    signer = signers.SimpleSigner.load_pkcs12(path, passphrase=None)
    if signer is None:
        pw = getpass.getpass("PKCS#12 password (test): ").encode() or None
        signer = signers.SimpleSigner.load_pkcs12(path, passphrase=pw)
    return signer, None


def signer_name(signer) -> str:
    cert = signer.signing_cert
    cn = cert.subject.native.get("common_name") or cert.subject.human_friendly
    return cn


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
        rows = [
            ("Date:", f"{now_str} · {loc_str}", FONT_BOLD, ink),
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
        rows = [
            ("Datum:", f"{now_str} · {loc_str}", FONT_BOLD, ink),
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

    # Hairline under signer name
    rule_y = name_y + int(round(10.0 * s))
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


def _parse_box(spec: str | None) -> tuple[float, float, float, float] | None:
    if not spec:
        return None
    parts = [float(x.strip()) for x in spec.split(",")]
    if len(parts) != 4:
        sys.exit("--box must be x1,y1,x2,y2 (4 comma-separated points in PDF user space)")
    return (parts[0], parts[1], parts[2], parts[3])


def sign_one(signer, src: Path, dst: Path, args) -> str:
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.pdf_utils.layout import AxisAlignment, Margins, SimpleBoxLayoutRule
    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko.sign import fields, signers
    from pyhanko.stamp import TextStampStyle
    from pyhanko.pdf_utils.images import PdfImage

    lang = detect_lang(src) if args.lang == "auto" else args.lang
    doc_sha256 = hashlib.sha256(src.read_bytes()).hexdigest()
    info = extract_cert_info(signer.signing_cert, doc_sha256)
    cn = info["cn"]
    explicit_box = _parse_box(args.box)
    anchor_explicit = args.anchor is not None
    anchor = args.anchor if anchor_explicit else "M.P."

    page, box = find_box(
        src,
        anchor,
        signer_cn=cn,
        explicit_box=explicit_box,
        anchor_explicit=anchor_explicit,
    )
    box_w = max(1.0, box[2] - box[0])
    box_h = max(1.0, box[3] - box[1])
    lock = not args.no_lock
    with src.open("rb") as chk:
        prior_sigs = len(PdfFileReader(chk).embedded_signatures)
    base_field = "Signature" if lang == "en" else "Potpis"
    field = base_field if prior_sigs == 0 else f"{base_field}_{prior_sigs + 1}"
    reason = args.reason if args.reason is not None else (
        "Qualified electronic signature" if lang == "en" else "Ponuda"
    )
    style = TextStampStyle(
        stamp_text="",
        border_width=0,
        background=PdfImage(
            stamp_image(info, args.location, qualified=not args.p12, lang=lang, box_w=box_w, box_h=box_h)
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
        location=args.location,
        subfilter=fields.SigSeedSubFilter.PADES,
        md_algorithm="sha384",
        use_pades_lta=False,
        certify=(lock and prior_sigs == 0),
        docmdp_permissions=fields.MDPPerm.NO_CHANGES if lock else fields.MDPPerm.FILL_FORMS,
    )
    timestamper = None
    if args.tsa:
        from pyhanko.sign.timestamps import HTTPTimeStamper
        timestamper = HTTPTimeStamper(args.tsa)
    sig_spec = fields.SigFieldSpec(
        field,
        on_page=page,
        box=tuple(int(round(v)) for v in box),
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
    return lang


def cmd_sign(args) -> None:
    files = [Path(p) for pat in args.pdf for p in sorted(glob.glob(pat))]
    files = [f for f in files if f.suffix.lower() == ".pdf"]
    if not files:
        sys.exit("no PDF files given")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    signer, session = make_signer_p12(args.p12) if args.p12 else make_signer_card(args)
    try:
        for f in files:
            dst = out / f.name
            if dst.resolve() == f.resolve():
                sys.exit(f"refusing to overwrite the source: {f}")
            lang = sign_one(signer, f, dst, args)
            print(f"signed  [{lang}] {dst}")
    finally:
        if session is not None:
            session.close()
    print("done: run `verify` on the signed files")


# ---------- verification ----------

def load_roots(extra: list[str]):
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


def cmd_verify(args) -> None:
    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko.sign.validation import validate_pdf_signature
    from pyhanko_certvalidator import ValidationContext

    vc = ValidationContext(trust_roots=load_roots(args.trust), allow_fetching=args.online)
    bad = 0
    for pat in args.pdf:
        for p in sorted(glob.glob(pat)):
            with open(p, "rb") as f:
                r = PdfFileReader(f)
                sigs = r.embedded_signatures
                if not sigs:
                    print(f"UNSIGNED  {p}"); bad += 1; continue
                for s in sigs:
                    st = validate_pdf_signature(s, vc)
                    who = st.signing_cert.subject.human_friendly if st.signing_cert else "?"
                    locked = _is_sig_locked(s)
                    ok = st.intact and st.valid and (st.docmdp_ok is not False)
                    print(f"{'OK      ' if ok and st.trusted else 'INTACT  ' if ok else 'BROKEN  '} {p} | {who} | coverage={st.coverage.name} | locked={locked} | trusted={st.trusted}")
                    bad += 0 if ok else 1
    sys.exit(1 if bad else 0)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lib", default=DEFAULT_LIB, help="PKCS#11 module (Certilia middleware)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="show readers, card and certificates")
    s = sub.add_parser("sign", help="sign PDFs (one PIN for the whole batch)")
    s.add_argument("pdf", nargs="+")
    s.add_argument("--out", required=True)
    s.add_argument("--lang", choices=["auto", "hr", "en"], default="auto", help="stamp language: auto-detect from PDF (default), hr, or en")
    s.add_argument("--anchor", default=None, help="text next to which the visible signature goes (default: signer Stamp/M.P. box, else 'M.P.', '' = bottom right)")
    s.add_argument("--box", default=None, help="explicit signature box on last page: x1,y1,x2,y2 in PDF points")
    s.add_argument("--reason", default=None, help="signature reason metadata (default: 'Qualified electronic signature' for en, 'Ponuda' for hr)")
    s.add_argument("--location", default="Rijeka")
    s.add_argument("--cert-label", default=None)
    s.add_argument("--tsa", default=None, help="RFC 3161 timestamp server URL (PAdES-B-T)")
    s.add_argument("--no-lock", action="store_true", help="do not lock the PDF against further edits/signatures (default: locked with DocMDP P=1 + FieldMDP /All)")
    s.add_argument("--pin-dialog", action="store_true", help="prompt for eOI PIN in a native macOS hidden dialog")
    s.add_argument("--p12", default=None, help="test only: sign with a PKCS#12 file instead of the card")
    v = sub.add_parser("verify", help="validate signatures")
    v.add_argument("pdf", nargs="+")
    v.add_argument("--trust", nargs="*", default=[], help="extra trust roots (PEM/DER)")
    v.add_argument("--online", action="store_true", help="allow fetching OCSP/CRL")
    args = ap.parse_args()
    {"list": cmd_list, "sign": cmd_sign, "verify": cmd_verify}[args.cmd](args)


if __name__ == "__main__":
    main()
