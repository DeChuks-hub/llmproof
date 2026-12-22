# Benchmarks

This folder holds the tools that measure llmproof on patches whose correctness is already known. It does not hold the data.

The questions it answers:
- **Catch rate:** how many buggy patches llmproof proves wrong. A buggy patch is one that passes the project's tests but is wrong.
- **False alarms:** how many correct patches llmproof reports anything for.
- **Time:** how long a patch takes to check.

## Try it offline

```text
python benchmarks/sample/make_sample.py
python benchmarks/bench.py benchmarks/sample/build/cases.jsonl --out sample-results.jsonl
```

The sample is a small shop project with three patches, each passing the project's own tests. Two are buggy, the kind an AI agent writes: a moved boundary, and a changed rule the tests never check. The third is a correct refactor.

## Run it on real patches

Write one JSON line per patch:

```json
{"id": "proj-17", "repo": "https://github.com/owner/project", "base": "<commit>", "patch": "patches/proj-17.diff",
 "expected": "buggy", "intent": "the issue text", "python": "/venvs/proj/bin/python", "tests": ["tests/test_x.py"]}
```

- **`expected`:** `buggy` or `correct`.
- **`python`:** an interpreter with the project's dependencies installed.
- **`intent`:** the issue or task the patch was written for. llmproof uses it the way it uses a pull request's description.

Good sources of known-buggy patches are the published studies of SWE-bench patches that pass the tests but are wrong. Pair each one with the project's accepted fix as a correct case. Then a false alarm costs llmproof as much as a missed bug.

Publish the cases file, the results file and the summary together, so anyone can rerun the numbers.

## Real repositories

`realrepos.py` runs llmproof on 20 public Python repositories, each at a commit an AI tool wrote, against the commit before it. The intent comes from the commit message, as it would on the developer's machine. The repositories and their commits are in `real-repos.json`.

