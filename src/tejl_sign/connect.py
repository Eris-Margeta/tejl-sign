"""Register the tejl-sign MCP server with Claude Code, Claude Desktop and Codex."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

NAME = "tejl-sign"
PROJECT_DIR = Path(__file__).resolve().parents[2]


def server_command() -> tuple[str, list[str]]:
    if getattr(sys, "frozen", False):  # running from the bundled Tejl Sign.app
        return sys.executable, ["mcp"]
    uv = shutil.which("uv") or next((p for p in ("/opt/homebrew/bin/uv", "/usr/local/bin/uv", str(Path.home() / ".local/bin/uv")) if Path(p).exists()), "uv")
    return uv, ["--directory", str(PROJECT_DIR), "run", "--quiet", "tejl-sign-mcp"]


def _not_installed() -> str | None:
    """The bundled app must sit at a stable path before an AI client can be pointed at it."""
    exe = sys.executable if getattr(sys, "frozen", False) else ""
    if "/AppTranslocation/" in exe or exe.startswith("/Volumes/"):
        return "move Tejl Sign to the Applications folder first, open it from there, then connect"
    return None


def _find(cli: str) -> str | None:
    return shutil.which(cli) or next(
        (p for p in (str(Path.home() / ".local/bin" / cli), f"/opt/homebrew/bin/{cli}", f"/usr/local/bin/{cli}") if Path(p).exists()),
        None,
    )


# ---- Claude Code ----

def claude_code_status() -> str:
    cli = _find("claude")
    if not cli:
        return "Claude Code CLI not found"
    r = subprocess.run([cli, "mcp", "get", NAME], capture_output=True, text=True)
    return "connected" if r.returncode == 0 else "not connected"


def connect_claude_code() -> str:
    if msg := _not_installed():
        return msg
    cli = _find("claude")
    if not cli:
        return "Claude Code CLI not found (install it, then try again)"
    cmd, args = server_command()
    subprocess.run([cli, "mcp", "remove", "--scope", "user", NAME], capture_output=True, text=True)
    r = subprocess.run([cli, "mcp", "add", "--scope", "user", NAME, "--", cmd, *args], capture_output=True, text=True)
    return "connected (restart open Claude Code sessions)" if r.returncode == 0 else f"failed: {r.stderr.strip() or r.stdout.strip()}"


# ---- Claude Desktop ----

def claude_desktop_config() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/Claude/claude_desktop_config.json"
    return Path.home() / ".config/Claude/claude_desktop_config.json"


def claude_desktop_status() -> str:
    p = claude_desktop_config()
    try:
        return "connected" if NAME in json.loads(p.read_text()).get("mcpServers", {}) else "not connected"
    except (OSError, ValueError):
        return "not connected"


def connect_claude_desktop() -> str:
    if msg := _not_installed():
        return msg
    p = claude_desktop_config()
    if not p.parent.exists():
        return "Claude Desktop not found"
    try:
        data = json.loads(p.read_text()) if p.exists() else {}
    except ValueError:
        return f"failed: {p} is not valid JSON; fix it first"
    cmd, args = server_command()
    data.setdefault("mcpServers", {})[NAME] = {"command": cmd, "args": args}
    if p.exists():
        shutil.copy2(p, p.with_suffix(".json.bak"))
    p.write_text(json.dumps(data, indent=2))
    return "connected (quit and reopen Claude Desktop)"


# ---- Codex ----

def codex_config() -> Path:
    return Path.home() / ".codex" / "config.toml"


_SECTION = re.compile(r'(?ms)^\[mcp_servers\.("?)tejl-sign\1\]\n.*?(?=^\[|\Z)')


def codex_status() -> str:
    p = codex_config()
    return "connected" if p.exists() and _SECTION.search(p.read_text()) else "not connected"


def connect_codex() -> str:
    if msg := _not_installed():
        return msg
    cmd, args = server_command()
    # Written directly (not `codex mcp add`) so the long PIN wait gets a generous tool timeout.
    p = codex_config()
    p.parent.mkdir(parents=True, exist_ok=True)
    text = p.read_text() if p.exists() else ""
    if text:
        shutil.copy2(p, p.with_suffix(".toml.bak"))
    text = _SECTION.sub("", text).rstrip()
    block = (f'[mcp_servers.{NAME}]\ncommand = {json.dumps(cmd)}\n'
             f'args = [{", ".join(json.dumps(a) for a in args)}]\n'
             'startup_timeout_sec = 30\ntool_timeout_sec = 600\n')
    p.write_text((text + "\n\n" if text else "") + block)
    return "connected (restart Codex)" + ("" if _find("codex") else "; Codex itself is not installed yet")


TARGETS = {
    "Claude Code": (claude_code_status, connect_claude_code),
    "Claude Desktop": (claude_desktop_status, connect_claude_desktop),
    "Codex": (codex_status, connect_codex),
}
