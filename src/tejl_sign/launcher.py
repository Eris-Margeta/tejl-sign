"""Single entry point for the bundled macOS app (Tejl Sign.app).

    Tejl Sign            -> desktop app
    Tejl Sign mcp        -> MCP server over stdio (used by Claude / Codex)
    Tejl Sign cli ARGS   -> command line (list, sign, verify, unlock)
"""
from __future__ import annotations

import sys


def main() -> None:
    args = sys.argv[1:]
    if args[:1] == ["mcp"]:
        from .mcp_server import main as run
        sys.argv = [sys.argv[0]]
    elif args[:1] == ["cli"]:
        from .cli import main as run
        sys.argv = [sys.argv[0], *args[1:]]
    else:
        from .app import main as run
        # Finder may pass a process serial number argument; keep only real files
        sys.argv = [sys.argv[0], *[a for a in args if not a.startswith("-psn_")]]
    run()


if __name__ == "__main__":
    main()