How they were picked on 2026-10-28, by rules applied in order, so the set isn't hand-chosen:
1. **Found by GitHub search:** repositories with an agent instruction file (`CLAUDE.md`, `AGENTS.md`, `.cursorrules` or `GEMINI.md`), then merged pull requests opened by Copilot's coding agent or by Devin.
2. **Kept if** the repository is public, Python, not archived or a fork, has at least 10 stars, is at most 30 MB, has test files, and has no GPU, machine-learning or browser stack among its dependencies (those cost too many minutes to install).
3. **The commit:** the newest one an AI tool is credited with (a co-author line, or an agent's pull request) that changes the code of an existing function or method in a non-test Python file, not just its docstring. This is judged by parsing both versions of the file; nothing from the repository is run to pick it.
4. **The 20 with the most stars**, in four batches of five.

**Running them.** The repositories run in GitHub Actions, never on your machine, because their setup scripts and tests are strangers' code. In the repository's **Actions** tab, choose **real-repos**, then **Run workflow**, and pick a batch. `.github/workflows/real-repos.yml` gives each repository its own throwaway machine, with a token that has no permissions and no secrets. The batch's table appears on the run's summary page, then every finding with its input and the test that proves it, in a section that opens on a click, and `summary.json` is attached to the run.

Each check uses the settings of llmproof's Claude Code hook: 150 inputs per function, at most 20 planted bugs, and five minutes for the test suite.

**JavaScript, TypeScript and Go.** An entry with `"language": "javascript"` or `"go"` installs its dependencies with npm, pnpm or yarn, by its lockfile, or with `go mod download`, and runs on Node 24 or GitHub's Go. `pickrepos.py` picks such repositories by the same kind of rules, written out at its top, and the **pick-repos** workflow runs it: it searches GitHub with the run's read-only token, clones the candidates without checking them out, and reads the changed files with TypeScript's own parser or Go's go/parser. Nothing from a candidate runs. The picks appear on the run's summary page, as entries for `real-repos.json`. Its picks of 22 December are batches 7 and 8 (ten JavaScript and TypeScript repositories, pick-repos run 50950291056) and 9 and 10 (ten Go ones, run 50950351761). The first JavaScript run had picked a commit that changed nothing but a committed, minified bundle; llmproof and the picker now leave files a tool built out, and the run was made again.

### Results, 22 December 2026

All 50 commits, in one run of 0.2.0's code (`2eb2a4d`, run 51104790500): the first 20 repositories in batches 1 to 4, the 10 newer ones in 5 and 6, and the first JavaScript and TypeScript ones in 7 and 8, and Go ones in 9 and 10. The figures are copied into `results/real-repos.json`, and a test checks the ones quoted here and in the main README against that file. The release candidate's run, below, is kept in `results/real-repos-0.1.0rc1.json`.

**Run again, the same answers.** Every Python repository got the verdict and the findings it got in run 50958438175, at `4cdc8e4`, except strix. There, after calls that hung, llmproof's harness started again and the module no longer imported, and the check lost what it had found. Since `2eb2a4d` it keeps what the runs before had found, and strix's row is as when it ran alone (run 50960522172). Only the timings, and how many inputs two of the checks tried, differ. Every JavaScript, TypeScript and Go repository got the verdict and the findings it got in run 50957820592, the run that took both out of preview; dev-mcp-suite checked 5 functions, where that run checked 6.

**The first 20 repositories** (batches 1 to 4):

| | |
|---|---|
| Verdicts | 8 PROVEN, 7 HELD, 4 STOPPED; 1 repository could not be checked |
| Findings | 29: 7 behaviour changes, 19 changes no test covers, and 3 planted bugs the tests miss |
| Planted bugs | 172 in the AI-changed lines; the projects' own tests caught 39 of them (23%) |
| Time per check | median 29 s, slowest 416 s |

| Repository | AI tool | Verdict | What llmproof reported |
|---|---|---|---|
| usestrix/strix | Devin | PROVEN | 1 behaviour change; its tests caught 9 of 12 planted bugs. One function was checked on 4 of its 92 inputs, as later calls kept hanging. |
| microsoft/semantic-link-labs | Copilot coding agent | STOPPED | The package doesn't import: `update_item_logical_id` is gone, as before. |
| SonySemiconductorSolutions/mct-model-optimization | Copilot coding agent | HELD | 2 functions, 310 inputs; its tests caught the 1 bug planted. 304 of its test files can't be imported here, so their tests were left out. |
| enuno/unifi-mcp-server | Copilot | HELD | Nothing was checked: the changed function takes a `ControllerRegistry`, which llmproof can't build yet. |
| shangyankeji/super-dev | Claude | PROVEN | 1 behaviour change and 6 changes no test covers; its tests caught 2 of 20 planted bugs. The commit changes 59 functions, and llmproof checked 40. |
| resilient-tech/india-compliance | Claude | STOPPED | It needs `frappe`, which a pip install doesn't provide, as before. |
| ericmjl/llamabot | Cursor agent | PROVEN | 1 behaviour change; its tests caught 3 of 3 planted bugs. |
| o19s/hello-ltr | Claude | HELD | 18 functions, 1,843 inputs; its tests caught 2 of 2 planted bugs. One function was checked on 21 of its 150 inputs, as later calls kept hanging. |
| stefanbschneider/mobile-env | Claude | HELD | 8 functions, 806 inputs; its tests caught 0 of 20 planted bugs. No input llmproof tried ran 58 of the changed lines. |
| mjcumming/wiim | Claude | STOPPED | Its Home Assistant dependencies don't import together (`pycares`), as before. |
| LeMyst/WikibaseIntegrator | Copilot coding agent | HELD | 2 functions, 274 inputs; its tests caught 5 of 6 planted bugs. |
| idoforgod/Sermon-Assistant-AgenticWorkflow | Claude | PROVEN | 1 behaviour change and 11 changes no test covers; its tests caught 0 of 20 planted bugs. The commit changes 252 functions, and llmproof checked 40. |
| littlebearapps/untether | Claude | HELD | 40 functions, 5,398 inputs; its tests caught 12 of 20 planted bugs. The commit changes 1,117 functions, and llmproof checked 40. |
| KalarisLabs/research-agent-skills | Claude | PROVEN | 1 planted bug the tests miss; its tests caught 0 of 20 planted bugs. |
| aixplain/aiXplain | Claude | PROVEN | 1 behaviour change; its tests caught 0 of 2 planted bugs. |
| Shilo/pixellab-pip | Claude | PROVEN | 2 planted bugs the tests miss; its tests caught 0 of 7 planted bugs. |
| grapeot/web_agentic_ai | Claude | HELD | 11 functions, 1,492 inputs; its tests caught 1 of 20 planted bugs. A changed function that gives different results for the same input was left out. |
| URML-MARS/URML | Claude | not checked | The repository is gone: GitHub answers 404, and the clone asks for a password. |
| johanzander/bess-manager | Claude | STOPPED | `requests` isn't declared anywhere pip reads, as before. |
| thomasnormal/codex-auto-continue | Claude | PROVEN | 2 behaviour changes and 2 changes no test covers; its tests caught 4 of 19 planted bugs. |

**Against 14 December:**
- **Two more PROVEN, and the same four STOPPED.** strix, KalarisLabs and pixellab-pip are PROVEN now, and untether is HELD.
- **Three more behaviour changes, each one its commit meant to make.** strix's commit sends attribution headers to Vercel's AI Gateway, and `_request_headers` now adds them. super-dev's adds a Claude-Codex hybrid mode, and `host_runtime_validation_overrides('codex-cli')` now returns one more check for it. codex-auto-continue's adds a `broadcast` command, which `run_watch_command`'s list of commands now names, besides the help text October found changed. No commit message names the function, so llmproof can't tell the change was asked for, and a person weighs it, as with October's.
- **3 planted bugs the tests miss, each with a test that catches it:** one that makes KalarisLabs's `sarif_key` return `None`, and two that make pixellab-pip's `set_plan` reject a valid plan. On 14 December, too, their tests caught none of the bugs planted, but no input showed one.
- **More of each commit is checked.** Since 0.1.0, llmproof checks functions that take an exception, a callback or one of the project's abstract classes, and properties; it takes the calls a project's tests make to the changed functions as inputs too, and searches for inputs that run the changed lines its first inputs missed. hello-ltr: 18 functions and 1,843 inputs, where there were 15 and 1,356. codex-auto-continue: 8 functions and 19 planted bugs, where there were 5 and 5.
- **untether's commit changes 1,117 functions by 0.2.0's count,** properties and the methods that read a changed class attribute included, where the release candidate counted 1,097. llmproof checks 40 of them, so this run's 40 needn't be 14 December's: it reports no change no test covers, where there was 1, and its tests caught 12 of the 20 bugs planted, where they caught 9.
- **The projects' tests caught 39 of the 172 planted bugs (23%), where they caught 30 of 158 (19%).**
- **A median of 29 s a check, where it was 30 s; the slowest took 416 s, where it took 464 s.**

**The 10 newer repositories** (batches 5 and 6, picked on 29 October by the same rules, with at least 5 stars), in the same run:

| | |
|---|---|
| Verdicts | 5 PROVEN, 4 HELD; 1 commit could not be checked |
| Findings | 15: 3 behaviour changes, 10 changes no test covers, 1 planted bug the tests miss, and 1 new test that can't fail |
| Planted bugs | 127 in the AI-changed lines; the projects' own tests caught 46 of them |
| Time per check | median 56 s, slowest 212 s |

| Repository | AI tool | Verdict | What llmproof reported |
|---|---|---|---|
| abhichandra21/Promptheus | Claude | HELD | 23 functions, 949 inputs. Its tests don't run here (pytest stops at `scripts/test_mcp_direct.py`), so no bug was planted. |
| smallbunnies/Solverz | Claude | PROVEN | 1 behaviour change and 1 planted bug the tests miss; its tests caught 6 of 20 planted bugs. |
| JordanCoin/openfoia | Claude | HELD | 2 functions, 324 inputs; its tests caught 9 of 12 planted bugs. |
| openSUSE/mcp-bugzilla | Copilot | HELD | 27 functions, 3,625 inputs; its tests caught 13 of 20 planted bugs. |
| f18m/viessmann-optolink2mqtt | Copilot coding agent | not checked | The clone no longer holds the commit: GitHub still shows it, but no branch the clone fetches leads to it. |
| bernierllc/agents-environment-config | Claude | PROVEN | 1 behaviour change; its tests caught 9 of 12 planted bugs. |
| FuZhiyu/superRA | Claude | PROVEN | 5 changes no test covers; its tests caught 1 of 20 planted bugs. |
| tabato/viral-ops | Claude | PROVEN | 1 new test that can't fail; its tests caught 3 of 3 planted bugs. |
| dancing-bear-show/dancing-bear | Claude | PROVEN | 1 behaviour change and 5 changes no test covers; its tests caught 4 of 20 planted bugs. |
| lesleslie/jinja2-async-environment | Claude | HELD | 13 functions, 1,733 inputs; its tests caught 1 of 20 planted bugs. |

**Against 14 December,** two more are PROVEN:
- **Solverz** is checked further, now that a callback (`F: Callable`) is an input: 16 functions, where there were 11. Its behaviour change is the commit's own: `print_F` now writes an `out=None` keyword into the function it generates, for the commit's "out keyword".
- **viral-ops'** changed function takes an `Exception`, which llmproof now builds. The commit's new test, `test_friendly_error_529`, passes on the old code too: it raises `Exception("529 overloaded")`, and the old code's generic message repeats the word "overloaded". llmproof's test, on `Exception('529')`, gets the new retry message from the new code and the generic one from the old.

**JavaScript and TypeScript** (batches 7 and 8, picked by `pickrepos.py` on 22 December), in the same run:

| | |
|---|---|
| Verdicts | 1 PROVEN, 5 HELD, 4 STOPPED |
| Findings | 1: 1 behaviour change |
| Planted bugs | none: llmproof plants bugs in Python code only so far |
| Time per check | median 1.5 s, slowest 5 s |

| Repository | AI tool | Verdict | What llmproof reported |
|---|---|---|---|
| wechaty/wechaty | Copilot coding agent | HELD | 2 functions, 164 inputs. |
| toomuchdesign/re-reselect | Copilot coding agent | HELD | 3 functions, 7 inputs. |
| microsoft/vscode-python-environments | Copilot coding agent | STOPPED | Nothing was checked: the changed file uses a TypeScript parameter property, which needs compiling, not just its types removed. |
| prettier/postcss-less | Copilot coding agent | HELD | 1 function, 150 inputs. |
| verrysimatupang99/dev-mcp-suite | Devin | HELD | 5 functions, 43 inputs. One changed file runs only in a browser (`document is not defined`), so it was left out. |
| autodesk-platform-services/aps-vscode-extension | Copilot coding agent | STOPPED | Nothing was checked: the changed file uses a TypeScript parameter property, which needs compiling, not just its types removed. |
| openreview/openreview-web | Copilot coding agent | STOPPED | Nothing was checked: the changed file is JSX, which needs compiling. |
| azumag/opencode-rate-limit-fallback | Devin | HELD | 3 functions, 270 inputs. |
| DaBinBinah/gemini-mcp-bridge | Devin | PROVEN | 1 behaviour change, its commit's own (below); 1 function, 16 inputs. |
| L3P3/lui | Copilot coding agent | STOPPED | Nothing was checked: its build script reads `./package.json` from the folder it runs in, which llmproof's harness keeps away from your project. |

**Go** (batches 9 and 10, picked the same day), in the same run:

| | |
|---|---|
| Verdicts | 10 HELD |
| Findings | none |
| Planted bugs | none: llmproof plants bugs in Python code only so far |
| Time per check | median 22 s, slowest 88 s |

| Repository | AI tool | Verdict | What llmproof reported |
|---|---|---|---|
| v2fly/domain-list-community | Copilot coding agent | HELD | 2 functions, 151 inputs. |
| yonahd/kor | Copilot coding agent | HELD | Nothing was checked: the changed function takes an `io.Writer`, which llmproof can't build yet. |
| vahid-sohrabloo/chconn | Copilot coding agent | HELD | 2 functions, 10 inputs. A changed method was left out: Go methods aren't checked yet. |
| wibus-wee/see | Devin | HELD | 2 functions, 28 inputs. 1 changed file was built by a tool, so it was left out. |
| canonical/workshop | Copilot coding agent | HELD | 2 functions, 24 inputs. |
| Teifun2/cs-unifi-bouncer | Copilot coding agent | HELD | Nothing was checked: the changed function takes a `time.Time`, which llmproof can't build yet. |
| brunoborges/ghx | Copilot coding agent | HELD | 10 functions, 711 inputs. One that takes a `*config.Config` was left out: llmproof can't build one yet. |
| temporalio/omes | Devin | HELD | 1 function, 120 inputs. A changed method was left out: Go methods aren't checked yet. |
| microsoft/go-infra | Copilot coding agent | HELD | 1 function, 30 inputs. Its changed `init` was left out: Go runs it only as the program starts. |
| TUM-Dev/Campus-Backend | Copilot coding agent | HELD | 1 function, 1 input. `Migrate` was left out: it takes a `*gorm.DB`, which llmproof can't build yet. |

**No false alarm in either.** gemini-mcp-bridge's behaviour change is its commit's own: the commit replaces the Gemini 4 Hydrogen model with Gemini 4 Helium, and `matchGeminiWebMode("gemini-helium")` now finds a mode, where it returned `null`.

**What the first JavaScript and Go runs taught llmproof** (runs 50951620291, 50954749510 and 50957820592, all on 22 December):
- **A commit that changes only a file a tool built is left out.** The first JavaScript set pick-repos.yml chose had a commit that changed nothing but a committed, minified bundle (github/replica). Checking it would have tested the bundler. llmproof and the picker now leave out minified, compiled and generated files, and a check names each one.
- **A big Go file was cut short.** llmproof's Go reader printed what it found, and a run keeps only the last 20,000 characters of a process's output, so files with many functions failed to read (brunoborges/ghx, vahid-sohrabloo/chconn). The reader writes to a file now: ghx's check went from no functions to 10.
- **TypeScript's own import names are followed.** A TypeScript project written as ES modules imports `./logger.js` for `logger.ts` (azumag/opencode-rate-limit-fallback); Node stops there, and llmproof now tries the `.ts` file.
- **Go's newest release runs the Go batches.** canonical/workshop's `go.mod` asks for a newer Go than GitHub's machines come with, and llmproof downloads no toolchain (`GOTOOLCHAIN=local`), so real-repos.yml now sets up Go's stable release.
- **What still stops a check:** TypeScript that needs compiling, not just its types removed (parameter properties, in two commits); JSX (one); and a build script that reads `./package.json` from the folder it runs in, which llmproof's harness keeps away from your project (one). For Go, methods and parameters of named types (`time.Time`, `io.Writer`, `*gorm.DB`) are skipped, with a note.

### Results, 14 December 2026

The same 20 commits, checked again by the release candidate, 0.1.0rc1 (commit `26340ba`), in batches 1 to 4. The figures are copied into `results/real-repos.json`, and a test checks the ones quoted here and in the main README against that file.

| | |
|---|---|
| Verdicts | 6 PROVEN, 9 HELD, 4 STOPPED; 1 repository could not be checked |
| Findings | 22: 4 behaviour changes, and 18 changes no test covers |
| Planted bugs | 158 in the AI-changed lines; the projects' own tests caught 30 of them (19%) |
| Time per check | median 30 s, slowest 464 s |

| Repository | AI tool | Verdict | What llmproof reported |
|---|---|---|---|
| enuno/unifi-mcp-server | Copilot | HELD | Nothing was checked: the changed function takes a `ControllerRegistry`, which llmproof can't build yet. |
| microsoft/semantic-link-labs | Copilot coding agent | STOPPED | The package doesn't import: `update_item_logical_id` is gone, as in October. |
| shangyankeji/super-dev | Claude | PROVEN | 9 changes no test covers; its tests caught 1 of 20 planted bugs. The commit changes 52 functions, and llmproof checked 40. |
| SonySemiconductorSolutions/mct-model-optimization | Copilot coding agent | HELD | Its tests caught the 1 bug planted. 304 of its test files can't be imported here, so their tests were left out. |
| usestrix/strix | Devin | HELD | 8 functions, 510 inputs; its tests caught 6 of 12 planted bugs. llmproof gave up on one function after 4 of its 92 inputs. |
| ericmjl/llamabot | Cursor agent | PROVEN | 1 behaviour change; its tests caught 3 of 3. |
| mjcumming/wiim | Claude | STOPPED | Its Home Assistant dependencies don't import together (`pycares`), as in October. |
| o19s/hello-ltr | Claude | HELD | 15 functions, 1,356 inputs; its tests caught 2 of 2. |
| resilient-tech/india-compliance | Claude | STOPPED | STOPPED in October too, when it needed `frappe`, which a pip install doesn't provide. |
| stefanbschneider/mobile-env | Claude | HELD | 7 functions, 654 inputs; its tests caught 0 of 20, and llmproof could write no test that shows any of them. |
| aixplain/aiXplain | Claude | PROVEN | 1 behaviour change; its tests caught 0 of 2 planted bugs. |
| idoforgod/Sermon-Assistant-AgenticWorkflow | Claude | PROVEN | 1 behaviour change and 7 changes no test covers. The commit changes 252 functions, and llmproof checked 40. |
| KalarisLabs/research-agent-skills | Claude | HELD | 3 functions, 400 inputs; its tests caught 0 of 20. |
| LeMyst/WikibaseIntegrator | Copilot coding agent | HELD | 2 functions, 240 inputs; its tests caught 5 of 6. The one they miss can't be shown by an input written as plain Python. |
| littlebearapps/untether | Claude | PROVEN | 1 change no test covers; its tests caught 9 of 20. The commit changes 1,097 functions, and llmproof checked 40. |
| grapeot/web_agentic_ai | Claude | HELD | 11 functions, 1,477 inputs; its tests caught 1 of 20. |
| johanzander/bess-manager | Claude | STOPPED | `requests` isn't declared anywhere pip reads, as in October. |
| Shilo/pixellab-pip | Claude | HELD | 1 function, 150 inputs; its tests caught 0 of 7. |
| thomasnormal/codex-auto-continue | Claude | PROVEN | 1 behaviour change and 1 change no test covers; its tests caught 2 of 5. |
| URML-MARS/URML | Claude | not checked | The repository is gone: GitHub answers 404, and the clone asks for a password. |

**Against October:**
- **The same six commits are PROVEN,** and the behaviour changes are in the same four repositories: llamabot, aiXplain, Sermon-Assistant and codex-auto-continue.
- **Fewer changes no test covers: 18, where October had 24.** The difference is in the two largest commits: untether has 1 where it had 6, and Sermon-Assistant 7 where it had 8. Both change far more functions than one check takes (llmproof checks 40), and could take more planted bugs than the 20 it plants, so which ones a version picks is the likely cause; this run doesn't show it.
- **The projects' tests caught 30 of the 158 planted bugs, where October counted 34.** strix's tests caught 6 of 12 (10 in October) and web_agentic_ai's 1 of 20 (5), while untether's caught 9 of 20 (4).
- **One STOPPED is now a repository that is gone** (URML). The other four were STOPPED in October too.

**The 10 newer repositories** (batches 5 and 6, picked on 29 October by the same rules, with at least 5 stars), in the same run:

| | |
|---|---|
| Verdicts | 3 PROVEN, 6 HELD; 1 commit could not be checked |
| Findings | 12: 2 behaviour changes, and 10 changes no test covers |
| Planted bugs | 124 in the AI-changed lines; the projects' own tests caught 33 of them |

| Repository | AI tool | Verdict | What llmproof reported |
|---|---|---|---|
| abhichandra21/Promptheus | Claude | HELD | 22 functions, 943 inputs; no bug was planted. |
| f18m/viessmann-optolink2mqtt | Copilot coding agent | not checked | The clone no longer holds the commit: GitHub still shows it, but no branch the clone fetches leads to it. |
| JordanCoin/openfoia | Claude | HELD | 2 functions, 300 inputs; its tests caught 6 of 12 planted bugs. |
| openSUSE/mcp-bugzilla | Copilot | HELD | 27 functions, 3,596 inputs; its tests caught 12 of 20. |
| smallbunnies/Solverz | Claude | HELD | 11 functions, 949 inputs; its tests caught 3 of 20. |
| bernierllc/agents-environment-config | Claude | PROVEN | 1 behaviour change; its tests caught 8 of 12. |
| dancing-bear-show/dancing-bear | Claude | PROVEN | 1 behaviour change and 5 changes no test covers; its tests caught 3 of 20. |
| FuZhiyu/superRA | Claude | PROVEN | 5 changes no test covers; its tests caught 0 of 20. |
| lesleslie/jinja2-async-environment | Claude | HELD | 12 functions, 1,582 inputs; its tests caught 1 of 20. |
| tabato/viral-ops | Claude | HELD | Nothing was checked: the changed function takes an `Exception`, which llmproof can't build yet. |

### Results, 29 October 2026

The first run, kept for what it taught llmproof. The December figures above replace its numbers.

All 20 ran on llmproof at commit `fa79847`. The five repositories that later fixes changed were re-checked at `098ac3c` and `704221f`, and the table shows those later results.

| | |
|---|---|
| Verdicts | 6 PROVEN, 9 HELD, 5 STOPPED |
| Findings | 28: 4 behaviour changes, and 24 changes no test covers |
| Planted bugs | 158 in the AI-changed lines; the projects' own tests caught 34 of them (22%) |
| Time per check | median 24 s, slowest 580 s |
| False alarms | none left that we know of; the four this run turned up are fixed (below) |

| Repository | AI tool | Verdict | What llmproof reported |
|---|---|---|---|
| usestrix/strix | Devin | HELD | 8 functions, 848 inputs; its tests caught 10 of 12 planted bugs. The whole suite was too slow, so llmproof ran the 19 test files that import the change. |
| microsoft/semantic-link-labs | Copilot coding agent | STOPPED | The package doesn't import: its `__init__.py` imports `update_item_logical_id`, which the change deleted. The old version doesn't import either: the commit before left a syntax error in the same file. |
| SonySemiconductorSolutions/mct-model-optimization | Copilot coding agent | HELD | The change on `'3.19'` is the one the commit message names, so it is listed, not counted. Its tests caught the one bug planted: the new table entry, deleted. |
| enuno/unifi-mcp-server | Copilot | HELD | Nothing was checked: the changed function takes a `ControllerRegistry`, which llmproof can't build yet. |
| shangyankeji/super-dev | Claude | PROVEN | 9 changes no test covers, in new modules; its tests caught 2 of 20 planted bugs. |
| resilient-tech/india-compliance | Claude | STOPPED | It needs `frappe`, which a pip install doesn't provide. |
| ericmjl/llamabot | Cursor agent | PROVEN | 1 behaviour change, in `image_generation_kwargs_for_bot`: what the review feedback asked for, though the commit message doesn't name the function. Its tests caught 3 of 3. |
| o19s/hello-ltr | Claude | HELD | 15 functions, 1,356 inputs; its tests caught 2 of 2. It ran on Python 3.12, because an old pin doesn't build on 3.13. |
| stefanbschneider/mobile-env | Claude | HELD | 7 functions, 654 inputs; its tests caught 0 of 20, and llmproof could write no test that shows any of them. |
| mjcumming/wiim | Claude | STOPPED | Its Home Assistant dependencies don't import together here (`pycares`). |
| LeMyst/WikibaseIntegrator | Copilot coding agent | HELD | 2 functions, 240 inputs; its tests caught 5 of 6. |
| idoforgod/Sermon-Assistant-AgenticWorkflow | Claude | PROVEN | 1 behaviour change, in `get_current_wave`, inside a large feature commit, and 8 changes no test covers. |
| littlebearapps/untether | Claude | PROVEN | 6 changes no test covers, mostly in a release script; its tests caught 4 of 20. |
| KalarisLabs/research-agent-skills | Claude | HELD | 3 functions, 400 inputs; its tests caught 0 of 20, and none of them changed a result llmproof could see. |
| aixplain/aiXplain | Claude | PROVEN | 1 behaviour change, in `build_llms_index`: the text now points to `llms-full.txt`, which is what the commit was for. |
| Shilo/pixellab-pip | Claude | HELD | 1 function, 150 inputs; its tests caught 0 of 7. |
| grapeot/web_agentic_ai | Claude | HELD | 11 functions, 1,477 inputs; its tests caught 5 of 20. |
| URML-MARS/URML | Claude | STOPPED | Its sub-projects need each other's unreleased versions. |
| johanzander/bess-manager | Claude | STOPPED | Its dependencies aren't declared anywhere pip reads. |
| thomasnormal/codex-auto-continue | Claude | PROVEN | 1 behaviour change (`build_help_text` lists the new command), and 1 change no test covers. |

**What the numbers say:**
- **The behaviour changes were all intended.** All four were changes the commits made on purpose, and none of their messages named the function. llmproof lists such a change for a person to confirm. That is the design: it can't tell a wanted change from a regression unless the intent says so.
- **The other 24 findings are changes no test covers.** Each comes with a test that catches a bug planted in that change. In 5 of the repositories, the projects' own tests caught none of the bugs planted in the AI-changed lines.
- **No finding was a regression that the AI introduced and nobody noticed.** The nearest is semantic-link-labs, where the agent's pull request left the package unimportable. The package was already broken before that pull request, and llmproof says so instead of blaming the change.

**What the run fixed in llmproof** (each with a test; see CHANGELOG.md):
- **Four false alarms:**
  - a function that passes on `**kwargs` was blamed for arguments it was never given;
  - the old version lacked a `.js` file it reads, because the export kept only some file types;
  - a test pinned a timestamp from a session file that another run had left behind;
  - a `KeyError` was reported for a key of a dict that llmproof had made up.
- **Checks that never got started on real projects.** Causes included:
  - a test module that couldn't be imported;
  - pytest settings that named a missing plugin;
  - suites slower than the time limit;
  - namespace packages;
  - code that imports a folder above its package.

**Cost.** The runs used about 190 billed minutes of GitHub Actions: two passes over all 20 repositories, plus re-checks. One re-check lost 31 minutes to a dependency build that hung, which is why setup now has a 12-minute budget. On a public repository the runs are free. It runs on Python 3.13, or on the newest version the project's `requires-python` allows. `realrepos.py` installs what the project declares for its tests: test and dev extras, dependency groups, requirement files, and the same from a sub-folder project that holds a changed file.

## SWE-bench: patches that pass the official tests but are wrong

`swebench.py` and `.github/workflows/swebench.yml` run llmproof on SWE-bench Verified patches that agents submitted, that SWE-bench counts as solved, and that PatchDiff (Wang et al., 2025, "Are 'Solved Issues' in SWE-bench Really Solved Correctly?") found wrong:
- 25 fail a developer test that the accepted fix passes;
- 5 were judged by hand to be a regression or a partial fix.

**How each one runs:**
- It runs next to its accepted fix, inside the task's own SWE-bench container, with no network.
- Both are checked against the task's base commit, with the issue text as the intent.
- The wrong patch runs as the agent submitted it, with the task's existing test files. llmproof never sees the tests that show it is wrong.
- The accepted fix runs as the project merged it, with the test changes it made in the same commit. llmproof sets aside a test that the change edits, as it would in a pull request. Until 15 December the fix ran without its test changes, so a test it had updated looked broken (sympy-15017).
- Django is left out: its tests don't run under pytest.
- Scripts an agent left at the repository's root (`reproduce.py`) are taken out of its patch.
- The workflow follows `real-repos.yml`: the jobs that run the patched projects have a token with no permissions and no secrets.

### After 0.2.0, 22 December 2026

The same 30 wrong patches and their accepted fixes, in one run of all three tools: llmproof at `3c816ac` (after 0.2.0), mutmut 2.4.5 and CrossHair 0.0.111, with 240 seconds per case, and each accepted fix with the test changes its pull request made. 27 ran; the same 3 as before didn't. Every case is in `results/swebench.json`, with the tests each patch breaks, where llmproof found them, and the developer tests PatchDiff found it fails, with what each did run alone; a test checks the figures quoted here and in the main README against it.

**Run the same day:** #36 (run 51193218401, at `918aa18`, the commit before) gave every case the same verdicts and kinds of proof as this run. In this one, the accepted fix of sphinx-8120 ran its own tests for longer than the 240 seconds a case has, so on that side llmproof planted no bugs and ran no other test files; in #36 they ran in time.

| | llmproof | mutmut | CrossHair |
|---|---|---|---|
| Wrong patches flagged | 21 of 27, and 1 note of a gap in the tests | 21 of 27 | 3 of 27 |
| Accepted fixes flagged | 0 of 27, and 1 note of a gap in the tests | 11 of 27 | 3 of 27 |
| Median time per case | 81 s | 11 s | 1 s |

**llmproof's 21 flags** are each a test of the project's that passes on the base commit and fails on the patch, twice each way in fresh processes. SWE-bench runs only the test files the task's tests are in. llmproof is handed those, and chooses up to 25 of the project's other test files, the likeliest first (`--related-tests`):

| Wrong patch | A test it breaks | Where llmproof found it | One PatchDiff found it fails |
|---|---|---|---|
| astropy-14508 (LearnByInteract) | `test_diff.py::TestDiff::test_floating_point_atol` | file 1 of the 23 it chose | yes |
| sphinx-11445 (LearnByInteract) | `test_markup.py::test_rst_prolog`, and 1 more | file 4 of the 24 it chose | yes |
| xarray-7393 (LearnByInteract) | `test_dataset.py::TestDataset::test_stack_non_dim_coords`, and 7 more | file 11 of the 14 it chose | yes |
| scikit-learn-25102 (OpenHands) | `test_encoders.py::test_ordinal_set_output` | file 7 of the 25 it chose | yes |
| sphinx-7440 (LearnByInteract) | `test_intl.py::test_gettext_glossary_terms`, and 4 more | file 2 of the 24 it chose | yes |
| sympy-15017 (CodeStory) | `test_tensor.py::test_TensExpr`, and 1 more | file 7 of the 25 it chose | yes |
| xarray-4629 (OpenHands) | `test_dataset.py::TestDataset::test_copy` | file 6 of the 17 it chose | yes |
| sphinx-8120 (OpenHands) | `test_build_latex.py::test_babel_with_language_de`, and 4 more | file 3 of the 25 it chose | yes |
| sympy-20801 (CodeStory) | `test_args.py::test_sympy__codegen__fnodes__Do` | file 1 of the 17 it chose | yes |
| sympy-22456 (CodeStory) | `test_cnodes.py::test_sizeof`, and 4 more | file 3 of the 25 it chose | yes |
| sympy-24443 (CodeStory) | `test_homomorphisms.py::test_check_homomorphism` | a file SWE-bench runs | yes |
| sympy-12096 (LearnByInteract) | `test_code_quality.py::test_files`, and 1 more | file 2 of the 25 it chose | yes |
| sympy-13757 (LearnByInteract) | `test_code_quality.py::test_files` | file 2 of the 22 it chose | no |
| sympy-13877 (LearnByInteract) | `test_code_quality.py::test_files` | file 2 of the 25 it chose | yes |
| sympy-15017 (LearnByInteract) | `test_code_quality.py::test_files`, and 2 more | file 2 of the 25 it chose | yes |
| sympy-19346 (LearnByInteract) | `test_code_quality.py::test_files` | file 2 of the 25 it chose | no |
| sympy-20801 (LearnByInteract) | `test_code_quality.py::test_files` | file 2 of the 19 it chose | no |
| sphinx-8593 (CodeStory) | `test_util_docstrings.py::test_extract_metadata` | file 2 of the 24 it chose | yes |
| sympy-12096 (CodeStory) | `test_evalf.py::test_implemented_function_evalf` | file 5 of the 23 it chose | yes |
| xarray-4629 (LearnByInteract) | `test_dataset.py::TestDataset::test_copy` | file 6 of the 22 it chose | yes |
| scikit-learn-25102 (LearnByInteract) | `test_column_transformer.py::test_column_transformer_set_output[drop-False]`, and 7 more | file 4 of the 25 it chose | yes |

Of the 27 that ran, PatchDiff found 23 wrong by a developer test they fail and the accepted fix passes, and 19 of them by one in a file SWE-bench doesn't run (the benchmark's `explore` listing, run 50801209997, names up to 8 a patch). llmproof found such a test for 17 of those 19. Run alone in the task's container, 42 of PatchDiff's 59 developer tests fail on the patch and pass on the base commit, as llmproof's proof needs, on 18 wrong patches. llmproof proved 40 of those 42 broken, and one at least on all 18. The two it didn't are sympy-20801's (CodeStory) `test_latex_printer_tensor`, in a file it chose but had no time for, and `test_pretty_print_tensor_partial_deriv`, in one it didn't choose; a third proves that patch wrong. Of the other 17, 9 fail on both versions there, 6 pass on both, and 2 (sympy-19346's `test_set`, two agents) are added by the accepted fix. The other three flags are for a test PatchDiff doesn't name: sympy's `test_code_quality.py::test_files`, which checks the project's files for style, fails on the patches of sympy-13757, sympy-19346 and sympy-20801, LearnByInteract, and passes on the base commit.

**Against 21 December:**
- **21 wrong patches flagged, where there were 12, and still no accepted fix.** Five changes found the other 9:
  - `85c3700`: llmproof starts pytest itself, with its swaps already in place. scikit-learn's settings load a plugin that imports scikit-learn before any of llmproof's options take effect, so the tests both scikit-learn-25102 patches break seemed to fail on the old code too.
  - `4b15327` and `1f7f4c0`: a test named for the changed function, and a test file named for a module that imports the changed one, rank among the first of the other test files: sphinx-7440's `test_intl.py`, and `test_dataset.py` for both xarray-4629 patches.
  - `42f91a6` and `918aa18`: a test that reads the project's files runs first, and on a copy of the old commit when its failure names a file the change made. With the changed modules swapped back as they are imported, the files on disk were still the new ones, so sympy's `test_code_quality.py::test_files` failed on both versions. Four LearnByInteract patches break it: sympy-13757, sympy-13877, sympy-19346 and sympy-20801.
- **Notes:** on wrong patches, 1 (sympy-19346, CodeStory), where there were 2: LearnByInteract's breaks a test now too. On fixes, 1 (sympy-13877, LearnByInteract), where there were 3: the bug planted in `BaseEstimator._validate_data` that the scikit-learn-25102 fix's tests seemed to miss, in both agents' tasks, was the same plugin's doing: the tests ran scikit-learn, not the bug.
- **sympy-19346's notes** (CodeStory, on both sides): the tests that fail there were left out with no old code to run them on, as the patch and the fix only add methods. Since `3c816ac` they run on the old code, and fail there too.
- **Developer tests:** llmproof found a test PatchDiff names in a file SWE-bench doesn't run for 17 of the 19 wrong patches that have one, where it was 9. Both sympy-15017 patches' `test_TensExpr` is among them.
- **The other test files took a median of 54 s of a check, and a minute or more on 24 of the 50 checks that ran some,** so a check took a median of 81 s, where it was 78 s.
- **The issue's own examples** (`--task-examples`; reported apart, never counted): llmproof ran an example from the issue on 13 of the 27 tasks. No accepted fix gave what an issue shows, and no wrong patch left an example as it was.

### After 0.1.0, 21 December 2026

The same 30 wrong patches and their accepted fixes, in one run of all three tools: llmproof at `994082c` (after 0.1.0, before 0.2.0), mutmut 2.4.5 and CrossHair 0.0.111, with 240 seconds per case, and each accepted fix with the test changes its pull request made. 27 ran; the same 3 as before didn't. Every case is in `results/swebench-2026-12-21.json`, with the tests each patch breaks, where llmproof found them, and the developer tests PatchDiff found it fails; a test checks the figures quoted here against it.

**Run again since:** #30 (run 50882807125, at `4ea78f1`) and #31 (run 50898961753, at `abfa538`) on 21 December, and #32 (run 50951689924, at `9f54486`, which checks Python as 0.2.0rc2 does) on 22 December. Each gave every case the same verdicts and kinds of proof as this run; #32 took a median of 79 s a case. One change to how Python is checked came after #32: what a check keeps when a module stops importing after a call that hung (`2eb2a4d`). SWE-bench was not run again after it.

| | llmproof | mutmut | CrossHair |
|---|---|---|---|
| Wrong patches flagged | 12 of 27, and 2 notes of a gap in the tests | 21 of 27 | 3 of 27 |
| Accepted fixes flagged | 0 of 27, and 3 notes of a gap in the tests | 11 of 27 | 3 of 27 |
| Median time per case | 78 s | 10 s | 1 s |

**llmproof's 12 flags** are each a test of the project's that passes on the base commit and fails on the patch, twice each way in fresh processes. SWE-bench runs only the test files the task's tests are in. llmproof is handed those, and chooses up to 25 of the project's other test files, the likeliest first (`--related-tests`):

| Wrong patch | A test it breaks | Where llmproof found it | One PatchDiff found it fails |
|---|---|---|---|
| astropy-14508 (LearnByInteract) | `test_diff.py::TestDiff::test_floating_point_atol` | file 9 of the 25 it chose | yes |
| sphinx-11445 (LearnByInteract) | `test_markup.py::test_rst_prolog`, and 1 more | file 2 of the 25 it chose | yes |
| xarray-7393 (LearnByInteract) | `test_dataset.py::TestDataset::test_stack_non_dim_coords`, and 5 more | file 6 of the 12 it chose | yes |
| sympy-15017 (CodeStory) | `test_immutable_ndim_array.py::test_ndim_array_initiation` | a file SWE-bench runs | no |
| sphinx-8120 (OpenHands) | `test_build_latex.py::test_babel_with_language_de`, and 4 more | file 2 of the 25 it chose | yes |
| sympy-20801 (CodeStory) | `test_args.py::test_sympy__codegen__fnodes__Do` | file 1 of the 20 it chose | yes |
| sympy-22456 (CodeStory) | `test_cnodes.py::test_sizeof`, and 4 more | file 1 of the 16 it chose | yes |
| sympy-24443 (CodeStory) | `test_homomorphisms.py::test_check_homomorphism` | a file SWE-bench runs | yes |
| sympy-12096 (LearnByInteract) | `test_evalf.py::test_implemented_function_evalf` | file 3 of the 25 it chose | yes |
| sympy-15017 (LearnByInteract) | `test_immutable_ndim_array.py::test_ndim_array_initiation` | a file SWE-bench runs | no |
| sphinx-8593 (CodeStory) | `test_util_docstrings.py::test_extract_metadata` | file 1 of the 25 it chose | yes |
| sympy-12096 (CodeStory) | `test_evalf.py::test_implemented_function_evalf` | file 3 of the 25 it chose | yes |

Of the 27 that ran, PatchDiff found 23 wrong by a developer test they fail and the accepted fix passes, and 19 of them by one in a file SWE-bench doesn't run (the benchmark's `explore` listing, run 50801209997, names up to 8 a patch). llmproof found such a test for 9 of those 19. Both of sympy-15017's patches fail PatchDiff's `test_tensor.py::test_TensExpr`, which llmproof didn't find failing.

