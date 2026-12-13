# Security

## How the PIN is handled

- The eOI PIN is typed only by the person at the Mac: in the app's PIN dialog, a native macOS
  hidden-input dialog, the terminal, or the card reader's PIN pad.
- It is passed straight to the card through the Certilia PKCS#11 module, used for one batch,
  and never written to disk, logged, or sent anywhere.
- The MCP server never accepts a PIN as a tool argument. When Claude or Codex asks to sign, a
  native macOS dialog opens on the Mac and the person there types the PIN. The AI never sees it.
- Settings (`~/Library/Application Support/tejl-sign/settings.json`) hold only placement and
  seal preferences.

## Reporting a vulnerability

Please report security issues privately through
[GitHub security advisories](https://github.com/Eris-Margeta/tejl-sign/security/advisories/new)
rather than a public issue.
