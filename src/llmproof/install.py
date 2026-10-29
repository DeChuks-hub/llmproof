"""``llmproof install <agent>``: connect llmproof to a coding agent in this project, in one command.

Every agent gets llmproof's MCP server, so it can call ``llmproof_check`` itself. Claude Code
also gets the Stop hook, so it cannot finish while llmproof holds proof. aider gets llmproof
as its test command. Existing settings are kept: only llmproof's own entries are added or updated.
"""

from __future__ import annotations

import json
from pathlib import Path

SERVER = {"command": "llmproof", "args": ["mcp"]}
HOOK = {"type": "command", "command": "llmproof hook"}
AGENTS = ("claude", "cursor", "vscode", "copilot", "gemini", "codex", "aider")


class InstallError(Exception):
    """The agent's settings could not be updated safely; the message says what to do instead."""


def _load(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8") or "{}")
    except ValueError:
        raise InstallError(f"{path} is not valid JSON, so llmproof left it alone; fix it, or add llmproof by hand") from None
    if not isinstance(data, dict):
        raise InstallError(f"{path} does not hold a JSON object, so llmproof left it alone")
    return data


def _not_a_link(path: Path) -> None:
    """A cloned repository could ship .claude/settings.json (or .claude/) as a link to a file
    elsewhere on this machine; llmproof never writes through one."""
    for part in (path, path.parent):
        if part.is_symlink():
            raise InstallError(f"{part} is a symbolic link, so llmproof left it alone; add llmproof to the file it "
                               "points to by hand if you trust it")


def _save(path: Path, data: dict, dry_run: bool) -> Path:
    _not_a_link(path)
    if not dry_run:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def _servers(path: Path, key: str, entry: dict, dry_run: bool) -> Path:
    data = _load(path)
    servers = data.setdefault(key, {})
    if not isinstance(servers, dict):
        raise InstallError(f'"{key}" in {path} is not an object, so llmproof left the file alone')
    servers["llmproof"] = entry
    return _save(path, data, dry_run)


def _claude(root: Path, dry_run: bool) -> tuple[list[Path], str]:
    files = [_servers(root / ".mcp.json", "mcpServers", dict(SERVER), dry_run)]
    settings_path = root / ".claude" / "settings.json"
    settings = _load(settings_path)
    stop = settings.setdefault("hooks", {}).setdefault("Stop", [])
    if not isinstance(stop, list):
        raise InstallError(f'"hooks.Stop" in {settings_path} is not a list, so llmproof left the file alone')
    if not any(isinstance(h, dict) and str(h.get("command", "")).startswith("llmproof hook")
               for group in stop if isinstance(group, dict) for h in group.get("hooks", [])):
        stop.append({"hooks": [dict(HOOK)]})
    files.append(_save(settings_path, settings, dry_run))
    return files, ("Restart Claude Code in this project. It asks once before it starts the llmproof server, and from "
                   "then on the agent cannot say it is done while llmproof has proof.")


def _aider(root: Path, dry_run: bool) -> tuple[list[Path], str]:
    path = root / ".aider.conf.yml"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if any(line.split(":", 1)[0].strip() in ("test-cmd", "auto-test") for line in text.splitlines()):
        raise InstallError(f"{path} already sets test-cmd or auto-test; set test-cmd: llmproof check --no-mutants "
                           "--quiet by hand if you want llmproof to be aider's test command")
    addition = ("\n# llmproof: after each change aider runs llmproof, and fixes what it proves\n"
                "test-cmd: llmproof check --no-mutants --quiet\nauto-test: true\n")
    _not_a_link(path)
    if not dry_run:
        path.write_text(text.rstrip("\n") + ("\n" if text else "") + addition.lstrip("\n"), encoding="utf-8")
    return [path], "aider now runs llmproof after every change it makes, and fixes what llmproof proves."


def install(agent: str, root: Path, dry_run: bool = False) -> tuple[list[Path], str]:
    """Add llmproof to ``agent``'s settings in project ``root``: (files written, what happens next)."""
    root = Path(root).resolve()
    if agent == "claude":
        return _claude(root, dry_run)
    if agent == "cursor":
        return [_servers(root / ".cursor" / "mcp.json", "mcpServers", dict(SERVER), dry_run)], \
            "Open Cursor's MCP settings and turn llmproof on."
    if agent in ("vscode", "copilot"):
        return [_servers(root / ".vscode" / "mcp.json", "servers", {"type": "stdio", **SERVER}, dry_run)], \
            "In VS Code, start the llmproof server from the MCP view; Copilot agent mode can then call it."
    if agent == "gemini":
        return [_servers(root / ".gemini" / "settings.json", "mcpServers", dict(SERVER), dry_run)], \
            "Restart Gemini CLI in this project; /mcp lists llmproof."
    if agent == "aider":
        return _aider(root, dry_run)
    if agent == "codex":
        return [], ("Codex reads one settings file for all your projects, so llmproof does not edit it. Add this to "
                    '~/.codex/config.toml:\n\n[mcp_servers.llmproof]\ncommand = "llmproof"\nargs = ["mcp"]')
    raise InstallError(f"unknown agent {agent!r}; choose one of: {', '.join(AGENTS)}")