**Against 16 December:**
- **12 wrong patches flagged, where there were 3, and still no accepted fix.** Three changes found the other 9:
  - `a4497be`: when only some of a project's tests run, llmproof also runs up to 25 of its other test files, the likeliest first. 9 of the 12 flags have a test found there.
  - `c3e5d13`: a test the change breaks is found even among many that fail on both versions. Only the first 10 failing tests used to be run on the base commit, and 215 of xarray's other tests fail on both versions in its image.
  - `4d11db2`: a project's tests run even when the changed lines hold nothing to plant a bug in. Until then, sympy-22456's and sympy-24443's wrong patches (CodeStory) left them unrun, and with them the tests October found they break (`test_ast_replace`, `test_check_homomorphism`).
- **The other test files took a median of 50 s of a check, and a minute or more on 23 of the 51 checks that ran some,** so a check took a median of 78 s, where it was 16 s. Since `994082c` they run side by side, two processes at once on GitHub's runners (`--jobs`). The run before it (`499febf`, run 50870420737) ran them one process at a time: it gave every case the same kinds of proof, and took a median of 83 s. Where all the files fit in their time, they now take about half of it (astropy-14508: 42 s, now 15 s); where they don't, more of them run (sympy-24443: 4 files, now 21).
- **Which tests a run reaches in its time can differ, though no verdict did.** In the run before, xarray-7393's patch broke a test in file 2 and one in file 4 (`test_backends_api.py`, `test_dask.py`). In this one, the process with files 1 to 4 reported neither in its time, and six other tests in files 5 to 8 were found. A process stopped at its time limit lost every result in it; since `abfa538` it keeps the outcomes of the tests that ended, and the next run (50898961753) found all eight, with every case's verdict as here.
- **Notes:** on wrong patches, 2 (sympy-19346, two agents), where there were 3: sympy-20801's (CodeStory) changed line that no test ran is now a test it breaks. On fixes, 3, where there were 2: astropy-14508's fix has none now, and the scikit-learn-25102 fix, in both agents' tasks, has one, a bug planted in `BaseEstimator._validate_data` that its tests miss.
- **CrossHair flagged one more patch and one more fix,** sympy-22714's, with the same version.
- **The issue's own examples** (`--task-examples`; reported apart, never counted): llmproof ran an example from the issue on 13 of the 27 tasks. No accepted fix gave what an issue shows, and no wrong patch left an example as it was.

