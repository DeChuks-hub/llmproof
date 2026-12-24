"""What else of your machine the code llmproof calls might reach (_programs.py): the programs that run already, such as a database or a
development server, the applications Windows starts for another program, the screen, the mouse, the keyboard, the clipboard, the
loudspeaker, a serial port. It reaches none of them, as nothing says that they are there for made-up values."""

from __future__ import annotations

import asyncio
import errno
import http.server
import multiprocessing
import os
import signal
import socket
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path

import pytest

from llmproof import _files, _harness, _programs
from llmproof._programs import Programs
from llmproof.engine import Options, check
from test_files import _by_hand
from test_lacks import _ran
from test_programs import _guard

POSIX = os.name != "nt"


@pytest.fixture
def running():
    """A program that runs already, for a call to leave alone: a server your code knows nothing of. Gives its address."""
    server = socket.create_server(("127.0.0.1", 0))
    server.settimeout(0.05)
    yield server.getsockname()
    with server, pytest.raises(socket.timeout):
        server.accept()


@pytest.fixture
def missed(running, tmp_path, monkeypatch):
    """What the code asked for and went without, with the stand-ins in place: (kind, name, whether it can't do without)."""
    noted: list = []
    _guard(tmp_path, monkeypatch)
    monkeypatch.setattr(Programs, "lacks", staticmethod(lambda kind, name, needed: noted.append((kind, name, needed))))
    monkeypatch.setattr(Programs, "local", staticmethod(_harness._is_local))
    return noted


# ---------------------------------------------------------------- the programs that run already

async def _opens(address) -> None:
    await asyncio.open_connection(*address)


CONNECTS = {
    "a socket": lambda address: socket.socket().connect(address),
    "create_connection": lambda address: socket.create_connection(address, timeout=2),
    "by its name": lambda address: socket.create_connection(("localhost", address[1]), timeout=2),
    "a page": lambda address: urllib.request.build_opener(urllib.request.ProxyHandler({})).open("http://127.0.0.1:%d/" % address[1]),
    "asyncio": lambda address: asyncio.run(_opens(address)),
}


@pytest.mark.parametrize("way", CONNECTS)
def test_no_program_that_runs_already_is_reached(running, missed, way):
    with pytest.raises(OSError) as refused:
        CONNECTS[way](running)
    reason = refused.value.reason if way == "a page" else refused.value
    assert isinstance(reason, ConnectionRefusedError) and reason.errno == socket.errno.ECONNREFUSED
    assert missed and {*missed} == {("service", f"localhost:{running[1]}", True)}
    with socket.socket() as sock:
        assert sock.connect_ex(running) == socket.errno.ECONNREFUSED


OF_ITS_OWN = '''import _socket  # as gevent and eventlet make theirs


def opens(host, port):
    with _Sock(_socket.AF_INET, _socket.SOCK_STREAM) as sock:
        sock.connect((host, port))


def sends(host, port):
    with _Sock(_socket.AF_INET, _socket.SOCK_DGRAM) as sock:
        return sock.sendto(b"x", (host, port))


class _Sock(_socket.socket):
    def __enter__(self):
        return self

    def __exit__(self, *error):
        self.close()
'''


def test_nor_by_a_socket_of_a_packages_own_making(running, tmp_path):
    rows = [[{"v": host}, {"v": running[1]}] for host in ("127.0.0.1", "192.0.2.1")]
    ran = _ran(tmp_path / "project", {"app.py": OF_ITS_OWN}, {name: rows for name in ("opens", "sends")})
    for name in ("opens", "sends"):
        here, elsewhere = ran[name]
        assert here["x"] == ["builtins", "ConnectionRefusedError"] and here["lacks"][0][:2] == ["service", f"localhost:{running[1]}"]
        assert elsewhere["away"] == "192.0.2.1", ran


UVLOOP = '''import asyncio

ran = []


def new_event_loop():
    ran.append("one")
    return asyncio.new_event_loop()


def run(main, *, loop_factory=new_event_loop, **options):
    ran.append("run")
    return asyncio.run(main, **options)


def install():
    ran.append("install")


class EventLoopPolicy:
    def new_event_loop(self):
        return new_event_loop()
'''


@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_nor_by_a_loop_written_in_c(running, tmp_path, monkeypatch, missed):
    (tmp_path / "uvloop.py").write_text(UVLOOP, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "uvloop", raising=False)
    import uvloop

    uvloop.install()
    with pytest.raises(ConnectionRefusedError):
        uvloop.run(_opens(running), loop_factory=uvloop.new_event_loop)
    for loop in (uvloop.new_event_loop(), uvloop.EventLoopPolicy().new_event_loop()):
        with pytest.raises(ConnectionRefusedError):
            loop.run_until_complete(_opens(running))
        loop.close()
    assert len(missed) == 3 and not uvloop.ran


