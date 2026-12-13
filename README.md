<p align="center">
  <img src="assets/icon.png" width="128" alt="Tejl Sign icon">
</p>

<h1 align="center">Tejl Sign</h1>

<p align="center">
  Sign PDFs with your Croatian <b>eOI</b> ID card on a Mac: a qualified electronic signature (PAdES, eIDAS)
  with a readable seal, from a desktop app, the command line, or Claude and Codex over MCP.
</p>

<p align="center">
  <a href="https://github.com/Eris-Margeta/tejl-sign/actions/workflows/ci.yml"><img src="https://github.com/Eris-Margeta/tejl-sign/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/platform-macOS-lightgrey" alt="macOS">
  <img src="https://img.shields.io/badge/python-3.12%2B-blue" alt="Python 3.12+">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="MIT license"></a>
</p>

<p align="center">
  <img src="assets/seal-example.png" width="600" alt="Example seal (test certificate, fictional signer)">
</p>

## Features

- **Qualified signatures with the eOI card** through the Certilia middleware. The PIN is typed by
  you, once per batch, and is never stored, logged, or shown to an AI.
- **A seal people can read**: signer, **place and time of signing** on their own highlighted line,
  certificate ID / OIB, issuer, serial, validity, algorithm, and a QR code with all of it plus the
  document's SHA-256. Croatian or English, picked from the document's language.
- **Click to place**: click where the seal's top-left corner goes; a red dashed outline shows the
  full seal before you sign. Or let it find the signer's *M.P.* / stamp box, sit next to a word,
  or go in a page corner.
- **Locked by default**: signed PDFs are certified against changes (DocMDP + FieldMDP), so any
  later edit breaks the signature. Turn it off when someone else still has to countersign.