### After 0.1.0, 16 December 2026

The same 30 wrong patches and their accepted fixes, in one run of all three tools: llmproof at `99d1681` (after 0.1.0, before 0.2.0), mutmut 2.4.5 and CrossHair 0.0.111, with 240 seconds per case, and each accepted fix with the test changes its pull request made. 27 ran; the same 3 as before didn't. Every case is in `results/swebench-2026-12-16.json`, and a test checks the figures quoted here against it.

| | llmproof | mutmut | CrossHair |
|---|---|---|---|
| Wrong patches flagged | 3 of 27, and 3 notes of a gap in the tests | 21 of 27 | 2 of 27 |
| Accepted fixes flagged | 0 of 27, and 2 notes of a gap in the tests | 11 of 27 | 2 of 27 |
| Median time per case | 16 s | 10 s | 1 s |

**Against the release candidate:**
- **No flag on an accepted fix** (3 before). sympy-15017's fix, in both agents' tasks, updated the test of the behaviour its issue asks to change; it now runs with that update, and llmproof sets aside a test the change edits. sympy-13031's fix changes `col_join` and `row_join`, which `hstack` and `vstack`, named in the issue, call; since `1f5a68e`, a change in a function that a function the intent names calls counts as asked for.
- **Two notes fewer on accepted fixes:** sympy-19346's fix, in both agents' tasks, now runs with the tests it added, which cover its change. For the same reason, mutmut's planted bugs survive in 11 fixes, not 14.
- **The same 3 wrong patches flagged, with the same kinds of proof.** sympy-15017's two wrong patches change the mutable array, which the fix leaves alone, and break sympy's old test of a rank-0 array's length, which neither updates.
- HARDENING.md's L4 asks for no counted flag on a correct fix. This run has none, so L4 is done.
- **A median of 16 s a case, where it was 12 s.** Where the 4 s went is not yet measured. This run also ran each issue's own examples (next).
- **The issue's own examples** (`--task-examples`, new since the release candidate; reported apart, never counted): llmproof ran an example from the issue on 11 of the 27 tasks. No accepted fix gave what an issue shows, and no wrong patch left an example as it was: on these tasks, the examples neither confirmed a fix nor caught a wrong patch.
- **A run on 15 December**, at `2b3ceeb` (run 49553584917), had the same counts, except that sympy-15017's change to the mutable array was only a note. The issue's "rank-0" named `Matrix.rank`, which keeps a list in a variable named `zeros`; llmproof took the variable for a call of the arrays' `zeros`, which calls the changed `_new`, so the change looked asked for. Since `99d1681` a call is read as it is written, and a variable is never a call.

