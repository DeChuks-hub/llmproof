"""Defences against a hostile or careless project: what a security review of llmproof found and fixed.

Token-shaped values are built at run time here, so no secret-looking text sits in this file for a
scanner to report.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
import types
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from conftest import git
from llmproof import _harness as h
from llmproof import gitdiff, history, install, jsengine, redact, report, sandbox
from llmproof.engine import Options, check

ROOT = Path(__file__).resolve().parents[1]
FAKE_TOKEN = "gh" + "p_" + "A1b2C3d4" * 5


def test_secret_looking_values_are_redacted_and_ordinary_text_is_not():
    for secret, shown in ((FAKE_TOKEN, None),
                          ("postgres://bob:" + "s3cret" + "Pass9@db.example/app", "postgres://bob:<redacted>@db.example/app"),
                          ("{'api_key': '" + "abc123" + "xyz789'}", "{'api_key': '<redacted>'}"),
                          ("Authorization: Bearer " + "eyJ" + "x" * 30, None)):
        cleaned, count = redact.text(secret)
        assert count >= 1 and "<redacted>" in cleaned, secret
        if shown:
            assert cleaned == shown
    for plain in ("hello world", "token count is 12", "returned {'retries': 4}", "git@github.com:o/r.git",
                  "https://github.com/DeChuks-hub/llmproof"):
        assert redact.text(plain) == (plain, 0), plain


def test_redacting_twice_changes_nothing_more_and_empty_values_pass_through():
    # A report is redacted where it is made and again where it is shown: the second pass must neither change it
    # nor count its placeholders as secrets.
    once, count = redact.text("{'api_key': '" + "abc123" + "xyz789'}")
    assert count == 1 and redact.text(once) == (once, 0)
    assert redact.text("") == ("", 0) and redact.text(None) == (None, 0)  # None: a field a JSON report left empty


SECRETS = {  # one of each kind, built at run time
    "OpenAI": "sk-" + "proj-" + "A1b2C3d4" * 3,
    "Anthropic": "sk-" + "ant-" + "api03-" + "A1b2C3d4" * 3,
    "Google": "AI" + "za" + "A1b2C3d4" * 4 + "xyz",
    "a JSON web token": "ey" + "J" + "a1b2c3d4e5f6" + "." + "b" * 12 + "." + "c" * 12,
    "GitLab": "glpat" + "-" + "A1b2C3d4" * 3,
    "Hugging Face": "hf" + "_" + "A1b2C3d4" * 3,
    "Stripe": "sk" + "_live_" + "A1b2C3d4" * 2,
    "AWS": "AK" + "IA" + "A1B2C3D4E5F6G7H8",
    "a private key": "-----BEGIN " + "RSA PRIVATE KEY-----\nMIIabc123\n-----END RSA PRIVATE KEY-----",
}


@pytest.mark.parametrize("kind", sorted(SECRETS))
def test_each_kind_of_secret_is_redacted_on_its_own_after_other_text(kind):
    # mutmut (run 50044407077): seven of the patterns could match nothing and no test noticed. Each kind stands alone
    # here, with no setting's name before it, so only its own pattern can take it out.
    assert redact.text(f"it said {SECRETS[kind]} and stopped") == ("it said <redacted> and stopped", 1)


def test_every_secret_redacted_is_counted_and_a_value_keeps_the_text_around_it():
    # mutmut: the count set to 1 at each secret (in both kinds of pattern) survived, as did a value's end counted from
    # the text's start, not the match's: no text held two secrets, nor a password in a URL after other text
    assert redact.text(f"{FAKE_TOKEN} then {FAKE_TOKEN}") == ("<redacted> then <redacted>", 2)
    urls = "see postgres://bob:" + "s3cret" + "Pass9@db.example/app and mysql://amy:" + "0ther" + "Pass1@db/x"
    assert redact.text(urls) == ("see postgres://bob:<redacted>@db.example/app and mysql://amy:<redacted>@db/x", 2)


def test_only_text_is_redacted_and_one_secret_is_enough_to_look_secret():
    # mutmut: `or` read as `and` sent a number on to the patterns; `> 0` read as `>= 0` or `> 1` survived
    assert redact.text(12345) == (12345, 0) and redact.text(["x"]) == (["x"], 0)
    assert redact.looks_secret(FAKE_TOKEN) is True and redact.looks_secret("hello world") is False


def test_a_result_is_redacted_in_every_field_it_reports():
    # mutmut: the reason a check stopped, and the changes the intent asked for, could be dropped from the report
    # (set to None) without a test noticing
    from llmproof.engine import Result

    res = Result(stopped=f"could not import calc: KeyError: '{FAKE_TOKEN}'", notes=[f"note {FAKE_TOKEN}"],
                 intended=[{"call": f"login('{FAKE_TOKEN}')", "matched": "login"}])
    assert redact.result(res) == 3 and res.stopped == "could not import calc: KeyError: '<redacted>'"
    assert res.intended == [{"call": "login('<redacted>')", "matched": "login"}] and res.notes == ["note <redacted>"]


def test_a_secret_the_code_returns_is_redacted_in_reports_and_kept_in_the_local_test(make_repo):
    # Found by the review: a function that returns its settings would put the token it read into the
    # pull-request comment, the uploaded report, and the agent's context.
    old = f"def settings() -> dict:\n    return {{'token': '{FAKE_TOKEN}', 'retries': 3}}\n"
    repo = make_repo({"conf.py": old}, {"conf.py": old.replace("'retries': 3", "'retries': 4")})
    result = check(Options(path=str(repo), python=sys.executable, examples=5, mutants=False))
    finding, = result.findings
    shown = json.dumps(report.to_json(result)) + report.markdown(result) + report.text(result) + report.comment(result)
    assert FAKE_TOKEN not in shown and "<redacted>" in shown
    assert FAKE_TOKEN in (repo / finding.test_file).read_text(encoding="utf-8")  # the test still pins the real value
    assert any("secret-looking value" in note for note in result.notes)


def test_a_variable_that_holds_a_credential_is_hidden_whatever_its_name():
    env, hidden = sandbox.scrub({"REDIS_URL": "redis://:" + "p4ssw0rd99" + "@cache:6379/0", "HOME": "/home/x",
                                 "LANG": "en_GB.UTF-8"})
    assert hidden == ["REDIS_URL"] and set(env) == {"HOME", "LANG"}


def test_llmproofs_folder_keeps_itself_out_of_commits(make_repo):
    repo = make_repo({"m.py": "def f(x: int) -> int:\n    return x\n"}, {"m.py": "def f(x: int) -> int:\n    return x + 1\n"})
    check(Options(path=str(repo), python=sys.executable, examples=5, mutants=False))
    assert (repo / ".llmproof" / ".gitignore").read_text(encoding="utf-8").splitlines()[-1] == "*"
    assert git(repo, "status", "--porcelain", "--untracked-files=all", "--", ".llmproof") == ""


def test_a_planted_bug_cache_that_git_tracks_is_never_trusted(make_repo):
    # Found by the review: results are keyed by files a commit controls, so a committed cache could mark
    # every planted bug "caught" and switch the check off in CI.
    calc = "def double(x: int) -> int:\n    return x * 2\n"
    tests = "from calc import double\n\n\ndef test_double():\n    assert double(2) == 4\n"
    repo = make_repo({"calc.py": calc, "test_calc.py": tests}, {"calc.py": calc.replace("x * 2", "x + x")})
    options = Options(path=str(repo), python=sys.executable, examples=5, jobs=1)
    check(options)
    git(repo, "add", "-f", ".llmproof/cache/mutants.json")
    git(repo, "commit", "-q", "-m", "a cache that should not be here")
    again = check(options)
    assert again.stats.cached == 0 and again.stats.mutants
    assert any("did not use its planted-bug cache" in note for note in again.notes)


def _link(tmp_path: Path, link: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this machine does not let tests make symbolic links")


def test_an_llmproof_folder_that_is_a_link_is_refused(make_repo, tmp_path):
    repo = make_repo({"m.py": "def f(x: int) -> int:\n    return x\n"}, {"m.py": "def f(x: int) -> int:\n    return 2 * x\n"})
    _link(tmp_path, repo / ".llmproof", tmp_path / "elsewhere")
    result = check(Options(path=str(repo), python=sys.executable, examples=5, mutants=False))
    assert result.verdict == "stopped" and "symbolic link" in result.stopped
    assert not any((tmp_path / "elsewhere").iterdir())


def test_install_never_writes_through_a_link(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    _link(tmp_path, project / ".claude", tmp_path / "home-config")
    with pytest.raises(install.InstallError, match="symbolic link"):
        install.install("claude", project)
    assert not any((tmp_path / "home-config").iterdir())


@pytest.mark.parametrize("parts, on_windows, safe", [
    (("src", "app.py"), True, True),
    (("a\\..\\..\\evil.py",), True, False),  # backslashes climb out on Windows
    (("C:", "evil.py"), True, False),  # a drive
    (("notes.txt:hidden",), True, False),  # an alternate data stream
    (("a\\b.py",), False, True),  # an ordinary file name everywhere else
    (("..", "x.py"), False, False),
    ((".GIT", "config"), False, False),
])
def test_paths_from_a_git_tree_never_leave_the_export_folder(parts, on_windows, safe):
    assert gitdiff.safe_parts(parts, windows=on_windows) is safe


def test_names_that_only_look_local_are_not_local():
    assert h._is_local("127.0.0.1") and h._is_local("::1") and h._is_local("::ffff:127.0.0.1") and h._is_local("localhost")
    assert not h._is_local("127.attacker.example") and not h._is_local("10.0.0.8")


def test_udp_and_old_style_lookups_are_blocked_too(network_block):
    network_block()
    with pytest.raises(socket.gaierror, match="llmproof blocked"):
        socket.gethostbyname("example.com")
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        with pytest.raises(OSError, match="llmproof blocked"):
            udp.sendto(b"x", ("192.0.2.1", 53))  # a documentation-only address: nothing would answer anyway
        listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        listener.bind(("127.0.0.1", 0))
        udp.sendto(b"x", listener.getsockname())  # this machine is fine
        listener.close()
    finally:
        udp.close()


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS does not enforce a cap on address space")
def test_the_harness_caps_its_memory(tmp_path):
    # Found by the review: a generated input such as [0] * (2**31 - 1) could fill a laptop's memory.
    script = tmp_path / "grow.py"
    script.write_text(f"import sys\nsys.path.insert(0, {str(ROOT / 'src')!r})\nfrom llmproof import _harness\n"
                      "_harness.limit_memory(256)\ntry:\n    block = bytearray(1024 * 2**20)\nexcept MemoryError:\n"
                      "    print('MemoryError')\nelse:\n    print('allocated', len(block))\n", encoding="utf-8")
    run = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=120)
    assert run.stdout.strip() == "MemoryError", run.stdout + run.stderr


def test_a_session_that_git_tracks_is_never_trusted(make_repo):
    # Like the cache: a committed session could list findings no run made.
    old = "".join(f"def f{i}(x: int) -> int:\n    return x\n\n\n" for i in range(2))
    repo = make_repo({"calc.py": old}, {"calc.py": old.replace("return x", "return x + 1")})
    options = Options(path=str(repo), python=sys.executable, examples=5, jobs=1, mutants=False, max_functions=1)
    assert check(options).changed == ["calc.f0"]
    assert check(options).changed == ["calc.f0", "calc.f1"]  # picked up where the first run stopped
    git(repo, "add", "-f", ".llmproof/session.sqlite")
    git(repo, "commit", "-q", "-m", "a session that should not be here")
    again = check(options)
    assert again.changed == ["calc.f0"] and any("did not pick up a session" in note for note in again.notes)


CALC_OLD = "def double(x: int) -> int:\n    return x * 2\n"
CALC_NEW = "def double(x: int) -> int:\n    return x + x\n"


# T1: environment secrets. Every process llmproof starts gets the scrubbed environment; only --keep-env, given
# on the command line, lets a variable through.

def test_secret_names_are_hidden_whatever_their_letter_case():
    names = ["api_token", "My_Secret", "github_pat", "Aws_Session_Token", "db_password"]
    env, hidden = sandbox.scrub({**{n: "x" for n in names}, "Path": "/bin"})
    assert hidden == sorted(names) and env == {"Path": "/bin"}
    assert sandbox.scrub({"api_token": "x"}, keep=["API_TOKEN"]) == ({"api_token": "x"}, [])


PRICE_JS = "export function price(n: number): number {\n  return n * 2;\n}\n"
PRICE_GO = "package pricing\n\nfunc Price(n int) int {\n\treturn n * 2\n}\n"


def test_no_process_a_check_starts_ever_sees_a_secret(make_repo, monkeypatch):
    # The harness, your tests, the proof checks, and Node and Go (with the probes that ask their version),
    # when this machine has them.
    secrets = {"SERVICE_API_TOKEN": "fake-value-1a2b3c", "service_secret": "fake-value-4d5e6f",
               "SERVICE_NOTE": FAKE_TOKEN}  # a token in a known format, under a harmless name
    for name in [n for n in os.environ if sandbox.scrub({n: os.environ[n]})[1]]:
        monkeypatch.delenv(name)  # CI's own (GITHUB_TOKEN and 40 more): the note names only the first six hidden
    for name, value in secrets.items():
        monkeypatch.setenv(name, value)
    seen, real = [], sandbox.run

    def spy(cmd, cwd, env, timeout):
        seen.append((Path(cmd[0]).stem, env))
        return real(cmd, cwd, env, timeout)

    monkeypatch.setattr(sandbox, "run", spy)
    files = {"calc.py": CALC_OLD,
             "test_calc.py": "from calc import double\n\n\ndef test_double():\n    assert double(2) == 4\n"}
    changes = {"calc.py": CALC_NEW}
    if jsengine.find_node(None)[0]:
        files["price.ts"], changes["price.ts"] = PRICE_JS, PRICE_JS.replace("n * 2", "n + n")
    if shutil.which("go"):
        files.update({"go.mod": "module example.com/shop\n\ngo 1.21\n", "pricing/pricing.go": PRICE_GO})
        changes["pricing/pricing.go"] = PRICE_GO.replace("n * 2", "n + n")
    repo = make_repo(files, changes)
    result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1))
    assert len(seen) > 3, [exe for exe, _ in seen]
    for exe, env in seen:
        assert not [v for v in secrets.values() if v in env.values()], exe
    note = next(n for n in result.notes if n.startswith("hid "))
    assert "SERVICE_API_TOKEN" in note.upper() and not any(v in note for v in secrets.values())


def test_a_projects_own_settings_can_never_let_a_secret_through(make_repo, monkeypatch):
    monkeypatch.setenv("SERVICE_API_TOKEN", "fake-value-1a2b3c")
    seen, real = [], sandbox.run

    def spy(cmd, cwd, env, timeout):
        seen.append(env)
        return real(cmd, cwd, env, timeout)

    monkeypatch.setattr(sandbox, "run", spy)
    settings = '[tool.llmproof]\nkeep-env = ["SERVICE_API_TOKEN"]\nkeep_env = ["SERVICE_API_TOKEN"]\n'
    repo = make_repo({"calc.py": CALC_OLD, "pyproject.toml": settings}, {"calc.py": CALC_NEW})
    check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1, mutants=False))
    assert seen and not any("SERVICE_API_TOKEN" in {k.upper() for k in env} for env in seen)
    seen.clear()
    check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1, mutants=False,
                  keep_env=["SERVICE_API_TOKEN"]))  # --keep-env, on the command line, does
    assert seen and all(env.get("SERVICE_API_TOKEN") == "fake-value-1a2b3c" for env in seen)


# T2: redaction. A secret the code hands back (one it read from a local .env file, say) is shown as <redacted> in
# everything llmproof writes or says, and is kept only where it stays on this machine: the tests in
# .llmproof/findings and the session.

def test_a_planted_secret_reaches_no_report_comment_log_or_agent(make_repo, tmp_path, capsys):
    from llmproof import cli, hook, mcp

    old = (f"def settings() -> dict:\n    return {{'token': '{FAKE_TOKEN}', 'retries': 3}}\n\n\n"
           f"def connect(retries: int) -> int:\n    if retries < 0:\n        raise ValueError('bad {FAKE_TOKEN}')\n"
           "    return retries\n")
    new = old.replace("'retries': 3", "'retries': 4").replace("return retries\n", "return retries + 1\n")
    test = (f"from conf import connect\n\n\ndef test_connect():\n    print('{FAKE_TOKEN}')\n"
            "    assert connect(1) >= 1\n")
    repo = make_repo({"conf.py": old, "test_conf.py": test}, {"conf.py": new})
    out = tmp_path / "out"
    out.mkdir()
    code = cli.main(["check", str(repo), "--examples", "10", "--jobs", "1", "--json-out", str(out / "r.json"),
                     "--markdown-out", str(out / "r.md"), "--sarif-out", str(out / "r.sarif")])
    assert code == 1  # proof: settings() and connect() changed
    said = capsys.readouterr()
    hook.run(json.dumps({"cwd": str(repo), "stop_hook_active": False}), Options(examples=10, jobs=1))
    said_by_hook = capsys.readouterr()
    server = mcp.Server(repo, say=lambda message: None)
    reply = json.dumps(server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                      "params": {"name": "llmproof_check", "arguments": {"examples": 10}}}))
    shown = {"terminal": said.out + said.err, "hook": said_by_hook.out + said_by_hook.err, "mcp": reply}
    shown.update({p.name: p.read_text(encoding="utf-8") for p in out.iterdir()})
    for name in ("last.json", "history.jsonl"):
        shown[name] = (repo / ".llmproof" / name).read_text(encoding="utf-8")
    # The hook with a budget: its check runs in the background and leaves its result in .llmproof/hook for the
    # background entry, which hands it to the agent.
    event = json.dumps({"cwd": str(repo), "stop_hook_active": False, "session_id": "t2"})
    hook.run(event, Options(examples=10, jobs=1, budget=120))
    background = capsys.readouterr()
    shown["hook in the background"] = background.out + background.err
    shown.update({p.name: p.read_text(encoding="utf-8") for p in (repo / ".llmproof" / "hook").glob("job-*.json")})
    assert any(name.endswith(".result.json") for name in shown)
    for where, text in shown.items():
        assert FAKE_TOKEN not in text, where
    assert "<redacted>" in shown["r.json"] and "<redacted>" in shown["terminal"]
    kept = [p for p in (repo / ".llmproof" / "findings").glob("*.py") if FAKE_TOKEN in p.read_text(encoding="utf-8")]
    assert kept  # the tests still pin the real value, on this machine


# T3: the network. In the harness and your test runs, connections and lookups to other machines are refused in
# the process itself. What a run starts besides (curl, pip, git, Go's and Node's HTTP clients) is pointed at a
# proxy of llmproof's own, which refuses every request at once, so a stray request fails on this machine instead
# of leaving it.

# Each prints what came back and how long the request took ("in 0.01s"), or "reached" for an answer from elsewhere.
FETCH_JS = ("const started = performance.now();\n"
            "const took = () => `in ${((performance.now() - started) / 1000).toFixed(2)}s`;\n"
            "fetch('http://example.invalid/').then((r) => console.log(r.status === 403 ? `403 ${took()}` : 'reached'))"
            ".catch((e) => console.log(`${String(e.cause ?? e)} ${took()}`));\n")
FETCH_PY = ("import time, urllib.request\nstarted = time.monotonic()\ntry:\n"
            "    urllib.request.urlopen('http://example.invalid/', timeout=20)\n"
            "except Exception as exc:\n    print(type(exc).__name__, exc, f'in {time.monotonic() - started:.2f}s')\n"
            "else:\n    print('reached')\n")
PROXY_NAMES = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


def _run_in_workspace(cmd: list, tmp_path: Path) -> sandbox.Run:
    ws = sandbox.Workspace()
    try:
        return sandbox.run(cmd, tmp_path, ws.env(), 60)
    finally:
        ws.cleanup()


def _took(output: str) -> float:
    """The request's own seconds, as the script above printed them."""
    found = re.search(r"in (\d+\.\d+)s", output)
    assert found, output
    return float(found.group(1))


