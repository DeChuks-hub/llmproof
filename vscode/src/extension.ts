// The llmproof extension: "llmproof: Check this change" runs llmproof check on the workspace and shows each
// finding as a problem at the line it points to, with a quick fix that opens the test proving it.
//
// It starts llmproof with execFile and an argument list, never through a shell. The command and its options
// come only from your own settings (llmproof.path and llmproof.args are machine-scoped); a workspace can only
// name the base to compare with. The extension doesn't run at all in a workspace you haven't trusted, since
// llmproof runs the project's code.
import { execFile } from "node:child_process";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import * as path from "node:path";
import * as vscode from "vscode";
import { type Summary, baseArgs, insidePath, statusText, summarize, trustLast } from "./findings";

let problems: vscode.DiagnosticCollection;
let status: vscode.StatusBarItem;
let running = false;

export function activate(context: vscode.ExtensionContext): void {
  problems = vscode.languages.createDiagnosticCollection("llmproof");
  status = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 10);
  status.text = "llmproof";
  status.tooltip = "llmproof: check this change";
  status.command = "llmproof.check";
  status.show();
  context.subscriptions.push(
    problems,
    status,
    vscode.commands.registerCommand("llmproof.check", () => check()),
    vscode.commands.registerCommand("llmproof.showLast", () => showLast(true)),
    vscode.languages.registerCodeActionsProvider({ scheme: "file" }, new OpenProof(), {
      providedCodeActionKinds: [vscode.CodeActionKind.QuickFix],
    }),
    vscode.workspace.onDidSaveTextDocument(() => {
      if (vscode.workspace.getConfiguration("llmproof").get<boolean>("checkOnSave")) {
        void check();
      }
    }),
  );
  void showLast(false); // what the last run found, if one left .llmproof/last.json
}

export function deactivate(): void {}

function folder(): vscode.WorkspaceFolder | undefined {
  return vscode.workspace.workspaceFolders?.[0];
}

function run(command: string, args: string[], cwd: string, token: vscode.CancellationToken): Promise<string> {
  return new Promise((resolve) => {
    const child = execFile(command, args, { cwd, windowsHide: true, maxBuffer: 16 * 1024 * 1024 }, (error, stdout, stderr) => {
      // llmproof exits 1 when it has proof: that is a result, not a failure, so the output decides
      resolve(`${stderr}\n${stdout}\n${error && !("code" in error) ? String(error.message) : ""}`.trim());
    });
    token.onCancellationRequested(() => child.kill());
  });
}

async function check(): Promise<void> {
  const root = folder();
  if (!root || running) {
    return;
  }
  running = true;
  const config = vscode.workspace.getConfiguration("llmproof");
  const command = config.get<string>("path") || "llmproof";
  const extra = [
    ...baseArgs(config.get<unknown>("base")),
    ...(config.get<unknown[]>("args") ?? []).filter((a): a is string => typeof a === "string"),
  ];
  const scratch = await mkdtemp(path.join(tmpdir(), "llmproof-vscode-"));
  const out = path.join(scratch, "result.json");
  status.text = "$(sync~spin) llmproof";
  try {
    const log = await vscode.window.withProgress(
      { location: vscode.ProgressLocation.Notification, title: "llmproof is checking the change", cancellable: true },
      (_progress, token) => run(command, ["check", root.uri.fsPath, "--json-out", out, "--quiet", ...extra], root.uri.fsPath, token),
    );
    let json: string;
    try {
      json = await readFile(out, "utf8");
    } catch {
      status.text = "llmproof";
      void vscode.window.showErrorMessage(`llmproof gave no result (${command}): ${log.slice(-400) || "it did not start"}`);
      return;
    }
    show(root, summarize(json), true);
  } finally {
    running = false;
    await rm(scratch, { recursive: true, force: true });
  }
}

function writtenHere(root: string): Promise<boolean> {
  return new Promise((resolve) => {
    execFile("git", ["ls-files", "--", ".llmproof"], { cwd: root, windowsHide: true }, (error, stdout) =>
      resolve(trustLast(error ? null : String(stdout))),
    );
  });
}

async function showLast(say: boolean): Promise<void> {
  const root = folder();
  if (!root) {
    return;
  }
  if (!(await writtenHere(root.uri.fsPath))) {
    if (say) {
      void vscode.window.showInformationMessage("llmproof shows only results it wrote here: run llmproof: Check this change.");
    }
    return;
  }
  try {
    show(root, summarize(await readFile(path.join(root.uri.fsPath, ".llmproof", "last.json"), "utf8")), say);
  } catch {
    if (say) {
      void vscode.window.showInformationMessage("llmproof has no result for this workspace yet: run llmproof: Check this change.");
    }
  }
}

function show(root: vscode.WorkspaceFolder, summary: Summary, say: boolean): void {
  problems.clear();
  const byFile = new Map<string, vscode.Diagnostic[]>();
  for (const mark of summary.marks) {
    const line = mark.line - 1;
    const problem = new vscode.Diagnostic(
      new vscode.Range(line, 0, line, Number.MAX_SAFE_INTEGER),
      mark.message,
      mark.severity === "error" ? vscode.DiagnosticSeverity.Error : vscode.DiagnosticSeverity.Warning,
    );
    problem.source = "llmproof";
    problem.code = { value: mark.kind, target: vscode.Uri.parse("https://github.com/DeChuks-hub/llmproof#what-it-finds") };
    if (mark.test) {
      const test = vscode.Uri.joinPath(root.uri, mark.test);
      problem.relatedInformation = [
        new vscode.DiagnosticRelatedInformation(new vscode.Location(test, new vscode.Position(0, 0)), "the test that proves it"),
      ];
    }
    const list = byFile.get(mark.file) ?? [];
    list.push(problem);
    byFile.set(mark.file, list);
  }
  for (const [file, list] of byFile) {
    problems.set(vscode.Uri.joinPath(root.uri, file), list);
  }
  status.text = statusText(summary);
  if (say) {
    const verdict = summary.verdict.toUpperCase();
    void vscode.window.showInformationMessage(
      summary.marks.length ? `llmproof: ${verdict}, ${summary.marks.length} proof(s) in the Problems panel.` : `llmproof: ${verdict}.`,
    );
  }
}

// The quick fix on an llmproof problem: open the test that proves it, if it is one of llmproof's own.
class OpenProof implements vscode.CodeActionProvider {
  provideCodeActions(_document: vscode.TextDocument, _range: vscode.Range, context: vscode.CodeActionContext): vscode.CodeAction[] {
    const actions: vscode.CodeAction[] = [];
    for (const problem of context.diagnostics) {
      const test = problem.source === "llmproof" ? problem.relatedInformation?.[0]?.location.uri : undefined;
      const root = test ? vscode.workspace.getWorkspaceFolder(test) : undefined;
      const rel = test && root ? insidePath(path.relative(root.uri.fsPath, test.fsPath)) : null;
      if (!test || !rel || !rel.startsWith(".llmproof/")) {
        continue;
      }
      const action = new vscode.CodeAction("Open the test that proves it", vscode.CodeActionKind.QuickFix);
      action.command = { command: "vscode.open", title: "Open the test that proves it", arguments: [test] };
      action.diagnostics = [problem];
      actions.push(action);
    }
    return actions;
  }
}