### At the release candidate, 14 December 2026

The same 30 wrong patches and their accepted fixes, in one run of all three tools: llmproof 0.1.0rc1 (`26340ba`), mutmut 2.4.5 and CrossHair 0.0.111, with 240 seconds per case. 27 ran. Of the other 3, two need a Python older than 3.9 and one wrong patch no longer applies. Every case is in `results/swebench-0.1.0rc1.json`, and a test checks the figures quoted here against it.

| | llmproof | mutmut | CrossHair |
|---|---|---|---|
| Wrong patches flagged | 3 of 27, and 3 notes of a gap in the tests | 21 of 27 | 2 of 27 |
| Accepted fixes flagged | 3 of 27, and 4 notes of a gap in the tests | 14 of 27 | 2 of 27 |
| Median time per case | 12 s | 10 s | 1 s |

**Against October:**
- **Two more flags on accepted fixes, both on sympy-15017.** Since 16 November, a test of yours that passes on the base and fails on the change is a proof of its own. sympy's `test_ndim_array_initiation` asserts that a rank-0 array has length 0. The issue asks for length 1, the accepted fix gives 1, and so the fix fails that test; the project updated the test in the same fix. The flag is true, but it is about a change the fix makes on purpose. llmproof can't yet tell a test that the intent asks to change from one it doesn't. The task's two wrong patches fail the same test, besides the difference October found.
- **Everything else is as it was:** the same 3 wrong patches flagged (sphinx-8593, and sympy-15017 for both agents), the same notes, sympy-13031's side effect on its fix, and mutmut's and CrossHair's counts.
- HARDENING.md's L4 asks for no counted flag on a correct fix. This run had 3, so L4 stayed open until the next.