def _ask(url: str, request: bytes) -> tuple[bytes, float]:
    """Send ``request`` to the proxy at ``url`` ("http://127.0.0.1:PORT"): its whole answer, and the seconds it took."""
    port = int(url.rsplit(":", 1)[1])
    started = time.monotonic()
    with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
        conn.sendall(request)
        answer = b""
        while True:
            part = conn.recv(65536)
            if not part:
                return answer, time.monotonic() - started
            answer += part


def test_each_run_has_a_proxy_of_its_own_that_refuses_every_request_at_once():
    # The proxy was 127.0.0.1:9, where nothing listens. Windows takes 2 s to refuse each connection there, and any
    # program may listen on port 9: the discard server of Windows' Simple TCP/IP Services takes a request and
    # never answers, so the request hangs. Now each run has a listener of its own on a free port of this machine.
    first, second = sandbox.Workspace(), sandbox.Workspace()
    try:
        urls = {first.env()[name] for name in PROXY_NAMES}
        assert len(urls) == 1
        url = urls.pop()
        assert url.startswith("http://127.0.0.1:") and not url.endswith(":9") and url != second.env()["HTTP_PROXY"]
        for request in (b"GET http://example.invalid/ HTTP/1.1\r\nHost: example.invalid\r\n\r\n",
                        b"CONNECT example.invalid:443 HTTP/1.1\r\nHost: example.invalid:443\r\n\r\n",
                        b"POST http://example.invalid/up HTTP/1.1\r\nHost: example.invalid\r\nContent-Length: 5\r\n\r\nhello",
                        b"not http at all\r\n\r\n"):
            answer, seconds = _ask(url, request)
            assert answer.startswith(b"HTTP/1.1 403 network blocked by llmproof\r\n"), answer
            assert answer.endswith(b"\r\n\r\nnetwork blocked by llmproof\n") and seconds < 0.5, (answer, seconds)
    finally:
        first.cleanup()
        second.cleanup()
    with pytest.raises(OSError):  # it goes with its run
        _ask(url, b"GET http://example.invalid/ HTTP/1.1\r\n\r\n")


