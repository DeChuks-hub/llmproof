# Changelog

## 0.1.0 (not released yet)

First version, for Python projects.

- `llmproof check` gives one verdict:
  - **PROVEN:** failing tests.
  - **HELD:** no proof, and exactly how much was tried.
  - **STOPPED:** the check could not run, and why.
- It finds these, each with a pytest file that llmproof has run twice in fresh processes:
  - behaviour changes against the base commit;
  - crashes and wrong return types in new functions;
  - new tests that can't fail;
  - planted bugs your tests miss.
- Intent comes from `--intent`, the commit messages, the pull request, or the agent's task. A behaviour change in a function the intent names is listed, but not counted.
- Every breaking input is shrunk, and each finding names the changed line it runs.
- `--json` gives a fix packet per finding.
- `llmproof review` is the same check, advisory, with `--markdown` for pull-request comments.
- Secret-looking environment variables never reach the code under test.
- `llmproof demo` runs the whole loop on a bundled project, with no API key and no network.
- `llmproof mcp` is a Model Context Protocol server for coding agents.
- `llmproof hook` is a Claude Code Stop hook: the agent can't finish while llmproof has proof.
