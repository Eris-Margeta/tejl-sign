# tejl-sign

Batch PAdES signing of final PDFs with the Croatian eOI card through the Certilia middleware
(`/Applications/CertiliaMiddleware.app/Contents/pkcs11/libCertiliaPkcs11.dylib`).

- One card session per batch: the PIN is typed once by the signer, in the terminal (or in a native
  macOS hidden dialog when invoked non-interactively) or on the reader's PIN pad. It is never
  stored or logged. A qualified signature cannot be automated past the PIN; that is the point of it.
- The signing (non-repudiation) certificate is chosen automatically; `list` shows both
  certificates on the card.
- Stamp language switches automatically between Croatian (`hr`) and English (`en`) based on the
  PDF's text (`--lang auto` by default; override with `--lang en` or `--lang hr`).
- Each PDF gets a visible eIDAS / Certilia-style signature seal with a scannable QR code and full
  X.509 certificate metadata (signer CN, Subject ID / OIB, signing date & time, location, issuer
  CA, certificate serial number, validity period, algorithm, and document SHA-256), placed cleanly
  in the signer's signature column on two-column offers and agreements, else above `--anchor`
  (default `M.P.`), else bottom right of the last page. Output goes to a separate folder; sources
  are never overwritten.
- Signed PDFs are **locked against further edits** by default (`DocMDP P=1 / NO_CHANGES`
  certification + `FieldMDP /Lock /All`); any later change breaks the signature (`verify` shows
  `BROKEN` and prints `locked=True` when locked). Pass `--no-lock` only when another party still
  needs to add a digital countersignature afterwards.

## Desktop app (works without AI)

```
./scripts/make-mac-app.sh        # builds ~/Applications/Tejl Sign.app (double-click to open)
uv run tejl-sign-app [file.pdf…] # or run it straight from the repo
```

Add PDFs, choose **what kind of signature** (qualified eOI card with PIN, or test PKCS#12; visible
seal or invisible; locked or open for countersigning; seal language) and **where to sign**:
automatic (signer's Stamp / M.P. box), next to a text, a page corner, or an exact position (page,
X/Y from the top-left in points, W/H). Click on the preview to put the seal's top-left corner there;
a red dashed outline shows where the full seal will be. Every seal states the place (location is
required) and the date and time of signing on its own highlighted line. *Save as
default* stores the settings in `~/Library/Application Support/tejl-sign/settings.json`; the MCP
server uses the same defaults.

**Unlock for editing** (also `uv run tejl-sign unlock FILE.pdf`, MCP `unlock_pdf`): makes an
editable, unsigned copy of a signed / locked PDF in an `unlocked` folder next to it. Signatures are
incremental updates, so the copy is the document exactly as it was before signing (byte for byte);
a PDF signed in its very first revision gets its signature fields and lock stripped instead. Edit
the copy (*Open in PDF editor*), then sign it again: with no output folder set, the new signed
version goes back to the signed file's folder and replaces the old one. The signed file itself is
never changed by unlocking.

**Edit text in the app**: tick **✎ Edit text** above the preview, click any piece of text, type
the new text (or *Delete text*) and *Apply*; *Undo edit* steps back. A signed file is first
unlocked into an editable copy. New text is written with the document's own embedded font, so it
looks the same; any character that never appears in the document in that font cannot be drawn
with it (embedded fonts are subsets), and the dialog warns before that piece falls back to
Arial / Times New Roman. Edits are single text runs (one line, one font), meant for small fixes.

## Claude / Codex (MCP)

The app's **AI connections** tab registers the `tejl-sign` MCP server (stdio) with Claude Code
(`claude mcp add --scope user`), Claude Desktop (`claude_desktop_config.json`) and Codex
(`~/.codex/config.toml`). Manual command for any MCP client:

```
uv --directory /path/to/tejl-sign run --quiet tejl-sign-mcp
```

Tools: `get_settings`, `list_card`, `pdf_info`, `preview_placement` (page image with the seal box),
`sign_pdfs`, `verify_pdfs`, `signature_status`, `unlock_pdf`. Arguments left out use the saved defaults. The AI never sees the PIN:
each qualified signing opens a native macOS PIN dialog that only the person at the Mac answers.

## CLI

```
uv run tejl-sign list
uv run tejl-sign sign path/to/*.pdf --out path/to/signed --location Rijeka
uv run tejl-sign verify "path/to/signed/*.pdf"
```

Options: `--lang {auto,hr,en}`, `--anchor TEXT`, `--box x1,y1,x2,y2`, `--reason`, `--cert-label`,
`--no-lock`, `--invisible`, `--pin-dialog`, `--tsa URL` (RFC 3161 timestamp, PAdES-B-T), `--p12 FILE`
(tests only, marks the stamp TESTNI / TEST), `verify --online` (OCSP/CRL).

Tested 24.11.2026 with a throwaway test certificate: sign + verify OK, one flipped byte → BROKEN.
Real card 24.11.2026 (AkdEidGen2, ECDSA P-384): 4 bid PDFs signed, verify OK, trusted. The middleware drops the login before C_SignInit and logs out after each signature, so each document is signed in its own fresh logged-in session.