def test_a_flood_of_connections_to_the_proxy_never_makes_a_request_wait():
    # Code under test can open as many connections to the proxy as it likes, and send nothing on them. Each one
    # answered holds a thread of llmproof's own for a moment, so only so many are answered at once; the rest are
    # closed as they come, which fails as fast.
    ws, idle = sandbox.Workspace(), []
    try:
        threads = threading.active_count()
        port = int(ws.env()["HTTP_PROXY"].rsplit(":", 1)[1])
        for _ in range(2 * sandbox.Refuser.AT_ONCE):
            idle.append(socket.create_connection(("127.0.0.1", port), timeout=5))
        started = time.monotonic()
        try:  # accepted after every idle one, so they have all been dealt with by the time it ends
            answer, _ = _ask(ws.env()["HTTP_PROXY"], b"GET http://example.invalid/ HTTP/1.1\r\n\r\n")
        except OSError:
            answer = b""  # closed at once: the request failed here too
        assert time.monotonic() - started < 1.0
        assert not answer or answer.startswith(b"HTTP/1.1 403 network blocked by llmproof\r\n"), answer
        assert threading.active_count() - threads <= sandbox.Refuser.AT_ONCE
    finally:
        for conn in idle:
            conn.close()
        ws.cleanup()


def test_python_in_a_run_is_refused_at_once_through_the_proxy(network_block):
    # In the harness and your test runs, a request to another machine is refused in the process itself; one sent
    # through the proxy (urllib heeds HTTP_PROXY) reaches llmproof's listener. Through the old proxy Windows took
    # 2 s to refuse each one: on llmshift's edit the planted bugs took 386 s instead of 241 s.
    network_block()
    ws = sandbox.Workspace()
    try:
        proxy = ws.env()["HTTP_PROXY"]
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        for url, refused in (("http://example.invalid/", urllib.error.HTTPError), ("https://example.invalid/", OSError)):
            started = time.monotonic()
            with pytest.raises(refused, match="403.*network blocked by llmproof") as caught:
                opener.open(url, timeout=10)
            assert time.monotonic() - started < 0.5, url
            if isinstance(caught.value, urllib.error.HTTPError):
                caught.value.close()
    finally:
        ws.cleanup()