- **Unlock for editing**: get back the exact unsigned document from a signed one, fix the text
  in the app (it reuses the document's own fonts), then sign and lock it again.
- **Works without AI**, and also as an **MCP server** for Claude Code, Claude Desktop and Codex.
- **Verify** signatures, including lock status, from the app or the CLI.

## Requirements

- **macOS** 12 or later (Apple Silicon or Intel).
- A Croatian **eOI identity card** with activated certificates, and a smart-card reader.
- **Certilia Middleware**: provides the PKCS#11 module at
  `/Applications/CertiliaMiddleware.app/Contents/pkcs11/libCertiliaPkcs11.dylib`.
- **Certilia Signer**: used to activate and manage the card's certificates.

  Both Certilia apps are available from [certilia.com](https://www.certilia.com/).
- To build from source: [uv](https://docs.astral.sh/uv/) (`brew install uv`); it installs Python
  3.12 automatically. The downloadable app needs nothing else.

You can try everything except qualified signing without a card, using a test PKCS#12 certificate.

## Install

**Download** the latest `Tejl-Sign-…-macOS-arm64.dmg` from
[Releases](https://github.com/Eris-Margeta/tejl-sign/releases/latest), open it and drag
**Tejl Sign** into **Applications**. The app is signed with a Developer ID and notarized by Apple,
and it bundles everything it needs except the Certilia apps. Builds are for Apple Silicon.

The bundled app also works as the MCP server and the command line:

```bash
"/Applications/Tejl Sign.app/Contents/MacOS/Tejl Sign" mcp            # MCP server (stdio)
"/Applications/Tejl Sign.app/Contents/MacOS/Tejl Sign" cli verify *.pdf
```

**From source** (needs [uv](https://docs.astral.sh/uv/)):

```bash
git clone https://github.com/Eris-Margeta/tejl-sign.git
cd tejl-sign
./scripts/make-mac-app.sh        # builds ~/Applications/Tejl Sign.app, running from this checkout
```

You can also run the app straight from the repo with `uv run tejl-sign-app [file.pdf …]`.

## Using the app

1. **Add PDFs**.
2. Choose **what kind of signature**: qualified (eOI card + PIN) or test certificate; visible seal
   or invisible; locked or open for countersigning; seal language.
3. Choose **where**: click the preview to put the seal's top-left corner there, or pick automatic,
   next to a text, a corner, or exact coordinates. **Location** (e.g. *Rijeka*) is required: every
   seal states where and when it was signed.
4. **Sign selected PDFs.** Signed copies go to a `signed` folder next to the originals; originals
   are never overwritten. *Save as default* keeps your settings for next time.

**Unlock for editing** makes an editable, unsigned copy of a signed PDF in an `unlocked` folder.
Signatures are incremental updates, so this is the document exactly as it was before signing.
Tick **✎ Edit text**, click any text, type the change and *Apply* (*Undo edit* steps back). Sign
the copy again and the new signed file replaces the old one.

Text edits use the document's embedded font. Embedded fonts are usually subsets, so a character
that never appeared in that font falls back to Arial / Times New Roman, and the app warns you first.

## Claude and Codex (MCP)

In the app, open **AI connections** and click *Connect* for Claude Code, Claude Desktop or Codex.
Move the app to Applications first, so the connection keeps pointing at it.
For any other MCP client, the tab shows the exact server command; it is
`"/Applications/Tejl Sign.app/Contents/MacOS/Tejl Sign" mcp` for the downloaded app, or
`uv --directory /path/to/tejl-sign run --quiet tejl-sign-mcp` from source.

Tools: `get_settings`, `list_card`, `pdf_info`, `preview_placement` (page image with the seal
outline), `sign_pdfs`, `verify_pdfs`, `signature_status`, `unlock_pdf`. Arguments you leave out
use the app's saved defaults.

**The AI never sees your PIN.** For each qualified signing, a native macOS dialog opens and only
the person at the Mac can answer it.

## Command line

```bash
uv run tejl-sign list                                    # card, certificates
uv run tejl-sign sign contracts/*.pdf --location Rijeka  # → contracts/signed/
uv run tejl-sign verify "contracts/signed/*.pdf"
uv run tejl-sign unlock contracts/signed/offer.pdf       # → contracts/signed/unlocked/
```

| Option | Meaning |
| --- | --- |
| `--location` | Place of signing shown on the seal (required, default `Rijeka`) |
| `--lang {auto,hr,en}` | Seal language |
| `--anchor TEXT` | Place the seal next to this text (default `M.P.`) |
| `--box x1,y1,x2,y2` | Exact box in PDF points |
| `--invisible` | No visible seal |
| `--no-lock` | Allow later countersignatures |
| `--tsa URL` | RFC 3161 timestamp (PAdES-B-T) |
| `--cert-label` | Pick a certificate on the card by label |
| `--pin-dialog` | Ask for the PIN in a native macOS dialog |
| `--p12 FILE` | Test certificate instead of the card (seal says TEST) |
| `verify --online` | Check revocation with OCSP / CRL |

## Development

```bash
uv sync
uv run pytest            # uses a throwaway test certificate; no card needed
uvx ruff check src scripts tests
uv run python scripts/make-icon.py   # regenerate assets/icon.png and the .icns
```

### Releasing

`scripts/build-release.sh` builds the standalone app with PyInstaller, signs every binary with
the hardened runtime and your **Developer ID Application** certificate, notarizes and staples the
app and the DMG, and writes `dist/Tejl-Sign-<version>-macOS-<arch>.dmg`. The script's header
lists the one-time setup (certificate and `notarytool` credentials). `--adhoc` makes an unsigned
local test build; CI builds one on every push. Then:

```bash
gh release create v0.1.0 dist/Tejl-Sign-0.1.0-macOS-arm64.dmg* --title "Tejl Sign 0.1.0" --generate-notes
```

Settings live in `~/Library/Application Support/tejl-sign/settings.json` (override the folder
with `TEJL_SIGN_CONFIG_DIR`). See [SECURITY.md](SECURITY.md) for how the PIN is handled.

Not affiliated with AKD, Certilia or the Government of Croatia.

## License

[MIT](LICENSE)