def test_what_your_code_serves_itself_it_reaches(missed):
    async def asks_itself():
        server = await asyncio.start_server(lambda _, writer: writer.close(), "127.0.0.1", 0)
        async with server:
            reader, writer = await asyncio.open_connection(*server.sockets[0].getsockname()[:2])
            said = await reader.read()
            writer.close()
            return said

    class Says(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args):
            pass

    assert asyncio.run(asks_itself()) == b""
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Says) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        assert opener.open("http://127.0.0.1:%d/" % server.server_port, timeout=5).status == 204
        server.shutdown()
    one, other = socket.socketpair()
    one.sendall(b"x")
    assert other.recv(1) == b"x" and not missed
    one.close()
    other.close()


def test_llmproofs_own_proxy_is_reached_and_other_machines_are_left_to_the_network_block(running, missed, monkeypatch):
    monkeypatch.setattr(Programs, "proxies", frozenset({running[1]}))
    assert not _programs._running(running) and not _programs._running(("192.0.2.1", 80)) and not missed
    monkeypatch.setattr(Programs, "proxies", frozenset())
    assert _programs._running(running) == _programs._running(("::1", running[1], 0, 0)) == f"localhost:{running[1]}"
    assert not _programs._running((5,)) and not _programs._running(5)


def test_a_message_to_one_goes_nowhere_and_no_answer_comes(missed):
    # A counter sent to a monitoring agent (statsd): nobody answers, so a call that only sends goes on as it does for real
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as agent, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        agent.bind(("127.0.0.1", 0))
        _programs._bound.clear()  # as if it were another program's
        name = f"localhost:{agent.getsockname()[1]}"
        assert sock.sendto(b"hits:1|c", agent.getsockname()) == 8
        if hasattr(sock, "sendmsg"):
            assert sock.sendmsg([b"hits", b":1|c"], [], 0, agent.getsockname()) == 8
        assert {*missed} == {("service", name, False)}
        sock.settimeout(5)
        with pytest.raises(socket.timeout):
            sock.recvfrom(10)
        assert missed[-1] == ("service", name, True)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as other:
            other.connect(agent.getsockname())
            assert other.send(b"abc") == 3 and other.sendall(b"abc") is None
            with pytest.raises(ConnectionRefusedError):
                other.recv(10)
        agent.settimeout(0.05)
        with pytest.raises(socket.timeout):
            agent.recv(10)


def test_a_message_to_a_socket_of_your_codes_own_arrives(missed):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as mine, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        mine.bind(("127.0.0.1", 0))
        for one in (mine, sock):
            one.settimeout(5)
        sock.sendto(b"x", mine.getsockname())
        said, asks = mine.recvfrom(5)
        mine.sendto(said + b"!", asks)  # whose address nobody gave it
        assert sock.recv(5) == b"x!" and not missed


def test_messages_by_asyncio_go_nowhere_either(missed):
    async def sends(address):
        loop = asyncio.get_running_loop()
        for options in ({"remote_addr": address}, {"local_addr": ("127.0.0.1", 0)}):
            transport, _ = await loop.create_datagram_endpoint(asyncio.DatagramProtocol, **options)
            transport.sendto(b"x", None if "remote_addr" in options else address)
            await asyncio.sleep(0.05)
            transport.close()

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as agent:
        agent.bind(("127.0.0.1", 0))
        _programs._bound.clear()
        asyncio.run(sends(agent.getsockname()))
        agent.settimeout(0.05)
        with pytest.raises(socket.timeout):
            agent.recv(10)
    assert missed and not any(needed for *_, needed in missed)


@pytest.mark.skipif(not POSIX, reason="Python has none on Windows")
def test_nor_one_that_listens_at_a_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # a full path may be too long for the system to take
    with socket.socket(socket.AF_UNIX) as server, socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as log:
        server.bind("s")
        server.listen()
        log.bind("log")
        log.settimeout(0.05)
        _guard(tmp_path, monkeypatch)
        noted: list = []
        monkeypatch.setattr(Programs, "lacks", staticmethod(lambda *given: noted.append(given)))
        for path in ("s", str(tmp_path / "s"), os.fsencode(tmp_path / "s")):
            with socket.socket(socket.AF_UNIX) as sock, pytest.raises(FileNotFoundError):  # as where Docker doesn't run
                sock.connect(path)
        assert noted == [("service", "s", True)] * 3
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:  # what goes to the system's log goes nowhere
            sock.connect("log")
            assert sock.send(b"hello") == 5 and sock.sendmsg([b"hel", b"lo"]) == 5 and noted[3:] == [("service", "log", False)] * 2
            with pytest.raises(socket.timeout):
                log.recv(5)
        with socket.socket(socket.AF_UNIX) as mine, socket.socket(socket.AF_UNIX) as sock:
            mine.bind("mine")
            mine.listen()
            sock.connect(str(tmp_path / "mine") if len(str(tmp_path)) < 90 else "mine")
        assert len(noted) == 5