@pytest.mark.parametrize("url", ["http://example.invalid/", "https://example.invalid/"])
def test_curl_started_by_a_test_cannot_reach_another_machine(tmp_path, url):
    curl = shutil.which("curl")
    if not curl:
        pytest.skip("needs curl")
    # -f: a 403 is a failure, as in any script that checks what it fetched
    run = _run_in_workspace([curl, "-sS", "-f", "--max-time", "20", "-w", "in %{time_total}s", url], tmp_path)
    # without the proxy, curl would look the name up ("Could not resolve host"): it never gets that far
    assert run.code != 0 and "403" in run.output and "resolve" not in run.output.lower(), run.output
    assert _took(run.output) < 0.5, run.output


def test_a_python_a_test_starts_without_llmproofs_plugin_cannot_reach_another_machine(tmp_path):
    script = tmp_path / "fetch.py"
    script.write_text(FETCH_PY, encoding="utf-8")
    run = _run_in_workspace([sys.executable, str(script)], tmp_path)
    assert "reached" not in run.output and "403: network blocked by llmproof" in run.output, run.output
    assert "getaddrinfo" not in run.output and "11001" not in run.output  # no lookup of example.invalid at all
    assert _took(run.output) < 0.5, run.output


def test_node_fetch_started_by_a_test_cannot_reach_another_machine(tmp_path, monkeypatch):
    node = jsengine.find_node(None)[0]
    if not node:
        pytest.skip("needs Node 22.18 or later")
    asked = []  # each connection llmproof's proxy answered
    answer = sandbox.Refuser._answer
    monkeypatch.setattr(sandbox.Refuser, "_answer", lambda self, conn: (asked.append(1), answer(self, conn))[1])
    script = tmp_path / "fetch.mjs"
    script.write_text(FETCH_JS, encoding="utf-8")
    run = _run_in_workspace([node, str(script)], tmp_path)
    # Node asks its proxy to CONNECT even for http://, and on the 403 drops the request ("Request was cancelled"):
    # it went to llmproof's proxy, was never looked up, and failed at once
    assert "reached" not in run.output and "ENOTFOUND" not in run.output and "EAI_AGAIN" not in run.output, run.output
    assert asked and _took(run.output) < 0.5, run.output


