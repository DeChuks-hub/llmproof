"""`llmproof install <agent>` and the Claude Code plugin files."""

from __future__ import annotations

import json
import os
import pathlib

import pytest

from llmproof import cli
from llmproof.install import InstallError, install, uninstall

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_claude_gets_the_mcp_server_and_the_stop_hook_without_losing_settings(tmp_path):
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"model": "opus", "hooks": {"Stop": [{"hooks": [{"type": "command",
                                                                                     "command": "make lint"}]}]}}))
    install("claude", tmp_path)
    install("claude", tmp_path)  # a second run changes nothing
    data = json.loads(settings.read_text())
    assert data["model"] == "opus"
    commands = [h["command"] for group in data["hooks"]["Stop"] for h in group["hooks"]]
    assert commands == ["make lint", "llmproof hook", "llmproof hook --wake"]
    assert json.loads((tmp_path / ".mcp.json").read_text()) == {"mcpServers": {"llmproof": {"command": "llmproof",
                                                                                            "args": ["mcp"]}}}


@pytest.mark.parametrize("agent, file, key", [("cursor", ".cursor/mcp.json", "mcpServers"),
                                              ("vscode", ".vscode/mcp.json", "servers"),
                                              ("gemini", ".gemini/settings.json", "mcpServers")])
def test_other_agents_get_the_mcp_server(tmp_path, agent, file, key):
    install(agent, tmp_path)
    assert json.loads((tmp_path / file).read_text())[key]["llmproof"]["args"] == ["mcp"]


def test_aider_runs_llmproof_as_its_test_command_but_never_overrides_one(tmp_path):
    install("aider", tmp_path)
    conf = tmp_path / ".aider.conf.yml"
    assert "test-cmd: llmproof check --no-mutants --quiet" in conf.read_text()
    once = conf.read_bytes()
    install("aider", tmp_path)  # llmproof's own test command, again: nothing changes
    assert conf.read_bytes() == once
    conf.write_text("test-cmd: make test\n")  # yours
    with pytest.raises(InstallError, match="already sets test-cmd"):
        install("aider", tmp_path)
    assert conf.read_text() == "test-cmd: make test\n"


def test_broken_settings_are_left_alone(tmp_path, capsys):
    (tmp_path / ".cursor").mkdir()
    (tmp_path / ".cursor" / "mcp.json").write_text("{ not json")
    assert cli.main(["install", "cursor", "--path", str(tmp_path)]) == 2
    assert "not valid JSON" in capsys.readouterr().err
    assert (tmp_path / ".cursor" / "mcp.json").read_text() == "{ not json"


def test_dry_run_and_codex_change_nothing(tmp_path, capsys):
    assert cli.main(["install", "claude", "--path", str(tmp_path), "--dry-run"]) == 0
    assert "would update" in capsys.readouterr().out and not any(tmp_path.iterdir())
    files, next_step = install("codex", tmp_path)
    assert files == [] and "[mcp_servers.llmproof]" in next_step


def test_the_benchmark_summary_counts_catches_and_false_alarms(monkeypatch):
    if not (ROOT / "benchmarks" / "bench.py").exists():
        pytest.skip("the source archive has no benchmarks")
    monkeypatch.syspath_prepend(str(ROOT / "benchmarks"))
    import bench

    summary = bench.summarize([
        {"expected": "buggy", "verdict": "proven", "seconds": 10.0},
        {"expected": "buggy", "verdict": "held", "seconds": 20.0},
        {"expected": "correct", "verdict": "proven", "seconds": 30.0},
        {"expected": "correct", "verdict": "stopped"},
    ])
    assert "buggy patches proven wrong: 1 of 2" in summary
    assert "false alarms on correct patches: 1 of 2" in summary
    assert "median 20.0s" in summary and "1 did not finish" in summary


def test_claude_gets_a_stop_hook_that_never_keeps_it_waiting_and_one_that_wakes_it_with_later_proof(tmp_path):
    # The hook answers within its budget; the second entry runs in the background (Claude Code's asyncRewake) and
    # wakes the agent if the check finds proof after that. A project that has the first only gets the second.
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "llmproof hook"}]}]}}))
    install("claude", tmp_path)
    install("claude", tmp_path)
    stop = json.loads(settings.read_text())["hooks"]["Stop"]
    assert stop == [{"hooks": [{"type": "command", "command": "llmproof hook"},
                               {"type": "command", "command": "llmproof hook --wake", "asyncRewake": True}]}]
    uninstall("claude", tmp_path)
    assert not settings.exists() or "llmproof" not in settings.read_text()


def test_the_plugin_ships_the_hook_the_server_and_the_skill():
    plugin = ROOT / "plugin"
    if not plugin.exists():
        pytest.skip("the source archive has no plugin")
    manifest = json.loads((plugin / ".claude-plugin" / "plugin.json").read_text())
    assert manifest["name"] == "llmproof" and manifest["license"] == "MIT"
    hooks = json.loads((plugin / "hooks" / "hooks.json").read_text())
    assert hooks["hooks"]["Stop"][0]["hooks"][0]["command"] == "llmproof hook"
    wake = hooks["hooks"]["Stop"][0]["hooks"][1]
    assert wake["command"] == "llmproof hook --wake" and wake["asyncRewake"] is True
    assert json.loads((plugin / ".mcp.json").read_text())["mcpServers"]["llmproof"]["args"] == ["mcp"]
    assert (plugin / "skills" / "proof-gate" / "SKILL.md").read_text().startswith("---\nname: proof-gate")
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    assert market["plugins"][0]["source"] == "./plugin"


# T9: install edits the files of the agents you use: whole or not at all, with a backup, the same however often it
# runs, never giving anything more permissions, and undone by uninstall.