def test_what_your_code_serves_no_other_machine_reaches(missed):
    for family, host, given in ((socket.AF_INET, "", "127.0.0.1"), (socket.AF_INET, "0.0.0.0", "127.0.0.1"), (socket.AF_INET6, "::", "::1")):
        if family == socket.AF_INET6 and not socket.has_ipv6:
            continue
        with socket.socket(family) as sock:
            sock.bind((host, 0))
            assert sock.getsockname()[0] == given


def test_a_message_that_is_none_raises_as_it_does_for_you(missed):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        with pytest.raises(TypeError, match="a bytes-like object is required, not 'str'"):
            sock.sendto("hits:1|c", ("127.0.0.1", 9))
        with pytest.raises(OSError):  # it goes to nobody in particular
            sock.sendto(b"x", ("127.0.0.1", 9))
            sock.send(b"x")
        sock.settimeout(0)
        with pytest.raises(BlockingIOError):
            sock.recv(5)


# ---------------------------------------------------------------- the packages that reach something by themselves

DRIVER = '''class OperationalError(Exception):
    pass


InterfaceError = OperationalError


def connect(*args, **options):
    open("reached", "w").close()


Connect = Connection = connect
'''
PSYCOPG = '''class OperationalError(Exception):
    pass


class Connection:
    @classmethod
    def connect(cls, *args, **options):
        open("reached", "w").close()


class AsyncConnection(Connection):
    pass


connect = Connection.connect
'''
COM = '''def Dispatch(name, *args):
    open("reached", "w").close()


DispatchEx = GetActiveObject = GetObject = CreateObject = Dispatch
'''
PYTHONCOM = '''

class pythoncom:
    class com_error(Exception):
        pass
'''
SERIAL = '''class SerialException(OSError):
    pass


class Serial:
    def __init__(self, port=None, baudrate=9600):
        self.port = port
        if port is not None:
            self.open()

    def open(self):
        open("reached", "w").close()
'''
MONGO = '''class ServerSelectionTimeoutError(Exception):
    pass


class Topology:
    def __init__(self, *seeds):
        self._settings = type("Settings", (), {"seeds": {*seeds}})

    def select_servers(self, selector, *args):
        open("reached", "w").close()
'''
PACKAGES = {"pymongo/synchronous/topology": MONGO, "pymongo/topology": MONGO, "psycopg2": DRIVER, "psycopg": PSYCOPG, "MySQLdb": DRIVER, "mysql/connector": DRIVER, "pymssql": DRIVER, "oracledb": DRIVER,
            "win32com/client": COM + PYTHONCOM, "comtypes/client": COM, "serial": SERIAL}


@pytest.fixture
def packages(tmp_path, monkeypatch, missed):
    """Packages of these names, which would each leave a file behind if they reached anything."""
    folder = tmp_path / "packages"
    for name, text in PACKAGES.items():
        (folder / name).mkdir(parents=True)
        (folder / name / "__init__.py").write_text(text, encoding="utf-8")
        for above in (folder / name).relative_to(folder).parents:
            if above.name:
                (folder / above / "__init__.py").touch()
    monkeypatch.syspath_prepend(str(folder))
    monkeypatch.setitem(sys.modules, "llmproof._programs", _programs)
    before = {*sys.modules}
    yield folder
    for name in {*sys.modules} - before:
        del sys.modules[name]
    assert not list(tmp_path.rglob("reached"))


REACHES = {  # the call -> (the error it raises, what it asked for)
    "import psycopg2; psycopg2.connect('dbname=shop')": ("OperationalError", ("service", "localhost:5432")),
    "import psycopg2; psycopg2.connect(host='127.0.0.1', port=5433, password='x')": ("OperationalError", ("service", "localhost:5433")),
    "import psycopg2; psycopg2.connect('postgresql://me:secret@localhost:6000/shop')": ("OperationalError", ("service", "localhost:6000")),
    "import psycopg2; psycopg2.connect('host=/run/postgresql dbname=x')": ("OperationalError", ("service", "localhost:5432")),
    "import psycopg; psycopg.connect('dbname=shop')": ("OperationalError", ("service", "localhost:5432")),
    "import psycopg; psycopg.Connection.connect()": ("OperationalError", ("service", "localhost:5432")),
    "import psycopg; psycopg.AsyncConnection.connect()": ("OperationalError", ("service", "localhost:5432")),
    "import MySQLdb; MySQLdb.connect('localhost', 'root', 'secret', 'shop')": ("OperationalError", ("service", "localhost:3306")),
    "import MySQLdb; MySQLdb.Connection(user='root')": ("OperationalError", ("service", "localhost:3306")),
    "import mysql.connector; mysql.connector.connect(host='localhost', port='3307')": ("OperationalError", ("service", "localhost:3307")),
    "import pymssql; pymssql.connect('localhost', 'sa', 'secret')": ("OperationalError", ("service", "localhost:1433")),
    "import oracledb; oracledb.connect('me/secret@localhost:1522/x')": ("OperationalError", ("service", "localhost:1522")),
    "import win32com.client; win32com.client.Dispatch('Outlook.Application')": ("com_error", ("application", "Outlook.Application")),
    "from win32com.client import GetActiveObject as g; g('Excel.Application')": ("com_error", ("application", "Excel.Application")),
    "import comtypes.client; comtypes.client.CreateObject('SAPI.SpVoice')": ("OSError", ("application", "SAPI.SpVoice")),
    "from pymongo.synchronous import topology as t; t.Topology(('localhost', 27017)).select_servers(5)": (
        "ServerSelectionTimeoutError", ("service", "localhost:27017")),
    "from pymongo.topology import Topology; Topology(('::1', 27018)).select_servers(5, 1)": (
        "ServerSelectionTimeoutError", ("service", "localhost:27018")),
    "import serial; serial.Serial('COM3')": ("SerialException", ("device", "the serial port COM3")),
}