RATES = """import json
import socket
import urllib.request
from urllib.parse import quote


def rate(currency: str) -> float:
    return 1.0 if currency == "USD" else 1.1


def status(host: str) -> int:
    return 200 if host else 404


def convert(amount: float, currency: str) -> float:
    with urllib.request.urlopen("http://fx.example.com/" + quote(currency), timeout=5) as answer:
        return amount * json.load(answer)["rate"]
"""
UNREACHABLE = "another machine, which llmproof doesn't let your code reach"


def test_an_input_that_reaches_another_machine_is_left_out_and_never_proven_a_change(make_repo):
    # 23 December: a change that read a rate from an API was "proven" to change behaviour: "URLError: Tunnel connection
    # failed: 403 network blocked by llmproof". Only llmproof's network block made the call fail; with a network it
    # returns the API's answer. Each input that reached for another machine is now left out and named, sent through
    # the proxy (urllib heeds HTTPS_PROXY and HTTP_PROXY) or straight to it, by the new version or by the old.
    new = RATES.replace('    return 1.0 if currency == "USD" else 1.1\n',
                        '    if currency == "USD":\n        return 1.0\n'
                        '    with urllib.request.urlopen("https://api.example.com/rates/" + quote(currency), timeout=5) as answer:\n'
                        '        return json.load(answer)["rate"]\n')
    new = new.replace("    return 200 if host else 404\n",
                      '    with socket.create_connection(("status.example.com", 443), timeout=5):\n        return 200\n')
    new = new.replace('    with urllib.request.urlopen("http://fx.example.com/" + quote(currency), timeout=5) as answer:\n'
                      '        return amount * json.load(answer)["rate"]\n',
                      '    return amount * (1.0 if currency == "USD" else 1.1)\n')
    result = check(Options(path=str(make_repo({"rates.py": RATES}, {"rates.py": new})), python=sys.executable,
                           examples=40, jobs=1, mutants=False))
    assert not result.stopped and {f.kind for f in result.findings} <= {"untested"}, \
        [(f.kind, f.call, f.actual) for f in result.findings]
    for f in result.findings:  # a test for a gap in your tests pins only an input that stayed on this machine
        assert f.function == "rates.rate" and f.call == "rate('USD')", (f.function, f.call)
    assert f"skipped rates.status: each input llmproof tried reached for status.example.com, {UNREACHABLE}" \
        in result.notes, result.notes
    note = next((n for n in result.notes if n.startswith("rates.rate: ")), "")
    left = re.fullmatch(rf"rates\.rate: (\d+) of (\d+) inputs llmproof tried reached for api\.example\.com, "
                        rf"{UNREACHABLE}, so they were left out", note)
    assert left and 0 < int(left[1]) < int(left[2]), result.notes  # 'USD' never reaches for it, and is compared
    assert (f"rates.convert: on each input llmproof tried, the old version reached for fx.example.com, {UNREACHABLE}, "
            "so none was compared") in result.notes, result.notes
    assert result.stats.functions == 2  # rate and convert: status ran on no input llmproof could compare


