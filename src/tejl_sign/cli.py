"""tejl-sign command line: list / sign / verify (batch PAdES signing with the eOI card)."""
from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from . import core
from .core import SignError, SignOptions


def _secret(use_dialog: bool):
    def ask(prompt: str) -> str | None:
        if not use_dialog and sys.stdin.isatty():
            return getpass.getpass(prompt + " ")
        return core.macos_secret_dialog(prompt)
    return ask


def cmd_list(args) -> None:
    info = core.list_card(args.lib)
    print(f"library: {info['library']}")
    if not info["slots"]:
        print("no card reader found: connect the reader and insert the eOI card")
    for s in info["slots"]:
        print(f"slot: {s['slot']}")
        if not s["token"]:
            print("  (no card in this reader)")
            continue
        print(f"  token: {s['token']['label']}  serial: {s['token']['serial']}")
        for c in s["certificates"]:
            mark = "  <- signing (qualified)" if c["signing"] else ""
            print(f"  cert label={c['label']!r}: {c['subject']} | valid to {c['valid_to']}{mark}")


def cmd_sign(args) -> None:
    placement = "auto"
    if args.box:
        placement = "exact"
    elif args.anchor is not None:
        placement = "anchor" if args.anchor else "corner"
    opts = SignOptions(
        signature="test" if args.p12 else "qualified",
        p12_path=args.p12 or "",
        visible=not args.invisible,
        lock=not args.no_lock,
        lang=args.lang,
        placement=placement,
        anchor=args.anchor or "M.P.",
        location=args.location,
        reason=args.reason or "",
        cert_label=args.cert_label or "",
        tsa=args.tsa or "",
        out_dir=args.out or "",
        lib=args.lib,
    )
    if args.box:
        # legacy --box x1,y1,x2,y2 in PDF user space (origin bottom-left) on the last page
        parts = [float(v) for v in args.box.split(",")]
        if len(parts) != 4:
            raise SignError("--box must be x1,y1,x2,y2 (4 comma-separated points in PDF user space)")
        import pymupdf as fitz
        first = core.expand_pdfs(args.pdf)[0]
        with fitz.open(first) as d:
            h = d[-1].rect.height
        x1, y1, x2, y2 = parts
        opts.x, opts.y, opts.width, opts.height = x1, h - y2, x2 - x1, y2 - y1
    core.sign_files(args.pdf, opts, _secret(args.pin_dialog), log=print)
    print("done: run `verify` on the signed files")


def cmd_verify(args) -> None:
    bad = 0
    for r in core.verify_files(args.pdf, args.trust, args.online):
        if r["status"] == "UNSIGNED":
            print(f"UNSIGNED  {r['file']}")
            bad += 1
            continue
        print(f"{r['status']:<8}  {r['file']} | {r['signer']} | coverage={r['coverage']} | locked={r['locked']} | trusted={r['trusted']}")
        bad += r["status"] == "BROKEN"
    sys.exit(1 if bad else 0)


def cmd_unlock(args) -> None:
    for pat in args.pdf:
        for f in core.expand_pdfs([pat]):
            r = core.unlock_pdf(f, Path(args.out) / f.name if args.out else None)
            print(f"unlocked  {r['unlocked']}  ({r['method']}; removed {len(r['removed_signatures'])} signature(s))")


def main() -> None:
    import logging
    logging.getLogger("pyhanko").setLevel(logging.CRITICAL)  # untrusted test certs log tracebacks
    logging.getLogger("pyhanko_certvalidator").setLevel(logging.CRITICAL)
    ap = argparse.ArgumentParser(description=core.__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lib", default=core.DEFAULT_LIB, help="PKCS#11 module (Certilia middleware)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="show readers, card and certificates")
    s = sub.add_parser("sign", help="sign PDFs (one PIN for the whole batch)")
    s.add_argument("pdf", nargs="+")
    s.add_argument("--out", default=None, help="output folder (default: a 'signed' folder next to each PDF)")
    s.add_argument("--lang", choices=list(core.LANGS), default="auto", help="stamp language: auto-detect from PDF (default), hr, or en")
    s.add_argument("--anchor", default=None, help="text next to which the visible signature goes (default: signer Stamp/M.P. box, else 'M.P.', '' = bottom right)")
    s.add_argument("--box", default=None, help="explicit signature box on last page: x1,y1,x2,y2 in PDF points")
    s.add_argument("--reason", default=None, help="signature reason metadata (default: 'Qualified electronic signature' for en, 'Kvalificirani elektronički potpis' for hr)")
    s.add_argument("--location", default="Rijeka")
    s.add_argument("--cert-label", default=None)
    s.add_argument("--tsa", default=None, help="RFC 3161 timestamp server URL (PAdES-B-T)")
    s.add_argument("--no-lock", action="store_true", help="do not lock the PDF against further edits/signatures (default: locked with DocMDP P=1 + FieldMDP /All)")
    s.add_argument("--invisible", action="store_true", help="no visible seal (signature only in the PDF's signature panel)")
    s.add_argument("--pin-dialog", action="store_true", help="prompt for eOI PIN in a native macOS hidden dialog")
    s.add_argument("--p12", default=None, help="test only: sign with a PKCS#12 file instead of the card")
    v = sub.add_parser("verify", help="validate signatures")
    v.add_argument("pdf", nargs="+")
    v.add_argument("--trust", nargs="*", default=[], help="extra trust roots (PEM/DER)")
    v.add_argument("--online", action="store_true", help="allow fetching OCSP/CRL")
    u = sub.add_parser("unlock", help="editable, unsigned copy of a signed PDF (to edit, then sign again)")
    u.add_argument("pdf", nargs="+")
    u.add_argument("--out", default=None, help="output folder (default: an 'unlocked' folder next to each PDF)")
    args = ap.parse_args()
    try:
        {"list": cmd_list, "sign": cmd_sign, "verify": cmd_verify, "unlock": cmd_unlock}[args.cmd](args)
    except SignError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