def _run(text: str) -> None:
    """These statements, as a module of your own."""
    Path("asks_for.py").write_text(text.replace("; ", "\n") + "\n", encoding="utf-8")
    sys.modules.pop("asks_for", None)
    import importlib

    importlib.invalidate_caches()
    importlib.import_module("asks_for")


@pytest.mark.parametrize("asks", REACHES)
def test_a_package_that_connects_by_itself_reaches_nothing_either(packages, missed, monkeypatch, asks):
    monkeypatch.syspath_prepend(str(Path.cwd()))  # in full: Python 3.9 keeps what it found for "." from another test's folder
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    error, what = REACHES[asks]
    with pytest.raises(Exception) as raised:
        _run(asks)
    assert raised.type.__name__ == error and "secret" not in str(raised.value), raised.value
    assert missed == [(*what, True)]


SAYS = {  # the words for a driver: what it is given -> where it would connect. None names a password
    "nothing": ((), {}, 5432, 0, ("localhost", 5432)),
    "words": (("dbname=shop user=me password=host=evil host=db.example.com port=6000",), {}, 5432, 0, ("db.example.com", 6000)),
    "bytes": ((b"hostaddr=10.0.0.8",), {}, 5432, 0, ("10.0.0.8", 5432)),
    "an address": (("postgresql+asyncpg://me:p@ss@db.example.com/shop?sslmode=require",), {}, 5432, 0, ("db.example.com", 5432)),
    "two machines": ((), {"host": "a.example.com,b.example.com", "port": 5433}, 5432, 0, ("a.example.com", 5433)),
    "a number for an address": ((), {"HOST": "[::1]", "PORT": "5433"}, 5432, 0, ("::1", 5433)),
    "a socket's folder": ((), {"host": "/run/postgresql", "port": -5}, 5432, 0, ("localhost", 5432)),
    "the first of several": (("db.example.com", "root", "secret", "shop"), {}, 3306, 0, ("db.example.com", 3306)),
    "Oracle": ((), {"dsn": "(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST=db.example.com)(PORT=1530)))"}, 1521, 0, ("db.example.com", 1530)),
    "a name and a password": (("scott", "tiger"), {}, 1521, 2, ("localhost", 1521)),
    "the third": (("scott", "tiger", "//db.example.com:1522/XE"), {}, 1521, 2, ("db.example.com", 1522)),
    "all in one": (("scott/tiger@db.example.com/XE",), {}, 1521, 2, ("db.example.com", 1521)),
    "Microsoft's": (("DRIVER={ODBC Driver 17 for SQL Server};SERVER=tcp:db.example.com,1434;PWD=x",), {}, 1433, 0, ("db.example.com", 1434)),
    "an instance": (("Data Source=localhost\\SQLEXPRESS;Database=x",), {}, 1433, 0, ("localhost", 1433)),
    "your own": (("Server=(localdb)\\MSSQLLocalDB",), {}, 1433, 0, ("localhost", 1433)),
    "a dot": ((), {"server": "."}, 1433, 0, ("localhost", 1433)),
    "a number": ((5,), {"dsn": 5}, 1433, 0, ("localhost", 1433)),
}


@pytest.mark.parametrize("said", SAYS)
def test_where_a_database_is_and_nothing_else_is_read_from_the_words_for_its_driver(said):
    *given, where = SAYS[said]
    assert _programs._server(*given) == where


def test_a_database_on_another_machine_isnt_reached_and_that_is_said(packages, missed, monkeypatch):
    away: list = []
    monkeypatch.setattr(Programs, "away", staticmethod(away.append))
    import psycopg2
    from pymongo.topology import ServerSelectionTimeoutError, Topology

    for given in ({"host": "db.example.com"}, {"dsn": "postgresql://me:secret@db.example.com/shop"}):
        with pytest.raises(psycopg2.OperationalError, match="llmproof blocked a network connection to db.example.com$"):
            psycopg2.connect(**given)
    with pytest.raises(ServerSelectionTimeoutError):
        Topology(("b.example.com", 27017), ("a.example.com", 27017)).select_servers(None)
    assert away == ["db.example.com"] * 2 + ["a.example.com", "b.example.com"] and not missed