YOURS = {"model": "opus", "permissions": {"allow": ["Bash(make lint)"], "deny": ["Read(.env)"]},
         "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "make lint"}]}],
                   "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "audit"}]}]}}


def _settings(tmp_path):
    path = tmp_path / ".claude" / "settings.json"
    path.parent.mkdir()
    original = json.dumps(YOURS, indent=4)
    path.write_text(original, encoding="utf-8")
    (tmp_path / ".mcp.json").write_text(json.dumps({"mcpServers": {"db": {"command": "db-mcp"}}}), encoding="utf-8")
    return path, original


def test_installing_twice_changes_nothing_keeps_a_backup_and_gives_nothing_more_permission(tmp_path):
    settings, original = _settings(tmp_path)
    install("claude", tmp_path)
    once = settings.read_bytes()
    install("claude", tmp_path)
    assert settings.read_bytes() == once
    data = json.loads(once)
    assert data["permissions"] == YOURS["permissions"] and data["model"] == "opus"
    assert data["hooks"]["PreToolUse"] == YOURS["hooks"]["PreToolUse"]
    backup = tmp_path / ".llmproof" / "backups" / ".claude" / "settings.json"
    assert backup.read_text(encoding="utf-8") == original  # what the file held before llmproof first changed it


def test_an_install_that_fails_halfway_leaves_your_settings_as_they_were(tmp_path, monkeypatch):
    settings, original = _settings(tmp_path)

    def interrupted(src, dst):
        raise OSError("the disk filled up")

    monkeypatch.setattr(os, "replace", interrupted)
    with pytest.raises(OSError):
        install("claude", tmp_path)
    assert settings.read_text(encoding="utf-8") == original
    assert sorted(p.name for p in settings.parent.iterdir()) == ["settings.json"]  # no half-written file left


@pytest.mark.parametrize("agent", ["claude", "cursor", "vscode", "gemini", "aider"])
def test_uninstall_takes_out_only_what_install_put_in(tmp_path, agent):
    settings, original = _settings(tmp_path)
    before = {p.relative_to(tmp_path).as_posix(): p.read_text(encoding="utf-8")
              for p in tmp_path.rglob("*") if p.is_file()}
    install(agent, tmp_path)
    uninstall(agent, tmp_path)
    after = {p.relative_to(tmp_path).as_posix(): p.read_text(encoding="utf-8")
             for p in tmp_path.rglob("*") if p.is_file() and ".llmproof" not in p.parts}
    assert {k: json.loads(v) if k.endswith(".json") else v for k, v in after.items()} == \
        {k: json.loads(v) if k.endswith(".json") else v for k, v in before.items()}


def test_uninstall_on_the_command_line(tmp_path, capsys):
    install("claude", tmp_path)
    assert cli.main(["uninstall", "claude", "--path", str(tmp_path)]) == 0
    # a project that had no settings has none again, not files that hold nothing
    assert not (tmp_path / ".claude").exists() and not (tmp_path / ".mcp.json").exists()


@pytest.mark.skipif(os.name != "nt", reason="junctions are Windows's; symbolic links are tested in test_hardening")
def test_install_never_writes_through_a_junction(tmp_path):
    import _winapi

    elsewhere = tmp_path / "home-config"
    elsewhere.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    _winapi.CreateJunction(str(elsewhere), str(project / ".claude"))
    with pytest.raises(InstallError, match="junction"):
        install("claude", project)
    assert not any(elsewhere.iterdir())


@pytest.mark.parametrize("content, says", [("[1, 2]", "does not hold a JSON object"),
                                           ('{"mcpServers": []}', '"mcpServers" in')])
def test_a_config_not_shaped_as_its_agent_reads_it_is_left_exactly_as_it_was(tmp_path, content, says):
    # G4: llmproof edits a file it can read as the agent does, or none; it never guesses at someone else's format.
    path = tmp_path / ".cursor" / "mcp.json"
    path.parent.mkdir()
    path.write_text(content)
    with pytest.raises(InstallError, match=says):
        install("cursor", tmp_path)
    assert path.read_text() == content


def test_a_claude_stop_hook_list_that_is_not_a_list_is_left_as_it_was(tmp_path):
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text('{"hooks": {"Stop": {"mine": 1}}}')
    with pytest.raises(InstallError, match='"hooks.Stop"'):
        install("claude", tmp_path)
    assert settings.read_text() == '{"hooks": {"Stop": {"mine": 1}}}'


def test_uninstall_keeps_a_hook_that_shares_llmproofs_group_and_changes_nothing_where_llmproof_never_was(tmp_path):
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir()
    lint = {"type": "command", "command": "make lint"}
    settings.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [lint, {"type": "command", "command": "llmproof hook"}]}]}}))
    uninstall("claude", tmp_path)
    assert json.loads(settings.read_text())["hooks"]["Stop"] == [{"hooks": [lint]}]  # yours stays, in its group
    for content in ('{"model": "opus"}', json.dumps({"hooks": {"Stop": [{"hooks": [lint]}]}})):
        settings.write_text(content)
        uninstall("claude", tmp_path)
        assert settings.read_text() == content
    (tmp_path / ".cursor").mkdir()
    (tmp_path / ".cursor" / "mcp.json").write_text('{"mcpServers": {"other": {}}}')
    uninstall("cursor", tmp_path)
    assert (tmp_path / ".cursor" / "mcp.json").read_text() == '{"mcpServers": {"other": {}}}'
    uninstall("aider", tmp_path)
    assert not (tmp_path / ".aider.conf.yml").exists()
    assert uninstall("codex", tmp_path)[0] == []  # llmproof never edits Codex's file, so it has nothing to take out
    with pytest.raises(InstallError, match="unknown agent 'emacs'"):
        install("emacs", tmp_path)