### Pilot, 29 October 2026

30 wrong patches from three agents (OpenHands, CodeStory, LearnByInteract), taking turns between projects. llmproof was at commit `2aea0c5`. 27 of the 30 ran; the other 3 need a Python older than 3.9.

| | |
|---|---|
| Wrong patches with proof | 6 of 27 |
| – a behaviour change the accepted fix doesn't make | 3 |
| – a change no test covers | 3 (one is flagged on its accepted fix too) |
| Accepted fixes with proof | 5 of 27: 1 behaviour change, a side effect of the fix (sympy-13031, below); 4 test gaps (2 changed lines no test runs, 2 planted bugs the tests miss) |
| Time per check | median 11 s, slowest 109 s |
| Cloud time | about 250 job-minutes, over four runs |

**The three behaviour changes:**
- **sphinx-8593 (CodeStory) is a regression, and llmproof proves it.** The patch changes `extract_metadata`: for `':meta '` it used to return `{}` and now returns `{'': ''}`. That is the function whose developer test the patch fails, `test_extract_metadata`. On the accepted fix, llmproof finds nothing.
- **sympy-15017 (two agents) differs from the accepted fix; whether that is the bug is unclear.** The issue asks that rank-0 arrays have length 1. The accepted fix changes the immutable array. Both patches change the mutable array as well, which may be no bug.

