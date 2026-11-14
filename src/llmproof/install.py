"""``llmproof install <agent>``: connect llmproof to a coding agent in this project, in one command.

Every agent gets llmproof's MCP server, so it can call ``llmproof_check`` itself. Claude Code
also gets the Stop hook, so it cannot finish while llmproof holds proof. aider gets llmproof
as its test command. Existing settings are kept: only llmproof's own entries are added or updated,
and ``llmproof uninstall <agent>`` takes out exactly those.

Each file is written whole or not at all, keeps its permissions, and is never written through a
link. Before llmproof first changes one, a copy of it goes to .llmproof/backups. Installing again
changes nothing, and nothing ever gets more permissions than it had.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

from . import sandbox

SERVER = {"command": "llmproof", "args": ["mcp"]}
HOOK = {"type": "command", "command": "llmproof hook"}
# Beside it, in the background: wakes the agent with proof the hook could not wait for (hook.py).
WAKE = {"type": "command", "command": "llmproof hook --wake", "asyncRewake": True}
AGENTS = ("claude", "cursor", "vscode", "copilot", "gemini", "codex", "aider")
AIDER = ("# llmproof: after each change aider runs llmproof, and fixes what it proves\n"
         "test-cmd: llmproof check --no-mutants --quiet\nauto-test: true\n")
_SERVER_FILES = {"cursor": (".cursor/mcp.json", "mcpServers"), "vscode": (".vscode/mcp.json", "servers"),
                 "copilot": (".vscode/mcp.json", "servers"), "gemini": (".gemini/settings.json", "mcpServers")}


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


def _not_a_link(root: Path, path: Path) -> None:
    """A cloned repository could ship .claude/settings.json (or .claude/) as a link, or on Windows a
    junction, to a file elsewhere on this machine; llmproof never writes through one."""
    for part in (path, *path.parents):
        if part == root:
            return
        if sandbox.is_link(part):
            raise InstallError(f"{part} is a symbolic link or a junction, so llmproof left it alone; add llmproof "
                               "to the file it points to by hand if you trust it")


def _write(root: Path, path: Path, text: str | None, dry_run: bool) -> Path:
    """Give ``path`` this text (None: remove it), whole or not at all, keeping a copy of what it held."""
    _not_a_link(root, path)
    old = path.read_text(encoding="utf-8") if path.exists() else None
    if dry_run or old == text:
        return path
    if old is not None:
        backup = sandbox.own_folder(root, ".llmproof") / "backups" / path.relative_to(root)
        if not backup.exists():  # what the file held before llmproof first changed it
            sandbox.write_own(backup, old)
    if text is None:
        path.unlink()
        if not any(path.parent.iterdir()) and path.parent != root:
            path.parent.rmdir()  # a folder install made for this file alone
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        if old is not None:
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def _json(data: dict) -> str:
    return json.dumps(data, indent=2) + "\n"


def _servers(root: Path, path: Path, key: str, entry: dict, dry_run: bool) -> Path:
    data = _load(path)
    servers = data.setdefault(key, {})
    if not isinstance(servers, dict):
        raise InstallError(f'"{key}" in {path} is not an object, so llmproof left the file alone')
    servers["llmproof"] = entry
    return _write(root, path, _json(data), dry_run)


def _drop_server(root: Path, path: Path, key: str, dry_run: bool) -> Path:
    data = _load(path)
    servers = data.get(key)
    if not isinstance(servers, dict) or "llmproof" not in servers:
        return path
    del servers["llmproof"]
    return _write(root, path, None if data == {key: {}} else _json(data), dry_run)


def _is_ours(hook) -> bool:
    return isinstance(hook, dict) and str(hook.get("command", "")).startswith("llmproof hook")


def _claude(root: Path, dry_run: bool) -> tuple[list[Path], str]:
    files = [_servers(root, root / ".mcp.json", "mcpServers", dict(SERVER), dry_run)]
    settings_path = root / ".claude" / "settings.json"
    settings = _load(settings_path)
    stop = settings.setdefault("hooks", {}).setdefault("Stop", [])
    if not isinstance(stop, list):
        raise InstallError(f'"hooks.Stop" in {settings_path} is not a list, so llmproof left the file alone')
    ours = [g for g in stop if isinstance(g, dict) and isinstance(g.get("hooks"), list)
            and any(_is_ours(h) for h in g["hooks"])]
    if not ours:
        stop.append({"hooks": [dict(HOOK), dict(WAKE)]})
    elif not any(isinstance(h, dict) and h.get("command") == WAKE["command"] for g in ours for h in g["hooks"]):
        ours[0]["hooks"].append(dict(WAKE))  # installed before the hook could wake the agent
    files.append(_write(root, settings_path, _json(settings), dry_run))
    return files, ("Restart Claude Code in this project. It asks once before it starts the llmproof server, and from "
                   "then on the agent cannot say it is done while llmproof has proof.")


def _unclaude(root: Path, dry_run: bool) -> list[Path]:
    files = [_drop_server(root, root / ".mcp.json", "mcpServers", dry_run)]
    settings_path = root / ".claude" / "settings.json"
    settings = _load(settings_path)
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return files
    stop = hooks.get("Stop")
    if not isinstance(stop, list) or not any(_is_ours(h) for g in stop if isinstance(g, dict) for h in g.get("hooks", [])):
        return files
    kept = []
    for group in stop:
        inner = group.get("hooks") if isinstance(group, dict) else None
        if isinstance(inner, list) and any(_is_ours(h) for h in inner):
            inner = [h for h in inner if not _is_ours(h)]
            if not inner:
                continue  # a group that held only llmproof's hook
            group = dict(group, hooks=inner)
        kept.append(group)
    if kept:
        hooks["Stop"] = kept
    else:
        del hooks["Stop"]
        if not hooks:
            del settings["hooks"]
    files.append(_write(root, settings_path, _json(settings) if settings else None, dry_run))
    return files


def _aider(root: Path, dry_run: bool) -> tuple[list[Path], str]:
    path = root / ".aider.conf.yml"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if AIDER not in text:
        if any(line.split(":", 1)[0].strip() in ("test-cmd", "auto-test") for line in text.splitlines()):
            raise InstallError(f"{path} already sets test-cmd or auto-test; set test-cmd: llmproof check --no-mutants "
                               "--quiet by hand if you want llmproof to be aider's test command")
        text = text.rstrip("\n") + ("\n" if text else "") + AIDER
    return [_write(root, path, text, dry_run)], "aider now runs llmproof after every change it makes, and fixes what llmproof proves."


def _unaider(root: Path, dry_run: bool) -> list[Path]:
    path = root / ".aider.conf.yml"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if AIDER not in text:
        return [path]
    left = text.replace(AIDER, "").rstrip("\n")
    return [_write(root, path, left + "\n" if left else None, dry_run)]


def install(agent: str, root: Path, dry_run: bool = False) -> tuple[list[Path], str]:
    """Add llmproof to ``agent``'s settings in project ``root``: (files written, what happens next)."""
    root = Path(root).resolve()
    if agent == "claude":
        return _claude(root, dry_run)
    if agent in _SERVER_FILES:
        rel, key = _SERVER_FILES[agent]
        entry = {"type": "stdio", **SERVER} if key == "servers" else dict(SERVER)
        steps = {"cursor": "Open Cursor's MCP settings and turn llmproof on.",
                 "gemini": "Restart Gemini CLI in this project; /mcp lists llmproof."}
        return [_servers(root, root / rel, key, entry, dry_run)], steps.get(
            agent, "In VS Code, start the llmproof server from the MCP view; Copilot agent mode can then call it.")
    if agent == "aider":
        return _aider(root, dry_run)
    if agent == "codex":
        return [], ("Codex reads one settings file for all your projects, so llmproof does not edit it. Add this to "
                    '~/.codex/config.toml:\n\n[mcp_servers.llmproof]\ncommand = "llmproof"\nargs = ["mcp"]')
    raise InstallError(f"unknown agent {agent!r}; choose one of: {', '.join(AGENTS)}")


def uninstall(agent: str, root: Path, dry_run: bool = False) -> tuple[list[Path], str]:
    """Take out of ``agent``'s settings what install put in, and nothing else: (files written, a note)."""
    root = Path(root).resolve()
    if agent == "claude":
        return _unclaude(root, dry_run), "Restart Claude Code in this project."
    if agent in _SERVER_FILES:
        rel, key = _SERVER_FILES[agent]
        return [_drop_server(root, root / rel, key, dry_run)], "llmproof is no longer in this agent's settings."
    if agent == "aider":
        return _unaider(root, dry_run), "aider no longer runs llmproof."
    if agent == "codex":
        return [], "Take [mcp_servers.llmproof] out of ~/.codex/config.toml, if you added it."
    raise InstallError(f"unknown agent {agent!r}; choose one of: {', '.join(AGENTS)}")