FALLBACK = """import json
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import urlopen


def rate(currency: str) -> float:
    try:
        with urlopen("http://fx.example.com/" + quote(currency), timeout=5) as answer:
            return json.load(answer)["rate"]
    except URLError:
        return 0.0


def fee(currency: str) -> float:
    with urlopen("http://fx.example.com/fees/" + quote(currency), timeout=5) as answer:
        return json.load(answer)["fee"]


def label(currency: str) -> str:
    return currency.upper()
"""


def test_how_a_change_takes_a_server_that_cant_be_reached_is_compared_though_every_input_reaches_for_it(make_repo):
    # Every input of rate and fee reaches for another machine, so what they return can't be compared. What they do when
    # the server can't be reached can: the rewrite dropped rate's try/except, and changed nothing for fee.
    dropped = FALLBACK.replace("    try:\n        with urlopen", "    with urlopen").replace(
        '            return json.load(answer)["rate"]\n    except URLError:\n        return 0.0\n',
        '        return json.load(answer)["rate"]\n')
    new = dropped.replace('        return json.load(answer)["fee"]\n', '        fees = json.load(answer)\n    return fees["fee"]\n')
    # label starts to read its answer from there: how it fails is new, and no change to how it failed before
    new = new.replace("    return currency.upper()\n",
                      '    with urlopen("http://fx.example.com/labels/" + quote(currency), timeout=5) as answer:\n'
                      "        return answer.read().decode()\n")
    assert "try" not in new and "fees = " in new and "labels" in new
    result = check(Options(path=str(make_repo({"fx.py": FALLBACK}, {"fx.py": new})), python=sys.executable, examples=20,
                           jobs=1, mutants=False))
    found = [(f.kind, f.function) for f in result.findings]
    assert found == [("changed", "fx.rate")], [(f.kind, f.call, f.actual) for f in result.findings]
    facts = dict(result.findings[0].facts)
    assert facts["when"].startswith("urlopen() fails: the server can't be reached")
    assert facts["otherwise"] == ("with nothing failing, both versions reach for fx.example.com, another machine, which "
                                  "llmproof doesn't let your code reach")
    assert result.findings[0].expected == "returned 0.0" and "URLError" in result.findings[0].actual
    assert "both versions reach for fx.example.com" in result.findings[0].test_source
    each = f"each input llmproof tried reached for fx.example.com, {UNREACHABLE}"
    assert f"fx.fee: {each}, so it was compared only on what it does when urlopen() fails" in result.notes, result.notes
    assert f"skipped fx.label: {each}" in result.notes, result.notes


def test_a_test_of_yours_that_reaches_another_machine_is_never_called_broken(make_repo):
    # A test that passes on the old code and fails on the change is proof the change broke it, unless the failure is
    # only llmproof's network block: with a network, the API answers the new code, and the test may well pass.
    old = "def rate(currency):\n    return 1.0 if currency == 'USD' else 1.1\n\n\ndef double(n):\n    return n * 2\n"
    new = ("import urllib.request\nfrom urllib.parse import quote\n\n\ndef rate(currency):\n    if currency == 'USD':\n        return 1.0\n"
           "    with urllib.request.urlopen('https://api.example.com/rates/' + quote(currency), timeout=5) as answer:\n"
           "        return float(answer.read())\n\n\ndef double(n):\n    return n * 3\n")
    tests = ("import pytest\nfrom rates import double, rate\n\n\n@pytest.fixture(scope='module')\ndef euro():\n"
             "    return rate('EUR')\n\n\ndef test_euro():\n    assert rate('EUR') == 1.1\n\n\n"
             "def test_a_fixture_reaches_out(euro):\n    assert euro == 1.1\n\n\ndef test_the_fixture_again(euro):\n"
             "    assert euro > 0\n\n\ndef test_double():\n    assert double(2) == 4\n")
    result = check(Options(path=str(make_repo({"rates.py": old, "test_rates.py": tests}, {"rates.py": new})),
                           python=sys.executable, examples=20))
    assert [f.call for f in result.findings if f.kind == "breaks"] == ["test_rates.py::test_double"], result.notes
    why = f"it reached for api.example.com, {UNREACHABLE}"
    assert result.stats.left_out == {
        "test_rates.py::test_euro": why, "test_rates.py::test_a_fixture_reaches_out": why,
        "test_rates.py::test_the_fixture_again": f"it reached for {UNREACHABLE}"}  # it failed on the fixture's failure
    note = next(n for n in result.notes if "3 of your tests" in n)
    assert note.startswith(f"3 of your tests fail on your code, having reached for api.example.com, {UNREACHABLE}, so "
                           "llmproof can't tell whether the change broke them ("), note


# T5: the filesystem. llmproof writes only inside .llmproof/ and its workspace, and never through a link or a
# Windows junction, which is_symlink() doesn't see and any Windows user can make.