**What the pilot says:**
- llmproof proves particular kinds of wrongness, and only on code it can run:
  - a behaviour change against the base;
  - a crash on an input the types allow;
  - a change the tests don't run, or a planted bug they miss.
- Most of these patches are wrong in the way the issue itself defines: a test that encodes the issue's expected answer catches them. llmproof doesn't know that answer, and it never sees the hidden tests.
- Where a patch also changes behaviour the issue didn't ask about, as sphinx-8593 did, llmproof shows it, with a test.
- The flags on accepted fixes are, with one exception, true statements about the projects' tests. The exception, sympy-13031, is true too, but about the fix itself: the issue is about `hstack` and `vstack` on empty matrices, and the fix makes an empty sparse matrix's `col_join` and `row_join` read the other argument's shape. Given a list (`[]`) instead of a matrix, they now raise `AttributeError` where they used to return a matrix. sympy only promises to take matrices there, but has no type hints to say so, so llmproof tried a list. (Read again on 16 November from the run's results: until then this said the change was one the issue asked for.)

**What the runs fixed in llmproof:**
- **Compiled packages.** The old version of a package with compiled parts (scikit-learn, matplotlib) couldn't be imported from a copy of the base commit, because git doesn't keep built files. It now runs where the package is installed, with each changed file swapped back to its old text.
- **Test runners.** SWE-bench's sympy environments have no pytest. The benchmark installs it offline in those; before that, llmproof could plant no bugs in 14 of the tasks.

### Compared with mutmut and CrossHair, 29 October 2026

