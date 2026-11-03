// What llmproof's JSON result becomes in the editor, with no VS Code in it, so it can be tested on its own.
// The result is read as data: it may come from .llmproof/last.json, which a repository could have committed,
// so every field is type-checked and turned into plain text, and nothing in it is ever run.

export type Severity = "error" | "warning";

export interface Mark {
  file: string; // where to show it, from the project's root
  line: number; // 1-based
  severity: Severity;
  message: string;
  kind: string;
  test: string; // the proof's test file, from the project's root
}

export interface Summary {
  verdict: string;
  marks: Mark[];
  notes: string[];
}

// Proof of a bug or a regression; the rest are proof of a gap in the tests.
const BUGS = new Set(["changed", "crash", "contract"]);

function text(value: unknown, limit = 300): string {
  if (typeof value !== "string" && typeof value !== "number") {
    return "";
  }
  return String(value).split(/\s+/).join(" ").trim().slice(0, limit);
}

function table(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

// A path inside the project, never one that climbs out of it or starts at a drive or a root.
export function insidePath(value: unknown): string | null {
  const path = text(value, 400).replace(/\\/g, "/");
  if (!path || path.startsWith("/") || /^[A-Za-z]:/.test(path) || path.split("/").includes("..")) {
    return null;
  }
  return path;
}

export function summarize(json: string): Summary {
  let data: Record<string, unknown>;
  try {
    data = table(JSON.parse(json));
  } catch {
    return { verdict: "unreadable", marks: [], notes: ["llmproof's result could not be read"] };
  }
  const findings = Array.isArray(data.findings) ? data.findings : [];
  const marks: Mark[] = [];
  for (const raw of findings.slice(0, 50)) {
    const f = table(raw);
    const where = table(f.suspect).file ? table(f.suspect) : f;
    const file = insidePath(where.file);
    if (file === null) {
      continue;
    }
    const kind = text(f.kind, 20);
    const test = insidePath(table(f.test).file) ?? "";
    const pair = f.expected || f.actual ? ` — expected ${text(f.expected, 160)}; got ${text(f.actual, 160)}` : "";
    marks.push({
      file,
      line: Math.max(1, Math.floor(Number(where.line)) || 1),
      severity: BUGS.has(kind) ? "error" : "warning",
      message: `${text(f.title, 80)}: ${text(f.input, 200)}${pair}. Proof: ${test || "(no test file)"}`,
      kind,
      test,
    });
  }
  const notes = Array.isArray(data.notes) ? data.notes.map((n) => text(n, 300)).filter(Boolean).slice(0, 20) : [];
  return { verdict: text(data.verdict, 20) || "unknown", marks, notes };
}

// The workspace's llmproof.base as arguments: a commit, branch or tag, never an option or more than one word.
export function baseArgs(value: unknown): string[] {
  if (typeof value !== "string" || !/^[A-Za-z0-9_][A-Za-z0-9_./^~@{}-]{0,199}$/.test(value)) {
    return [];
  }
  return ["--base", value];
}

// Whether .llmproof/last.json is llmproof's own, from `git ls-files -- .llmproof` (null when git failed): a file
// git tracks came with a commit, and may hold any findings its author liked.
export function trustLast(gitListing: string | null): boolean {
  return gitListing !== null && gitListing.trim() === "";
}

export function statusText(summary: Summary): string {
  const count = summary.marks.length;
  return `llmproof: ${summary.verdict.toUpperCase()}${count ? ` (${count})` : ""}`;
}