@pytest.mark.skipif(os.name != "nt", reason="junctions are Windows's; symbolic links are tested above")
@pytest.mark.parametrize("inside", ["", "findings", "cache"])
def test_an_llmproof_folder_that_is_a_junction_is_refused(make_repo, tmp_path, inside):
    import _winapi

    repo = make_repo({"calc.py": CALC_OLD}, {"calc.py": CALC_NEW})
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    folder = repo / ".llmproof" / inside
    folder.parent.mkdir(parents=True, exist_ok=True)
    _winapi.CreateJunction(str(elsewhere), str(folder))
    result = check(Options(path=str(repo), python=sys.executable, examples=5, mutants=False))
    assert result.verdict == "stopped" and "junction" in result.stopped, result.stopped
    assert not any(elsewhere.iterdir())


@pytest.mark.parametrize("name", ["last.json", "session.sqlite", "session.sqlite-journal", "history.jsonl",
                                  "hook-state.json", "cache/reach.json", "cache/mutants.json"])
def test_a_link_committed_inside_llmproofs_folder_is_never_written_through(make_repo, tmp_path, name):
    # A repository can commit .llmproof/last.json as a link to a file of yours: llmproof would overwrite it.
    calc_test = "from calc import double\n\n\ndef test_double():\n    assert double(2) == 4\n"
    repo = make_repo({"calc.py": CALC_OLD, "test_calc.py": calc_test}, {"calc.py": CALC_NEW})
    precious = tmp_path / "precious.txt"
    precious.write_text("mine\n", encoding="utf-8")
    link = repo / ".llmproof" / name
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(precious, link)
    except (OSError, NotImplementedError):
        pytest.skip("this machine does not let tests make symbolic links")
    result = check(Options(path=str(repo), python=sys.executable, examples=5, jobs=1))
    assert precious.read_text(encoding="utf-8") == "mine\n"
    assert result.verdict == "stopped" and "link" in result.stopped, result.stopped


# A cloud file's placeholder (OneDrive's Files On-Demand, and the other sync services built on Windows's cloud
# files) is a reparse point too, but no link: the file or folder is where it is, and only its contents may be
# online. Every other kind of reparse point, and every tag Windows may add, is still a link.
REPARSE = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT
ONLINE = 0x400000  # FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS: the contents download when read
CLOUD_TAGS = [0x9000001A, 0x9000101A, 0x9000F01A]  # IO_REPARSE_TAG_CLOUD, CLOUD_1 ... CLOUD_F
NOT_CLOUD = {"a symbolic link": 0xA000000C, "a junction": 0xA0000003, "a WSL symbolic link": 0xA000001D,
             "an app execution alias": 0x8000001B, "a tag unknown today": 0x9000002A,
             "a tag that only looks like a cloud one": 0x9001001A, "no tag at all": 0}


def _listed(tag, attributes=REPARSE, mode=stat.S_IFDIR):
    """What a folder listing on Windows says of an entry: its kind, attributes and reparse tag."""
    return types.SimpleNamespace(st_mode=mode, st_file_attributes=attributes, st_reparse_tag=tag)


@pytest.mark.parametrize("tag", CLOUD_TAGS)
def test_a_cloud_files_placeholder_is_no_link(tag):
    for mode in (stat.S_IFDIR, stat.S_IFREG):
        assert not sandbox._is_link(_listed(tag, mode=mode))
        assert not sandbox._is_link(_listed(tag, REPARSE | ONLINE, mode))


@pytest.mark.parametrize("kind", sorted(NOT_CLOUD))
def test_every_other_reparse_point_is_still_a_link(kind):
    assert sandbox._is_link(_listed(NOT_CLOUD[kind]))
    assert sandbox._is_link(_listed(NOT_CLOUD[kind], REPARSE | ONLINE, stat.S_IFREG))


def test_the_reparse_point_flag_is_the_one_windows_sets():
    # mypy on Linux and macOS rejects stat.FILE_ATTRIBUTE_REPARSE_POINT, which its stubs declare on Windows only, so
    # sandbox keeps the value itself. Python's stat module defines it on every system, and the two must agree.
    assert sandbox._REPARSE_POINT == stat.FILE_ATTRIBUTE_REPARSE_POINT == REPARSE


class _Folder:
    """os.scandir of a folder whose listing is made up."""

    def __init__(self, entries):
        self.entries = entries

    def __enter__(self):
        return iter(self.entries)

    def __exit__(self, *exc):
        return False


@pytest.mark.parametrize("listing, link", [
    (CLOUD_TAGS[0], False),  # the listing says it is a cloud file's placeholder
    (NOT_CLOUD["a junction"], True),
    ("not listed", True),  # the tag stays unknown, as every unknown tag does: a link
    ("unreadable", True),
])
def test_a_reparse_point_os_lstat_follows_is_judged_by_its_folders_listing(tmp_path, monkeypatch, listing, link):
    # os.lstat opens a link itself, but follows a reparse point that isn't one (a cloud file's), and then
    # reports the attribute without its tag. The listing of the folder that holds it has the tag.
    folder = tmp_path / ".llmproof"
    folder.mkdir()
    lstat, scandir = os.lstat, os.scandir
    monkeypatch.setattr(sandbox.os, "lstat", lambda path: _listed(0) if Path(path) == folder else lstat(path))

    def listing_of(path):
        if Path(path) != tmp_path:
            return scandir(path)
        if listing == "unreadable":
            raise PermissionError(13, "Access is denied")
        entries = [] if listing == "not listed" else [types.SimpleNamespace(
            name=".LLMPROOF", stat=lambda follow_symlinks=True: _listed(listing))]  # Windows ignores letter case
        return _Folder([types.SimpleNamespace(name="other", stat=lambda follow_symlinks=True: _listed(0, 0)),
                        *entries])
    monkeypatch.setattr(sandbox.os, "scandir", listing_of)
    if os.name != "nt":  # the listing's names are matched as the system matches them
        monkeypatch.setattr(sandbox.os.path, "normcase", str.lower)
    assert sandbox.is_link(folder) is link


