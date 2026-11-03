# llmproof for VS Code

**Proof, not opinions, for AI-written code.** This extension runs [llmproof](https://github.com/DeChuks-hub/llmproof) on your change and shows each finding where it happens: a problem at the line the breaking input runs, with a quick fix that opens the test proving it.

- **llmproof: Check this change** runs `llmproof check` on the workspace. The status bar shows the verdict: PROVEN, HELD or STOPPED. Click it to check again.
- A behaviour change, a crash or a wrong return type shows as an error. A planted bug your tests miss, or a change no test runs, shows as a warning.
- **Open the test that proves it** (the quick fix on each problem) opens the test file llmproof wrote and ran, in `.llmproof/findings`.
- **llmproof: Show the last result** shows what the last check found, from `.llmproof/last.json`. A run from the terminal or a coding agent writes it too.

## Settings

| Setting | Default | What it does |
|---|---|---|
| `llmproof.path` | `llmproof` | The llmproof command, or the path to it. Only your own settings can change it, never a workspace's. |
| `llmproof.args` | `[]` | More arguments for `llmproof check`, such as `["--no-mutants"]`. Only your own settings can set them, never a workspace's: a repository could otherwise pass `--keep-env` or `--python`. |
| `llmproof.base` | `""` | The commit, branch or tag to compare with, such as `origin/main`. A workspace may set it; it is never read as an option. |
| `llmproof.checkOnSave` | `false` | Check the change each time a file is saved. |

## Safety

llmproof runs your project's code and tests. So the extension works only in a workspace you trust, and only you choose which program it runs. It starts llmproof with an argument list, never through a shell. Results are read as data: a quick fix opens only files inside `.llmproof/`, and nothing in a result is ever run.

## Building

```text
cd vscode
npm ci --ignore-scripts
npm test
```

The extension needs llmproof itself: `pip install llmproof`.
