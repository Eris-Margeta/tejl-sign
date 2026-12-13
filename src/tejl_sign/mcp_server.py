"""tejl-sign MCP server (stdio) for Claude and Codex.

The AI can inspect PDFs, preview where the seal will go, sign and verify. It can never
see or type the eOI PIN: every signing call opens a native macOS PIN dialog that only the
person at the computer can answer. Defaults come from the desktop app's saved settings;
any argument left out of a call uses the saved value.
"""
from __future__ import annotations

from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import Image, MCPServer

from . import core
from .core import SignError
from .settings import load_settings, settings_path

mcp = MCPServer(
    "tejl-sign",
    instructions=(
        "Sign PDF documents with a PAdES electronic signature (Croatian eOI card via Certilia, "
        "or a test PKCS#12 certificate). Workflow: optionally pdf_info / preview_placement to "
        "check where the visible seal lands (default 300x96 pt, at least 240x76), then sign_pdfs, then verify_pdfs. To change a signed (locked) document: unlock_pdf, edit the unlocked copy, sign_pdfs on it. Signing a "
        "qualified signature asks the human for their PIN in a native dialog; never ask the "
        "user to tell you their PIN. Only sign documents the user asked you to sign. Signed "
        "copies go to a separate folder; sources are never overwritten."
    ),
)


def _opts(**overrides):
    return load_settings().merged(overrides)


def _abs(paths: list[str]) -> list[str]:
    return [str(Path(p).expanduser().resolve()) if "*" not in p else str(Path(p).expanduser()) for p in paths]


@mcp.tool()
def get_settings() -> dict:
    """The saved default signing settings (set in the tejl-sign desktop app) and where they live.

    placement: auto = signer's Stamp/M.P. box, else next to "M.P.", else bottom right;
    anchor = next to the `anchor` text; corner = `corner` of `page`; exact = `page` + `x`,`y`
    (top-left of the box from the page's top-left corner, in points; 72 pt = 1 inch) +
    `width` x `height`. page is 1-based, -1 = last page.
    """
    return {"settings_file": str(settings_path()), "settings": load_settings().to_dict()}


@mcp.tool()
def list_card() -> dict:
    """Card readers, the eOI card and its certificates (no PIN needed)."""
    try:
        return core.list_card(load_settings().lib)
    except SignError as e:
        return {"error": str(e)}


@mcp.tool()
def pdf_info(path: str) -> dict:
    """Page count and page sizes (points) of a PDF, to plan an exact placement."""
    return core.pdf_info(Path(path).expanduser())


@mcp.tool()
def preview_placement(
    path: str,
    placement: Literal["auto", "anchor", "corner", "exact"] | None = None,
    anchor: str | None = None,
    corner: Literal["bottom-right", "bottom-left", "top-right", "top-left"] | None = None,
    page: int | None = None,
    x: float | None = None,
    y: float | None = None,
    width: float | None = None,
    height: float | None = None,
) -> list:
    """Render the page where the seal would go, with the seal's box drawn in green.

    Nothing is signed. Arguments left out use the saved settings.
    """
    opts = _opts(placement=placement, anchor=anchor, corner=corner, page=page, x=x, y=y, width=width, height=height)
    src = Path(path).expanduser()
    cn = core.card_signer_cn(opts.lib, opts.cert_label) if opts.signature == "qualified" else None
    pno, box, how = core.find_box(src, opts, signer_cn=cn)
    png, _, (w, h) = core.render_preview(src, pno, box, max_px=1100)
    x1, y1, x2, y2 = box
    text = (f"page {pno + 1} ({w:.0f}x{h:.0f} pt), placed {how}; box from top-left: "
            f"x={x1:.0f} y={h - y2:.0f} width={x2 - x1:.0f} height={y2 - y1:.0f} pt")
    return [text, Image(data=png, format="png")]


@mcp.tool()
def sign_pdfs(
    paths: list[str],
    signature: Literal["qualified", "test"] | None = None,
    p12_path: str | None = None,
    visible: bool | None = None,
    lock: bool | None = None,
    lang: Literal["auto", "hr", "en"] | None = None,
    placement: Literal["auto", "anchor", "corner", "exact"] | None = None,
    anchor: str | None = None,
    corner: Literal["bottom-right", "bottom-left", "top-right", "top-left"] | None = None,
    page: int | None = None,
    x: float | None = None,
    y: float | None = None,
    width: float | None = None,
    height: float | None = None,
    location: str | None = None,
    reason: str | None = None,
    out_dir: str | None = None,
) -> dict:
    """Sign one or more PDFs (paths or globs) in one batch.

    signature: qualified = eOI card (the user types the PIN in a dialog that pops up on
    their screen), test = PKCS#12 test certificate (p12_path). visible: draw the eIDAS
    seal. lock: lock the PDF after signing (set false only if another party must
    countersign). out_dir: empty = a `signed` folder next to each PDF. Every argument left
    out uses the saved settings (see get_settings).
    """
    try:
        opts = _opts(signature=signature, p12_path=p12_path, visible=visible, lock=lock, lang=lang,
                     placement=placement, anchor=anchor, corner=corner, page=page, x=x, y=y,
                     width=width, height=height, location=location, reason=reason, out_dir=out_dir)
        log: list[str] = []
        results = core.sign_files(_abs(paths), opts, core.macos_secret_dialog, log=log.append)
        return {"signed": results, "log": log}
    except SignError as e:
        return {"error": str(e)}


@mcp.tool()
def verify_pdfs(paths: list[str], online: bool = False) -> dict:
    """Validate the signatures in PDFs: OK (intact and trusted), INTACT (intact, signer not
    trusted, e.g. a test certificate), BROKEN (changed after signing) or UNSIGNED."""
    try:
        return {"results": core.verify_files(_abs(paths), online=online)}
    except SignError as e:
        return {"error": str(e)}


@mcp.tool()
def unlock_pdf(path: str) -> dict:
    """Make an editable, UNSIGNED copy of a signed (locked) PDF, so its text can be changed
    and it can be signed again. The copy goes to an `unlocked` folder next to the PDF; the
    signed file is not changed. Signing that copy again (sign_pdfs with no out_dir) puts the
    new signed version back in the signed file's folder, replacing the old one. Use only when
    the user wants to change a document they signed."""
    try:
        info = core.signature_summary(Path(path).expanduser())
        r = core.unlock_pdf(Path(path).expanduser())
        r["was_locked"] = info["locked"]
        return r
    except SignError as e:
        return {"error": str(e)}


@mcp.tool()
def signature_status(path: str) -> dict:
    """Whether a PDF is signed, by whom, and whether a signature locks it (fast, no validation)."""
    return core.signature_summary(Path(path).expanduser())


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