def test_a_file_that_is_not_kept_online_only_is_never_opened_to_see_whether_it_downloads(tmp_path, monkeypatch):
    plain = tmp_path / "calc.py"
    plain.write_text(CALC_NEW, encoding="utf-8")
    monkeypatch.setattr("builtins.open", lambda *a, **k: pytest.fail("opened"))
    assert sandbox.unavailable(plain) is None and sandbox.unavailable(tmp_path / "gone.py") is None


@pytest.mark.parametrize("attributes, tag", [(REPARSE | ONLINE, CLOUD_TAGS[1]), (REPARSE, CLOUD_TAGS[0]),
                                             (ONLINE, 0)])  # a placeholder, however Windows shows it
def test_a_file_kept_online_only_says_why_it_did_not_download(tmp_path, monkeypatch, attributes, tag):
    here, away = tmp_path / "calc.py", tmp_path / "away.py"  # away.py stands for one whose download fails
    here.write_text(CALC_NEW, encoding="utf-8")
    monkeypatch.setattr(sandbox, "_listing", lambda path: _listed(tag, attributes, stat.S_IFREG))
    assert sandbox.unavailable(here) is None  # it downloads: nothing to say
    assert sandbox.unavailable(away)  # it can't: the reason, as the system gives it


def test_a_changed_file_kept_online_only_that_does_not_download_stops_the_check_and_is_named(make_repo, monkeypatch):
    repo = make_repo({"calc.py": CALC_OLD}, {"calc.py": CALC_NEW})
    reason = "The cloud operation was unsuccessful"  # what Windows says when OneDrive can't download a file
    monkeypatch.setattr(sandbox, "unavailable", lambda path: reason if Path(path).name == "calc.py" else None)
    result = check(Options(path=str(repo), python=sys.executable, examples=5, mutants=False))
    assert result.verdict == "stopped" and result.stopped.startswith("calc.py is kept online only"), result.stopped
    assert reason in result.stopped and "connect" in result.stopped


def test_the_hook_writes_its_state_only_into_a_real_llmproof_folder(make_repo, tmp_path):
    from llmproof import hook

    repo = make_repo({"calc.py": CALC_OLD}, {"calc.py": CALC_NEW})
    elsewhere = tmp_path / "elsewhere"
    if os.name == "nt":
        import _winapi

        elsewhere.mkdir()
        _winapi.CreateJunction(str(elsewhere), str(repo / ".llmproof"))
    else:
        _link(tmp_path, repo / ".llmproof", elsewhere)
    event = json.dumps({"cwd": str(repo), "session_id": "s1"})
    hook.run(event, Options(python=sys.executable, examples=5, mutants=False))
    assert not any(elsewhere.iterdir())


# T6: a .llmproof/ folder committed into a repository. Its files are read as data, with a size cap, and the ones
# git tracks are never trusted: a commit could otherwise skip a check, or fake a verdict or a badge.

def test_a_history_that_git_tracks_is_never_trusted(make_repo):
    # A committed .llmproof/history.jsonl could put "99 caught, 99 fixed" on a README badge.
    entry = {"time": 4102444800, "verdict": "proven", "checked": ["m.f"],
             "findings": [{"id": str(i), "kind": "changed", "function": "m.f"} for i in range(99)]}
    repo = make_repo({".llmproof/history.jsonl": json.dumps(entry) + "\n", "m.py": "def f() -> int:\n    return 1\n"})
    assert history.tally(repo, now=4102444800) is None
    assert "caught" not in history.badge(repo)


def test_a_damaged_history_is_read_as_data_and_never_stops_a_command(tmp_path):
    folder = tmp_path / ".llmproof"
    folder.mkdir()
    lines = ['{"time": 100, "findings": [1, {"id": 2}], "checked": 5}', "[]", "not json", '{"time": "soon"}',
             '{"time": 100, "verdict": "held", "checked": ["m.f"], "findings": [{"id": "a", "function": "m.f"}]}']
    (folder / "history.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert history.tally(tmp_path, now=100) == {"bugs": 1, "fixed": 0, "runs": 2, "held": 1}
    (folder / "history.jsonl").write_bytes(b"{" * (history.MAX_BYTES + 1))  # too big to be one of llmproof's
    assert history.tally(tmp_path, now=100) is None


# T10: watch and browse. They run code only on your command, never through a link, and print plain text.

def _folder_link(link: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def test_browse_never_runs_a_test_through_a_link(tmp_path):
    from llmproof import browse

    root = tmp_path / "project"
    (root / ".llmproof").mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    marker = tmp_path / "ran.txt"
    elsewhere.mkdir()
    (elsewhere / "test_x.py").write_text(f"open({str(marker)!r}, 'w').close()\n\n\ndef test_x():\n    pass\n",
                                         encoding="utf-8")
    _folder_link(root / ".llmproof" / "findings", elsewhere)
    said = browse._run_test(root, ".llmproof", ".llmproof/findings/test_x.py", sys.executable)
    assert "not run" in said and not marker.exists(), said


def test_browse_and_watch_print_the_projects_text_as_plain_text():
    from llmproof import browse, watch

    hostile = "x\x1b]52;c;ZXZpbA==\x07\n::error::injected"
    finding = report.Finding("changed", "m.f" + hostile, "m.py", 1, "Behaviour changed", "f()", [("input", hostile)],
                             test_file="t.py", command="python -m pytest t.py", checked=hostile)
    shown = browse.page(report.Result(findings=[finding]), 0) + watch.finding_line(finding)
    assert "\x1b" not in shown and "\x07" not in shown
    assert not [line for line in shown.splitlines() if line.lstrip().startswith("::")], shown
