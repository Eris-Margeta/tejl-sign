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

```
uv run tejl_sign.py list
uv run tejl_sign.py sign path/to/*.pdf --out path/to/signed --location Rijeka
uv run tejl_sign.py verify "path/to/signed/*.pdf"
```

Options: `--lang {auto,hr,en}`, `--anchor TEXT`, `--box x1,y1,x2,y2`, `--reason`, `--cert-label`,
`--no-lock`, `--pin-dialog`, `--tsa URL` (RFC 3161 timestamp, PAdES-B-T), `--p12 FILE` (tests
only, marks the stamp TESTNI / TEST), `verify --online` (OCSP/CRL).

Tested 24.11.2026 with a throwaway test certificate: sign + verify OK, one flipped byte → BROKEN.
Real card 24.11.2026 (AkdEidGen2, ECDSA P-384): 4 bid PDFs signed, verify OK, trusted. The middleware drops the login before C_SignInit and logs out after each signature, so each document is signed in its own fresh logged-in session.
