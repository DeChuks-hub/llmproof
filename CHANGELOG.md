# Changelog

## 0.1.0 (not released yet)

First version, for Python projects.

- `llmproof check` finds behaviour changes against the base commit. In new functions it also finds crashes and wrong return types. And it finds planted bugs your tests miss. Each finding comes with a failing pytest file that has been run to prove it.
- `llmproof demo` runs the whole loop on a bundled project, with no API key and no network.
- `llmproof mcp` is a Model Context Protocol server for coding agents.
- `llmproof hook` is a Claude Code Stop hook: the agent can't finish while llmproof has proof.