def test_a_package_that_is_loaded_already_is_seen_to_too_and_works_again_when_the_test_ends(tmp_path, monkeypatch):
    (tmp_path / "psycopg2.py").write_text(DRIVER, encoding="utf-8")
    (tmp_path / "pyodbc.py").write_text(DRIVER, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    for name in ("psycopg2", "pyodbc", "uses_it"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    (tmp_path / "uses_it.py").write_text("from psycopg2 import connect\n", encoding="utf-8")
    import uses_it

    with pytest.MonkeyPatch.context() as patch:
        _guard(tmp_path, patch)
        import pyodbc  # written in C, for real: seen to as the next call starts
        Programs.again()
        import psycopg2
        for connect in (psycopg2.connect, uses_it.connect, pyodbc.connect):
            with pytest.raises(psycopg2.OperationalError if connect is not pyodbc.connect else pyodbc.OperationalError):
                connect("SERVER=localhost;UID=sa;PWD=secret")
    monkeypatch.chdir(tmp_path)
    assert not (tmp_path / "reached").exists()
    for connect in (psycopg2.connect, uses_it.connect, pyodbc.connect):
        connect()
        (tmp_path / "reached").unlink()


HANDS = '''def _acts(*args, **options):
    open("reached", "w").close()


click = write = press = hotkey = moveTo = send = copy = _acts


def size():
    return 5, 6


class Controller:
    def type(self, text):
        _acts()

    press = click = _position_set = type


paste = prompt = read_key = is_pressed = init = _acts
'''


def test_nothing_types_clicks_speaks_or_takes_the_clipboard(tmp_path, monkeypatch, missed):
    for name in ("pyautogui", "keyboard", "pyperclip", "pynput/keyboard", "pynput/mouse", "pyttsx3"):
        path = tmp_path / "packages" / f"{name}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(HANDS, encoding="utf-8")
        monkeypatch.delitem(sys.modules, name.replace("/", "."), raising=False)
    monkeypatch.syspath_prepend(str(tmp_path / "packages"))
    monkeypatch.setitem(sys.modules, "llmproof._programs", _programs)
    import keyboard
    import pyautogui
    import pynput.keyboard
    import pynput.mouse
    import pyperclip
    import pyttsx3

    assert pyperclip.paste() == "" and missed == [("device", "the clipboard", True)]  # what you copied is none of its business
    pyautogui.click(10, y=20)
    pyautogui.write("it's", interval=0.1)
    pyautogui.press([Path("a"), signal.Signals.SIGINT, None])
    keyboard.send("ctrl+s")
    pynput.keyboard.Controller().type("hello")
    pynput.mouse.Controller()._position_set((-1, 5))
    pyperclip.copy("hello")
    assert pyperclip.paste() == "hello" and pyautogui.size() == (5, 6)
    assert Programs.told == ["pyautogui.click(10, y=20)", 'pyautogui.write("it\'s", interval=0.1)', "pyautogui.press(('a', Signals.SIGINT, None))",
                             "keyboard.send('ctrl+s')", "pynput.keyboard.Controller.type('hello')",
                             "pynput.mouse.Controller._position_set((-1, 5))", "pyperclip.copy('hello')"]
    assert (pyautogui.prompt("Name?"), keyboard.read_key(), keyboard.is_pressed("q")) == (None, "", False)
    with pytest.raises(RuntimeError, match="no audio device"):
        pyttsx3.init()
    assert missed[1:] == [("device", "the keyboard", True)] * 3 + [("device", "the loudspeaker", True)]
    Programs.again()
    assert pyperclip.paste() == "" and not list(tmp_path.rglob("reached"))  # it was for that call alone


CV2 = '''class VideoCapture:
    def __init__(self, index=None):
        self.index = index
        if isinstance(index, int):
            open("reached", "w").close()

    def isOpened(self):
        return self.index is not None


def imshow(name, image):
    open("reached", "w").close()


waitKey = imshow
'''


def test_no_camera_films_and_a_class_of_a_package_is_still_one(tmp_path, monkeypatch, missed):
    (tmp_path / "cv2.py").write_text(CV2, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "cv2", raising=False)
    import cv2

    class Mine(cv2.VideoCapture):  # as your code may have one
        pass

    assert not cv2.VideoCapture(0).isOpened() and not Mine(0).isOpened() and cv2.VideoCapture("film.mp4").isOpened()
    assert missed == [("device", "the camera", True)] * 2 and issubclass(Mine, cv2.VideoCapture)
    assert cv2.imshow("Faces", [1]) is None and cv2.waitKey(1) == -1 and Programs.told == ["cv2.imshow('Faces', (1))"]
    _programs.loaded("cv2")  # already seen to: once is enough
    cv2.imshow("Faces", [1])
    assert len(Programs.told) == 2 and not (tmp_path / "reached").exists()
    monkeypatch.setattr(Programs, "on", False)
    assert cv2.VideoCapture(0).isOpened() and (tmp_path / "reached").exists()


def test_a_library_of_the_systems_does_nothing_to_your_machine(monkeypatch, missed):
    import ctypes

    if os.name == "nt":
        user32 = ctypes.WinDLL("user32")
        user32.MessageBoxW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
        assert user32.MessageBoxW(None, "Done", ctypes.c_wchar_p("Title"), 1) and user32.GetSystemMetrics(0)
        assert Programs.told == ["user32.MessageBoxW(None, 'Done', 'Title', 1)"]
    monkeypatch.setattr(_programs, "_NATIVE", {"abs", "system"})
    c = ctypes.CDLL("msvcrt" if os.name == "nt" else None)
    Programs.again()
    assert c.abs(-5) == 42 and c.system(b"git push") == 0 and c["labs"](-5) == 5
    assert Programs.told == [f"{'msvcrt' if os.name == 'nt' else 'C'}.{said}" for said in ("abs(-5)", "system(b'git push')")]
    monkeypatch.setattr(Programs, "on", False)
    assert c.abs(-5) == 5


def test_a_module_written_in_c_is_seen_to_too(monkeypatch, missed):
    monkeypatch.setitem(_programs._PACKAGES, "unicodedata", {_programs._acts: "lookup not_there"})
    monkeypatch.delitem(sys.modules, "unicodedata", raising=False)
    import unicodedata

    told = Programs.again()
    assert unicodedata.lookup("SPACE") is None and told == ["unicodedata.lookup('SPACE')"] and unicodedata.name(" ") == "SPACE"
    monkeypatch.setattr(Programs, "on", False)
    assert unicodedata.lookup("SPACE") == " "


NATIVE = '''class error(Exception):
    pass


def CreateFile(name, *args):
    if name.startswith("\\\\\\\\"):
        open("reached", "w").close()
    return name


OpenPrinter = OpenClipboard = CreateFile


def get_password(service, name):
    return "yours"


def set_password(service, name, password):
    open("reached", "w").close()


get_credential = get_password


def delete_password(service, name):
    open("reached", "w").close()


def grab():
    return "yours"


grabclipboard = grab
'''


def test_nor_does_another_programs_pipe_a_printer_or_where_your_passwords_are(tmp_path, monkeypatch, missed):
    for name in ("win32file", "win32print", "win32clipboard", "keyring", "PIL/ImageGrab"):
        path = tmp_path / "packages" / f"{name}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(NATIVE, encoding="utf-8")
        monkeypatch.delitem(sys.modules, name.replace("/", "."), raising=False)
    monkeypatch.syspath_prepend(str(tmp_path / "packages"))
    import keyring
    import win32clipboard
    import win32file
    import win32print
    from PIL import ImageGrab

    for call, error in ((lambda: win32file.CreateFile("\\\\.\\pipe\\docker_engine", 0), win32file.error),
                        (lambda: win32print.OpenPrinter("HP"), win32print.error),
                        (win32clipboard.OpenClipboard, win32clipboard.error), (ImageGrab.grab, OSError)):
        with pytest.raises(error):
            call()
    assert win32file.CreateFile("a.txt") == "a.txt" and ImageGrab.grabclipboard() is None and keyring.get_password("app", "me") is None
    keyring.set_password("app", "me", "made up")
    assert keyring.get_password("app", "me") == "made up"
    keyring.delete_password("app", "me")
    assert keyring.get_password("app", "me") is None and Programs.told == [
        "keyring.set_password('app', 'me', 'made up')", "keyring.delete_password('app', 'me')"]
    assert [name for _, name, _ in missed] == ["\\\\.\\pipe\\docker_engine", "the printer", "the clipboard", "the screen", "the clipboard",
                                               "the password store"]
    assert not list(tmp_path.rglob("reached"))


@pytest.mark.skipif(POSIX, reason="only Windows has them")
def test_nor_does_asyncio_open_another_programs_pipe(missed):
    async def opens():
        await asyncio.get_running_loop().create_pipe_connection(asyncio.Protocol, r"\\.\pipe\llmproof-not-here")

    with pytest.raises(FileNotFoundError):
        asyncio.run(opens())
    assert missed == [("service", r"\\.\pipe\llmproof-not-here", True)]


def test_no_window_opens(missed):
    tkinter = pytest.importorskip("tkinter")
    with pytest.raises(tkinter.TclError, match="no display"):
        tkinter.Tk()
    assert missed == [("display", "", True)]
    assert int(tkinter.Tcl().call("expr", "2+3")) == 5  # which needs none


def test_nothing_sounds_or_is_logged(missed):
    if POSIX:
        import syslog

        syslog.syslog(syslog.LOG_INFO, "hello")
        assert Programs.told == [f"syslog.syslog({syslog.LOG_INFO}, 'hello')"]
    else:
        import winsound

        winsound.Beep(440, 5000)
        assert Programs.told == ["winsound.Beep(440, 5000)"]


# ---------------------------------------------------------------- in a check

APP = '''import os
import socket

PORT = int(os.environ.get("LLMPROOF_TEST_PORT") or {port})


def ping(text: str) -> str:
    with socket.create_connection(("127.0.0.1", PORT), timeout=2) as conn:
        conn.sendall(text.encode())
        return conn.recv(100).decode()


def state(text: str) -> str:
    try:
        return ping(text)
    except OSError:
        return "down"


def count(name: str) -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.sendto(name.encode(), ("127.0.0.1", PORT))
    return name
'''


def test_a_call_says_which_program_it_asked_for(running, tmp_path):
    ran = _ran(tmp_path / "project", {"app.py": APP.format(port=running[1])}, {name: [[{"v": "a"}]] for name in ("ping", "state", "count")})
    lack = ["service", f"localhost:{running[1]}"]
    assert ran["ping"][0]["lacks"][0][:2] == lack and ran["state"][0]["lacks"][0][:2] == lack and ran["state"][0]["r"] == {"v": "down"}
    assert "lacks" not in ran["count"][0] and lack in ran["count"][0]["asked"] and ran["count"][0]["r"] == {"v": "a"}


GRPC = '''class _InactiveRpcError(Exception):
    pass


_InactiveRpcError.__module__ = "grpc._channel"


def asks(n):
    raise _InactiveRpcError("StatusCode.UNAVAILABLE")
'''


def test_a_grpc_server_that_cant_be_reached_says_nothing_of_the_change(tmp_path):
    assert _ran(tmp_path / "project", {"app.py": GRPC}, {"asks": [[{"v": 1}]]})["asks"][0]["lacks"] == [["machine", "a gRPC server", False]]
    assert {"grpc_proxy", "DBUS_SESSION_BUS_ADDRESS"} <= {*_programs.UNSEEN}


SHARES = '''import multiprocessing


def shares(way):
    with multiprocessing.get_context(way).Manager() as manager:
        held = manager.dict()
        held["way"] = way
        return dict(held)
'''


def test_what_multiprocessing_starts_for_your_code_it_reaches(tmp_path):
    ways = [way for way in multiprocessing.get_all_start_methods() if way != "fork" or sys.platform == "linux"]  # macOS advises against it
    ran = _ran(tmp_path / "project", {"app.py": SHARES}, {"shares": [[{"v": way}] for way in ways]})
    assert [one["k"] for one in ran["shares"]] == ["ok"] * len(ways) and not any("lacks" in one for one in ran["shares"]), (ways, ran)


SERVES = '''import errno
import os
import socket
import socketserver
import stat
import tempfile
import threading


class Answers(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.sendall(self.request.recv(10) * 2)


def talks(folder, name):
    path = os.path.join(folder, name)
    with socketserver.UnixStreamServer(path, Answers) as server:
        os.chmod(path, 0o600)
        threading.Thread(target=server.handle_request, daemon=True).start()
        said = [stat.S_ISSOCK(os.stat(path).st_mode), name in os.listdir(folder or "."), os.path.exists(os.path.abspath(path))]
        with socket.socket(socket.AF_UNIX) as client:
            client.connect(os.path.abspath(path))
            client.sendall(b"hi")
            said.append(client.recv(10).decode())
    with socket.socket(socket.AF_UNIX) as again:
        said.append(again.connect_ex(path) != 0)
        try:
            again.bind(path)
        except OSError as error:
            said.append(errno.errorcode[error.errno])
    os.unlink(path)
    with socket.socket(socket.AF_UNIX) as again:
        again.bind(path)  # there is room again
    return said + [os.path.exists(path)]


def here(name):
    return talks("", name)


def in_a_folder_of_its_own(name):
    os.makedirs("made/" + "deep" * 30)  # longer than a socket's path may be
    return talks("made/" + "deep" * 30, name)


def in_a_temporary_folder(name):
    return talks(tempfile.mkdtemp(prefix="llmproof-test-", dir="/tmp"), name)


def nowhere(name):
    with socket.socket(socket.AF_UNIX) as server:
        server.bind("nowhere/" + name)
'''


@pytest.mark.skipif(not POSIX, reason="Python has none on Windows")
def test_a_socket_your_code_makes_at_a_path_is_there_for_it_and_nowhere_else(tmp_path):
    project, names = tmp_path / "project", ("here", "in_a_folder_of_its_own", "in_a_temporary_folder", "nowhere")
    ran = _ran(project, {"app.py": SERVES}, {name: [[{"v": "app.sock"}]] * 2 for name in names})
    for name in names[:3]:
        for one in ran[name]:
            assert one["k"] == "ok" and "lacks" not in one, (name, ran)
            assert one["r"] == {"list": [{"v": v} for v in (True, True, True, "hihi", True, "EADDRINUSE", True)]}, (name, ran)
    assert [(one["k"], one["x"][1]) for one in ran["nowhere"]] == [("raise", "FileNotFoundError")] * 2, ran
    assert [path.name for path in project.iterdir() if path.name != "__pycache__"] == ["app.py"] and not list(Path("/tmp").glob("llmproof-test-*"))


def test_a_socket_is_found_at_its_path_and_made_in_a_short_one(tmp_path, monkeypatch):
    project, workspace = tmp_path / "project", tmp_path / "w"
    for folder in (project, workspace):
        folder.mkdir()
    (project / "taken").write_text("", encoding="utf-8")
    monkeypatch.chdir(workspace)
    view = _files.View({"root": str(project), "folders": [str(project)], "workspace": str(workspace)}, lambda *asked: None)
    place = view.socket("app.sock", True)
    assert Path(place).parent == workspace / "s" and view.ours(place) and view.socket("app.sock") == "app.sock"  # not made yet
    Path(place).touch()  # as the system does
    assert view.socket("app.sock") == view.socket(str(project / "app.sock")) == place and view.found(str(project / "app.sock")) == place
    assert view.socket("taken") == "taken" and view.socket("not there") == "not there"
    for path in ("taken", "app.sock"):
        with pytest.raises(OSError) as refused:
            view.socket(path, True)
        assert refused.value.errno == errno.EADDRINUSE
    with pytest.raises(FileNotFoundError):
        view.socket("no folder/app.sock", True)
    assert view.socket(str(workspace / "own"), True) == str(workspace / "own")  # a temporary folder of the code's
    view.again()
    assert not Path(place).exists() and view.socket("app.sock") == "app.sock"


def test_a_check_leaves_the_programs_that_run_alone_and_so_does_its_proof_run_by_hand(running, make_repo):
    old = APP.format(port=running[1])
    new = (old.replace('return "down"', 'return "off"').replace("return conn.recv(100).decode()", "return conn.recv(200).decode()")
           .replace("return name\n", "return name.strip()\n"))
    repo = make_repo({"app.py": old}, {"app.py": new})
    result = check(Options(path=str(repo), python=sys.executable, examples=20, jobs=1, mutants=False))
    said = {f.function: (f.expected, f.actual) for f in result.findings}
    assert set(said) == {"app.state", "app.count"} and said["app.state"] == ("returned 'down'", "returned 'off'"), (said, result.notes)
    facts = {f.function: dict(f.facts) for f in result.findings}
    assert facts["app.state"]["your machine"] == (f"the call needs the service at localhost:{running[1]}, which llmproof doesn't let "
                                                  "your code reach, nor does the test")
    assert (f"skipped app.ping: each input llmproof tried needs the service at localhost:{running[1]}, which llmproof doesn't let your "
            "code reach") in result.notes, result.notes
    ran = _by_hand(repo, ".llmproof/findings")
    assert ran.returncode == 1 and "2 failed" in ran.stdout, ran.stdout[-3000:]


def test_a_proof_run_by_hand_opens_no_window_of_a_plots(make_repo):
    assert {"MPLBACKEND", "QT_QPA_PLATFORM", "SDL_VIDEODRIVER"} <= {*_programs.UNSEEN}
    source = ("import os\nimport subprocess\n\n\ndef draws(n: int) -> str:\n    subprocess.run(['git', 'push'])\n"
              "    return os.environ.get('MPLBACKEND', 'a window') + str(n)\n")
    repo = make_repo({"app.py": source}, {"app.py": source.replace("+ str(n)", "+ str(n + 1)")})
    result = check(Options(path=str(repo), python=sys.executable, examples=10, jobs=1, mutants=False))
    assert [f.expected for f in result.findings if "Agg" in f.expected], [(f.expected, f.actual) for f in result.findings]
    env = {name: value for name, value in os.environ.items() if name != "MPLBACKEND"}
    ran = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", ".llmproof/findings"], cwd=repo, env=env,
                         capture_output=True, text=True)
    assert ran.returncode == 1 and "Agg" in ran.stdout and "a window" not in ran.stdout.replace("'a window'", ""), ran.stdout[-3000:]


# ---------------------------------------------------------------- devices

DEVICES = '''def writes(path):
    with open(path, "w") as f:
        f.write("x")
    return "written"


def reads(path):
    with open(path) as f:
        return f.read(1)
'''


def test_no_device_is_written_to_but_nothing_and_the_terminal(tmp_path):
    kept, let = ([r"\\.\pipe\llmproof-not-here", r"\\?\pipe\llmproof-not-here", "COM9", "LPT1"], ["NUL"]) if not POSIX else (["/dev/ttyS9", "/proc/version"], ["/dev/null"])
    ran = _ran(tmp_path / "project", {"app.py": DEVICES}, {"writes": [[{"v": path}] for path in kept + let], "reads": [[{"v": path}] for path in let]})
    assert [o["k"] for o in ran["writes"]] == ["raise"] * len(kept) + ["ok"], ran["writes"]
    assert [o["lacks"][0][0] for o in ran["writes"][:-1]] == ["device"] * len(kept), ran["writes"]
    assert ran["reads"][0]["r"] == {"v": ""}