The same 27 patches and their fixes, in the same containers, with each tool given the same test files (the task's existing ones) and the same 240 seconds per case. llmproof was at `a1959bd`.
- **mutmut 2.4.5** plants bugs in the changed lines only (`--use-patch-file`) and runs those tests against each one. As anyone setting it up would, the benchmark deselects the tests that already fail, since mutmut only starts from a clean run. llmproof sets them aside by itself.
- **CrossHair 0.0.111** runs `diffbehavior` on up to six of the changed functions: it searches for an input on which the old and new versions differ.

llmproof's flags are its proofs that a change does something wrong (a behaviour change, a crash, a test of yours it breaks). Its notes of a gap in the tests (a changed line no test runs, or a planted bug they miss) are counted apart, beside the flags: they say something true about the project's tests whichever patch is right. Until 15 November this table counted them as flags (6 and 5).

To run it: Actions → swebench → Run workflow, with stage `run`. The `tools` input names the tools, and runs all three by default. The `only` input runs just the cases it names, as the table names them (`CodeStory/sympy__sympy-13031`), comma-separated. mutmut is built from source in a job that can read nothing, so the job that can read this repository runs only llmproof's code. The summary says, for each developer test a wrong patch fails, where it was for llmproof: proven, in the fix's own test files, in another test file it ran, or in one it didn't run. Each is also run by itself, on the patch and on the old code: only a test that fails on the patch and passes on the old code can prove the patch wrong.

| | llmproof | mutmut | CrossHair |
|---|---|---|---|
| Wrong patches flagged | 3 of 27, and 3 notes of a gap in the tests | 21 of 27 | 2 of 27 |
| – flags that show what is wrong | 3 | none | none |
| Accepted fixes flagged | 1 of 27, and 4 notes of a gap in the tests | 14 of 27 | 2 of 27 |
| – flags that are not true problems | 1: a side effect of the fix, on a list where sympy takes a matrix | not separated: mutmut doesn't tell a test gap from a bug that changes nothing | 2: both on inputs the function never gets |
| What a flag comes with | a test, run twice, and the input that breaks the code | how many planted bugs survived, per file | an input where the versions differ |
| Median time per case | 8 s | 11 s | 1 s |
| Slowest case | 98 s | 96 s | 18 s |

**What the flags show:**
- **llmproof's three that show what is wrong:**
  - sphinx-8593, the proven regression above.
  - sympy-15017, both agents. The accepted fix changes the immutable array only. Both patches also change the mutable and sparse arrays, and llmproof proves the difference: a rank-0 mutable array's length goes from 0 to 1. That is probably what PatchDiff's failing developer test checks; the benchmark doesn't see that test, so this is not confirmed.
- **llmproof's other flags are test gaps,** each with a test that proves no test runs the changed line (sympy-19346 for both agents, sympy-20801), on wrong patches and fixes alike.
- **mutmut flags most patches, right or wrong** (78% of the wrong ones, 52% of the fixes). A surviving planted bug says the tests are weak where the patch changed code, which is true of wrong patches and fixes alike. mutmut doesn't separate the planted bugs that change no result, which no test could catch, from real test gaps, and it writes no tests.
- **CrossHair's four flags are all on inputs the code never gets.** Three are a different exception for nonsense input (strings passed as matrices, `method=10` in requests). The fourth is an integer passed to astropy's float formatter. These projects have no type hints, so CrossHair can only guess what each argument is.

**The projects' own tests catch two more.** On sympy-22456 and sympy-24443, an existing test (`test_ast_replace`, `test_check_homomorphism`) fails on the wrong patch and passes on the accepted fix. llmproof and mutmut both set such tests aside as already failing. A test that fails on the change and passes on the base is proof in itself, and llmproof doesn't report it yet. (21 December: it reports both; see that run above.)

**Getting mutmut to run took three of the four runs.** mutmut 2 stops unless it finds the tests in `./tests` or `./test`, while most of these projects keep theirs inside the package (pass `--tests-dir`). `--use-patch-file` needs the optional `whatthepatch` package. And it needs every test to pass before it plants anything. The four runs used 260 job-minutes.

**Still to do:**
- Report an existing test that fails on the change and passes on the base, as a proof of its own (done on 16 November; see the December run above).
- Inputs for objects like sympy's expressions, which untyped scientific code takes. Since December, those your tests
  pass are recorded (`--test-calls`): first expressions made by a call, then objects made from their state, and on
  21 December numbers like `Float`, made with arguments and then given state.
- Show what differs between two objects whose text is the same, such as `<MutableDenseNDimArray object>` before and after.

## Speed

`speed.py` times llmproof on [llmshift](https://github.com/DeChuks-hub/llmshift), at pinned commits, so that every time compares like with like:

```text
git clone https://github.com/DeChuks-hub/llmshift ~/Documents/bench/llmshift
git -C ~/Documents/bench/llmshift checkout --detach d57d29f
git -C ~/Documents/bench/llmshift worktree add --detach ../llmshift-9a36b94 9a36b94
python benchmarks/speed.py edit
```

The cases:
- **edit:** one agent's edit, 9a36b94 against its parent: 6 changed functions, 34 planted bugs.
- **branch:** the whole branch since 8efa417, at d57d29f.
- **hook:** the edit with the Claude Code hook's settings: 150 inputs per function, at most 20 planted bugs, and a 60 s budget. What counts here is how many planted bugs get a verdict in time.
- **turn:** the agent's next turn after the hook checked the edit. The agent adds `turn/test_windows_rules.py` (the test for the gap llmproof found) to llmshift's tests, and the hook checks again. Warm, the first turn's check runs first and isn't timed; each timed turn's verdicts are compared with a full check of the same state, from nothing and with no budget.
- **agent:** the same turn as the agent lives it, through `llmproof hook` and its 10 s budget (`hook_driver.py`). A run's time is how long the agent waited for the hook's answer; the record adds when the check behind it, which goes on in the background, was done, and its verdicts are compared with a full check as the turn's are.

A measurement is a cold run (no `.llmproof` folder), three warm runs (only the map of which tests reach which code kept, as a second run would see it), and a cold run again. Each run records its work: the functions checked, the inputs tried, each planted bug and its verdict, the findings, and anything left out. A faster run that did less work is marked. After the runs, the false-alarm corpus (`tests/false_alarms`) runs with the same llmproof. `--rev REV` times llmproof as committed at REV. Runs wait while a render is going, and run below normal priority. Every measurement is added to `speed-results.json`.

`breakdown.py` shows where one run's time goes, by phase and by process: how long each kind of process took, how many tests it ran and their seconds as pytest timed them, the rest outside the tests (start, imports, collection, exit, removing its temporary folder), and llmproof's own costs in between. `python benchmarks/breakdown.py edit` profiles the working tree on the edit, warm.

### Results, November 2026 (one laptop: Windows 11, 12 logical cores, 16 GB)

| llmproof | case | warm (median of 3) | cold (first, last) | notes |
|---|---|---|---|---|
| ac26bc1, before this round's speed work | edit | 321.1 s | 458.9 s, 441.2 s | |
| 111e305 (4 November) | edit | 109.3 s | 192.4 s, 191.7 s | |
| 5c3a5ae (12 November, laptop busier) | edit | 173.3 s | 224.2 s, 370.2 s | 111e305 the same day: 169.0 s warm |
| ac26bc1 | hook | 56.9 s | 125.2 s, 120.7 s | none of the 20 planted bugs decided in the 60 s budget |
| 66a7f86 (13 November, laptop busy) | turn | 56.4 s | 98.7 s, 105.9 s | warm: all 20 decided, as a full check decides them, in two of three turns |
| a575bf9 (14 November, on battery) | agent | 10.1 s | 10.0 s, 10.1 s | how long the agent waited; the check behind it, in the background, was done after 81.0 s warm (median), 103.6 s and 152.4 s cold, with all 20 decided as a full check decides them, in every run |

Every run did the same work as the others of its case (the turn's: the same verdicts as a full check whenever all were decided), and the false-alarm corpus found no false alarm with any of these versions. On the edit, the floor with the default four workers is about 75 to 80 s: the two planted bugs llmshift's tests let through must each pass all 170 tests that run their line, in fresh processes, after the run that maps which test runs which line.
