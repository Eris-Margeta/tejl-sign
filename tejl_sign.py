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
import sys
from pathlib import Path

DEFAULT_LIB = "/Applications/CertiliaMiddleware.app/Contents/pkcs11/libCertiliaPkcs11.dylib"
CA_DIR = "/Applications/CertiliaMiddleware.app/Contents/certificates"
BOX_W, BOX_H = 220, 36  # points
FONT = "/System/Library/Fonts/Supplemental/Arial.ttf"  # has Croatian glyphs (č ć đ š ž)


# ---------- placement ----------

def find_box(pdf_path: Path, anchor: str) -> tuple[int, tuple[float, float, float, float]]:
    """Return (page_index, (x1, y1, x2, y2)) in PDF user space (origin bottom-left)."""
    import pymupdf as fitz

    doc = fitz.open(pdf_path)
    try:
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
    pin = getpass.getpass("eOI signing PIN (kept in memory for this batch only, never stored): ")
    return EoiSigner(token, chosen["id"], chosen["cert"], pin), None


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


def stamp_image(name: str, location: str, qualified: bool):
    """Visible stamp as a high-resolution image (exact Croatian glyphs, no PDF font issues)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from PIL import Image, ImageDraw, ImageFont

    scale = 8  # px per point
    img = Image.new("RGB", (BOX_W * scale, BOX_H * scale), "white")
    d = ImageDraw.Draw(img)
    big = ImageFont.truetype(FONT, 9 * scale)
    small = ImageFont.truetype(FONT, 7 * scale)
    now = datetime.now(ZoneInfo("Europe/Zagreb")).strftime("%d.%m.%Y. %H:%M %Z")
    d.text((0, 1 * scale), "Elektronički potpisao/la:", font=small, fill=(70, 70, 70))
    d.text((0, 11 * scale), name, font=big, fill=(0, 0, 0))
    tail = " · kvalificirani e-potpis (eOI)" if qualified else " · TESTNI potpis"
    d.text((0, 24 * scale), f"{location}, {now}{tail}", font=small, fill=(70, 70, 70))
    return img


def sign_one(signer, src: Path, dst: Path, args) -> None:
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.sign import fields, signers
    from pyhanko.stamp import TextStampStyle
    from pyhanko.pdf_utils.images import PdfImage

    page, box = find_box(src, args.anchor)
    field = "Potpis"
    style = TextStampStyle(
        stamp_text="",
        border_width=0,
        background=PdfImage(stamp_image(signer_name(signer), args.location, qualified=not args.p12)),
        background_opacity=1,
    )
    meta = signers.PdfSignatureMetadata(
        field_name=field,
        reason=args.reason,
        location=args.location,
        subfilter=fields.SigSeedSubFilter.PADES,
        md_algorithm="sha384",
        use_pades_lta=False,
    )
    timestamper = None
    if args.tsa:
        from pyhanko.sign.timestamps import HTTPTimeStamper
        timestamper = HTTPTimeStamper(args.tsa)
    with src.open("rb") as inf:
        w = IncrementalPdfFileWriter(inf)
        fields.append_signature_field(w, sig_field_spec=fields.SigFieldSpec(field, on_page=page, box=tuple(int(v) for v in box)))
        pdf_signer = signers.PdfSigner(meta, signer=signer, stamp_style=style, timestamper=timestamper)
        tmp = dst.with_name(dst.name + ".part")
        try:
            with tmp.open("wb") as outf:
                pdf_signer.sign_pdf(w, output=outf)
            tmp.replace(dst)
        finally:
            tmp.unlink(missing_ok=True)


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
            sign_one(signer, f, dst, args)
            print(f"signed  {dst}")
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
                    ok = st.intact and st.valid
                    print(f"{'OK      ' if ok and st.trusted else 'INTACT  ' if ok else 'BROKEN  '} {p} | {who} | coverage={st.coverage.name} | trusted={st.trusted}")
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
    s.add_argument("--anchor", default="M.P.", help="text next to which the visible signature goes ('' = last page, bottom right)")
    s.add_argument("--reason", default="Ponuda")
    s.add_argument("--location", default="Rijeka")
    s.add_argument("--cert-label", default=None)
    s.add_argument("--tsa", default=None, help="RFC 3161 timestamp server URL (PAdES-B-T)")
    s.add_argument("--p12", default=None, help="test only: sign with a PKCS#12 file instead of the card")
    v = sub.add_parser("verify", help="validate signatures")
    v.add_argument("pdf", nargs="+")
    v.add_argument("--trust", nargs="*", default=[], help="extra trust roots (PEM/DER)")
    v.add_argument("--online", action="store_true", help="allow fetching OCSP/CRL")
    args = ap.parse_args()
    {"list": cmd_list, "sign": cmd_sign, "verify": cmd_verify}[args.cmd](args)


if __name__ == "__main__":
    main()
