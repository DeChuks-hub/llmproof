"""`llmproof install <agent>` and the Claude Code plugin files."""

from __future__ import annotations

import json
import pathlib

import pytest

from llmproof import cli
from llmproof.install import InstallError, install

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
    assert commands == ["make lint", "llmproof hook"]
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
    assert "test-cmd: llmproof check --no-mutants --quiet" in (tmp_path / ".aider.conf.yml").read_text()
    with pytest.raises(InstallError, match="already sets test-cmd"):
        install("aider", tmp_path)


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


def test_the_plugin_ships_the_hook_the_server_and_the_skill():
    plugin = ROOT / "plugin"
    manifest = json.loads((plugin / ".claude-plugin" / "plugin.json").read_text())
    assert manifest["name"] == "llmproof" and manifest["license"] == "MIT"
    hooks = json.loads((plugin / "hooks" / "hooks.json").read_text())
    assert hooks["hooks"]["Stop"][0]["hooks"][0]["command"] == "llmproof hook"
    assert json.loads((plugin / ".mcp.json").read_text())["mcpServers"]["llmproof"]["args"] == ["mcp"]
    assert (plugin / "skills" / "proof-gate" / "SKILL.md").read_text().startswith("---\nname: proof-gate")
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    assert market["plugins"][0]["source"] == "./plugin"
