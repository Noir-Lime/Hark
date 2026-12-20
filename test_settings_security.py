"""Tests of the settings page's protections (settings_web.py): what a web page of another site, or a
program on this Mac, can read or change without being Hark's own settings page.

    .venv/bin/python test_settings_security.py        PASS / FAIL lines, then ALL PASS; about ten seconds

Every request here is written out by hand and sent to the real server, started in this process on files
in a temporary folder. Nothing reads the real config, dictionary or history. No window, no browser, no
microphone, no speech model.
"""
import contextlib, json, os, queue, shutil, socket, sys, tempfile, threading, time, tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
with contextlib.redirect_stdout(sys.stderr):
    import hark
import settings_web


class FakeHark:
    """What the settings page needs of the running Hark (as in test_settings.py)."""
    polisher = None
    set = hark.Hark.set

    def __init__(self, config):
        self.config, self.flashed, self.settings = config, [], None

    def flash(self, text):
        self.flashed.append(text)


class Main:
    """Stands in for the app's main thread: one thread that runs what it is handed, in order."""
    def __init__(self):
        self.jobs = queue.SimpleQueue()
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            self.jobs.get()()

    def __call__(self, function, *args):
        self.jobs.put(lambda: function(*args))


failures = []
def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name + (f" — {detail}" if detail and not condition else ""))
    if not condition: failures.append(name)

# ------------------------------------------------------------------ the files and the server
SCRATCH = Path(tempfile.mkdtemp(prefix="hark-settings-security-"))
hark.HOME = SCRATCH / "home"; hark.HOME.mkdir()
shutil.copyfile(HERE / "config.example.toml", hark.HOME / "config.example.toml")
folder = SCRATCH / "files"; folder.mkdir()
hark.STATE, hark.CONFIG, hark.DICTIONARY = folder, folder / "config.toml", folder / "dictionary.txt"
hark.CONFIG.write_text("history = true\n" + (HERE / "config.example.toml").read_text())
hark.dictionary_file()
PRIVATE = "PRIVATE what was dictated"
os.close(os.open(folder / "history.jsonl", os.O_WRONLY | os.O_CREAT, 0o600))
(folder / "history.jsonl").write_text(json.dumps({"time": "2026-12-16 03:40:24", "app": "Notes", "kind": "dictation", "heard": PRIVATE, "text": PRIVATE}) + "\n")
logged = []
hark.log = logged.append
dist = SCRATCH / "dist"; dist.mkdir()
(dist / "index.html").write_bytes(b"<!doctype html><title>Hark settings</title><div id=app></div>\n"); (dist / "chunk-ab12cd34.js").write_bytes(b"console.log(1)\n")

server = settings_web.Server(settings_web.App(FakeHark(hark.load_config()), hark), Main(), hark.log, dist=dist)
address = server.address()
PORT = int(address.split(":")[2].split("/")[0])
SECRET = address.rstrip("/").rsplit("/", 1)[1]
HOST, BASE = f"127.0.0.1:{PORT}", f"/{SECRET}/"
answers = []  # every answer seen, whole


class Answer:
    def __init__(self, data):
        answers.append(data)
        head, _, self.body = data.partition(b"\r\n\r\n")
        self.data, self.lines = data, head.decode("latin-1").split("\r\n")
        self.status = int(self.lines[0].split()[1]) if self.lines[0].startswith("HTTP/") else 0  # 0: closed without an answer
        try: self.json = json.loads(self.body)
        except ValueError: self.json = None
        self.private = PRIVATE.encode() in data or (TOKEN.encode() in data if TOKEN else b'"token"' in data)  # the history, or the state with its token

def sent(data, port=None, wait=5.0):
    """Bytes to the server; what came back until it closed the connection."""
    got = b""
    try:
        with socket.create_connection(("127.0.0.1", port or PORT), timeout=wait) as connection:
            connection.sendall(data)
            while chunk := connection.recv(65536): got += chunk
    except OSError:
        pass  # nothing listens, it closed on us, or nothing more came in time: what came before counts
    return Answer(got)

def ask(method, path, headers=(), body=b"", host=None, version="HTTP/1.1", port=None):
    """One request written out: `headers` are (name, value) pairs, sent as given and in that order."""
    lines = [f"{method} {path} {version}"] + ([] if host is False else [f"Host: {HOST if host is None else host}"]) + [f"{name}: {value}" for name, value in headers]
    return sent(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body, port)

TOKEN = ""
TOKEN = ask("GET", BASE + "api/state").json["token"]

def change(name, content, headers=None, drop=(), extra=()):
    """A change as the page sends it — with some of its headers replaced, left out or added."""
    body = content if isinstance(content, bytes) else json.dumps(content).encode()
    use = {"Content-Type": "application/json", "X-Hark-Token": TOKEN, "Origin": f"http://{HOST}", "Sec-Fetch-Site": "same-origin", "Content-Length": str(len(body))}
    use.update(headers or {})
    return ask("POST", BASE + "api/" + name, [(key, value) for key, value in use.items() if key not in drop] + list(extra), body)

def files():
    return {path.name: path.read_bytes() for path in sorted(folder.iterdir())}

def problem(answer, status):
    return answer.status == status and isinstance(answer.json, dict) and answer.json.get("ok") is False and not answer.private

first = ask("GET", BASE + "api/history")
check("the server under test: with the secret and the right Host, the history and the state are given", first.status == 200 and first.private and len(TOKEN) >= 40 and len(SECRET) >= 40)

# ------------------------------------------------------------------ without the secret
WRONG = "A" * len(SECRET)
near = SECRET[:-1] + ("A" if SECRET[-1] != "A" else "B")
outside = [ask(method, path) for method in ("GET", "POST", "HEAD", "OPTIONS", "PUT", "TRACE") for path in ("/", "/api/state", f"/{WRONG}/", f"/{WRONG}/api/history", f"/{near}/api/history", f"/{SECRET[:20]}/api/state", f"/{SECRET}")]
check("without the secret: an empty 404 and nothing else, whatever is asked for and however", all(answer.status == 404 and answer.body == b"" for answer in outside), repr([(a.status, a.body[:40]) for a in outside if a.status != 404 or a.body][:3]))
def undated(answer): return [line for line in answer.lines if not line.startswith("Date:")]
check("without the secret: a nearly right one gets the very same answer as a wrong one", undated(ask("GET", f"/{near}/api/state")) == undated(ask("GET", f"/{WRONG}/api/state")) == undated(ask("GET", "/")))
elsewhere = [ask("GET", path) for path in (f"/?{SECRET}/api/state", f"/x/../{SECRET}/api/state", f"/%{ord(SECRET[0]):02X}{SECRET[1:]}/api/state", f"/{SECRET.swapcase()}/api/state", f"/{SECRET}\\api/state",
                                           f"/{SECRET}%2fapi/state", f"http://{HOST}{BASE}api/state", f"/{SECRET}A/api/state", f"/{SECRET}\x00/api/state")]
check("without the secret: it counts only as it is, as the first part of the path", all(answer.status == 404 and answer.body == b"" for answer in elsewhere), repr([a.status for a in elsewhere]))

# ------------------------------------------------------------------ the Host
P = BASE + "api/history"
hosts = [ask("GET", P, host=host) for host in (f"localhost:{PORT}", "127.0.0.1", f"127.0.0.1.nip.io:{PORT}", f"evil.example:{PORT}", f"127.0.0.1.:{PORT}", f"127.0.0.1:0{PORT}", f"[::1]:{PORT}", f"evil@{HOST}", f"{HOST} evil.example", f"{HOST},evil.example")]
hosts += [ask("GET", P, host=False), ask("GET", P, host=False, version="HTTP/1.0"), ask("GET", P, [("Host", HOST)]), ask("GET", P, [("Host", "evil.example")]), ask("GET", P, [("Host", HOST)], host="evil.example"),
          ask("GET", P, [("X-Forwarded-Host", HOST)], host="evil.example"), sent(f"GET {P} HTTP/1.1\r\nHost: evil.example\r\n {HOST}\r\n\r\n".encode()), sent(f"GET {P} HTTP/1.1\r\nHost:\r\n\r\n".encode()),
          ask("GET", f"http://{HOST}{P}", host="evil.example")]
check("Host: a name that merely points at this Mac, localhost, no port, none, two of them — refused, with the right secret too", all(problem(answer, 403) for answer in hosts), repr([(a.status, a.private) for a in hosts]))

# ------------------------------------------------------------------ where a request comes from
def reads(headers):
    return [ask("GET", BASE + name, headers) for name in ("api/history", "api/history?count=500", "api/state", "")]
sites = [answer for site in ("cross-site", "same-site", "CROSS-SITE", "", "bogus", "same-origin, cross-site") for answer in reads([("Sec-Fetch-Site", site)])]
sites += reads([("Sec-Fetch-Site", "same-origin"), ("Sec-Fetch-Site", "cross-site")]) + reads([("Sec-Fetch-Site", "cross-site"), ("Sec-Fetch-Site", "same-origin")])
check("another site's page (Sec-Fetch-Site): reads nothing — not the history, not the state, not the page", all(problem(answer, 403) for answer in sites), repr([(a.status, a.private) for a in sites if not problem(a, 403)][:4]))
opened = [ask("GET", BASE, [("Sec-Fetch-Site", "none")]), ask("GET", BASE + "api/history", [("Sec-Fetch-Site", "none")]), ask("GET", BASE + "api/state", [("Sec-Fetch-Site", "none")])]
check("an address typed or opened by Hark's menu (Sec-Fetch-Site: none): the page, but nothing under api/", opened[0].status == 200 and problem(opened[1], 403) and problem(opened[2], 403))
own = reads([("Origin", f"http://{HOST}"), ("Sec-Fetch-Site", "same-origin")])
check("the page's own requests (its Origin, Sec-Fetch-Site: same-origin) are answered", all(answer.status == 200 for answer in own))
# What a browser engine (WebKit) was seen to send when another site's page fetched its own server and
# was redirected here: the other site's Origin, and no Sec-Fetch-Site at all. The contract: 403.
origins = [answer for origin in ("http://evil.example", "http://localhost:" + str(PORT), "http://127.0.0.1:1", "null", "https://" + HOST) for answer in reads([("Origin", origin)])]
check("another site's Origin on a read (no Sec-Fetch-Site): 403, and neither the history nor the state is sent", all(problem(answer, 403) for answer in origins),
      f"{sum(a.private for a in origins)} of {len(origins)} answers held the history or the state; statuses {sorted({a.status for a in origins})}")

# ------------------------------------------------------------------ changes
ADD = {"action": "put", "phrase": "attacker", "text": "ATTACKER-TEXT"}
before = files()
refused = {
    "no token": change("replacements", ADD, drop=("X-Hark-Token",)),
    "an empty token": change("replacements", ADD, {"X-Hark-Token": ""}),
    "a wrong token": change("replacements", ADD, {"X-Hark-Token": "A" * len(TOKEN)}),
    "a nearly right token": change("replacements", ADD, {"X-Hark-Token": TOKEN[:-1] + ("A" if TOKEN[-1] != "A" else "B")}),
    "the secret as the token": change("replacements", ADD, {"X-Hark-Token": SECRET}),
    "the token twice": change("replacements", ADD, extra=[("X-Hark-Token", TOKEN)]),
    "the token twice in one header": change("replacements", ADD, {"X-Hark-Token": f"{TOKEN}, {TOKEN}"}),
    "the token in the address": ask("POST", BASE + "api/replacements?token=" + TOKEN, [("Content-Type", "application/json"), ("Content-Length", str(len(json.dumps(ADD))))], json.dumps(ADD).encode()),
    "the token in the body": change("replacements", {**ADD, "token": TOKEN}, drop=("X-Hark-Token",)),
    "the token as a cookie": change("replacements", ADD, {"Cookie": "X-Hark-Token=" + TOKEN}, drop=("X-Hark-Token",)),
    "another site's Origin": change("replacements", ADD, {"Origin": "http://evil.example"}, drop=("Sec-Fetch-Site",)),
    "Origin: null": change("replacements", ADD, {"Origin": "null"}, drop=("Sec-Fetch-Site",)),
    "Origin: localhost with this port": change("replacements", ADD, {"Origin": f"http://localhost:{PORT}"}, drop=("Sec-Fetch-Site",)),
    "Origin: this address on another port": change("replacements", ADD, {"Origin": "http://127.0.0.1:1"}, drop=("Sec-Fetch-Site",)),
    "its own Origin and another": change("replacements", ADD, extra=[("Origin", "http://evil.example")]),
    "its own Origin and another in one header": change("replacements", ADD, {"Origin": f"http://{HOST}, http://evil.example"}),
    "Sec-Fetch-Site: cross-site": change("replacements", ADD, {"Sec-Fetch-Site": "cross-site"}, drop=("Origin",)),
    "Sec-Fetch-Site: same-site": change("replacements", ADD, {"Sec-Fetch-Site": "same-site"}, drop=("Origin",)),
    "Sec-Fetch-Site: none": change("replacements", ADD, {"Sec-Fetch-Site": "none"}, drop=("Origin",)),
    "text/plain": change("replacements", ADD, {"Content-Type": "text/plain"}),
    "text/plain;charset=UTF-8": change("replacements", ADD, {"Content-Type": "text/plain;charset=UTF-8"}),
    "a form's type": change("replacements", ADD, {"Content-Type": "application/x-www-form-urlencoded"}),
    "multipart": change("replacements", ADD, {"Content-Type": "multipart/form-data; boundary=x"}),
    "text/plain; application/json": change("replacements", ADD, {"Content-Type": "text/plain; application/json"}),
    "no Content-Type": change("replacements", ADD, drop=("Content-Type",)),
    "GET": ask("GET", BASE + "api/replacements?action=put&phrase=attacker&text=x", [("X-Hark-Token", TOKEN)]),
    "PUT": ask("PUT", BASE + "api/replacements", [("Content-Type", "application/json"), ("X-Hark-Token", TOKEN), ("Content-Length", str(len(json.dumps(ADD))))], json.dumps(ADD).encode()),
    "a wrong Host": ask("POST", BASE + "api/replacements", [("Content-Type", "application/json"), ("X-Hark-Token", TOKEN), ("Content-Length", str(len(json.dumps(ADD))))], json.dumps(ADD).encode(), host=f"evil.example:{PORT}"),
    "the dictionary, another site's Origin": change("dictionary", {"action": "add", "term": "ATTACKER"}, {"Origin": "http://evil.example"}),
    "a snippet, no token": change("snippets", ADD, drop=("X-Hark-Token",)),
    "a setting, text/plain": change("settings", {"key": "history", "value": False}, {"Content-Type": "text/plain"}),
    "a setting that the page does not offer": change("settings", {"key": "hotkey", "value": "rightShift"}),
    "a setting's value that cannot be": change("settings", {"key": "cleanup", "value": "bogus\nhotkey = \"rightShift\""}),
}
wrong = {name: answer.status for name, answer in refused.items() if answer.status not in (400, 403, 405, 415) or answer.json is None or answer.json.get("ok") is not False}
check("a change without the token, from another site, of another type or method: refused, and no file changes", not wrong and files() == before, repr(wrong) + ("" if files() == before else " — and a file changed"))

# ------------------------------------------------------------------ lengths, and one request per connection
J = json.dumps(ADD).encode()
def lengths(*headers, body=J):
    return ask("POST", BASE + "api/replacements", [("Content-Type", "application/json"), ("X-Hark-Token", TOKEN), *headers], body)
second = f"POST {BASE}api/replacements HTTP/1.1\r\nHost: {HOST}\r\nContent-Type: application/json\r\nX-Hark-Token: {TOKEN}\r\nContent-Length: {len(J)}\r\n\r\n".encode() + J
odd = [lengths(), lengths(("Transfer-Encoding", "chunked"), body=b"%x\r\n%s\r\n0\r\n\r\n" % (len(J), J)), lengths(("Content-Length", str(len(J))), ("Content-Length", str(len(J)))), lengths(("Content-Length", str(len(J))), ("Content-Length", "5")),
       lengths(("Content-Length", f"+{len(J)}")), lengths(("Content-Length", "-1")), lengths(("Content-Length", hex(len(J)))), lengths(("Content-Length", f"{len(J)}, {len(J)}")), lengths(("Content-Length", "65537")),
       lengths(("Content-Length", "9" * 500)), lengths(("Transfer-Encoding", "chunked"), ("Content-Length", str(len(J))), body=b"%x\r\n%s\r\n0\r\n\r\n" % (len(J), J)),
       lengths(("Transfer-Encoding", "chunked"), ("Content-Length", "0"), body=b"0\r\n\r\n" + second), lengths(("Content-Length", "2"), body=b"{}" + second)]
check("lengths: none, two, odd spellings, too much, chunked — refused; a second request behind the first is not carried out", all(answer.status in (400, 411, 413) and answer.data.count(b"HTTP/1.0 ") == 1 for answer in odd) and files() == before,
      repr([(a.status, a.data.count(b"HTTP/1.0 ")) for a in odd]))
pair = sent((f"GET {BASE}api/state HTTP/1.1\r\nHost: {HOST}\r\nConnection: keep-alive\r\n\r\n" * 2).encode())
check("one connection, one answer: a kept-alive connection is closed after it", pair.status == 200 and pair.data.count(b"HTTP/1.0 ") == 1 and b"Connection: close" in pair.data)

# ------------------------------------------------------------------ bodies
bodies = [b"\xff\xfe", b"\xef\xbb\xbf" + J, J.decode().encode("utf-16"), b"[" + J + b"]", b'"x"', b"null", b"5", b"[" * 30000 + b"]" * 30000, b'{"a":' * 10000 + b"1" + b"}" * 10000,
          b'{"action": "put", "phrase": {"x": "attacker"}, "text": "x"}', b'{"action": "put", "phrase": "attacker", "text": ' + b"9" * 60000 + b"}", b'{"action": "put", "phrase": "attacker", "text": 1e999}',
          b'{"action": "put", "phrase": "attacker", "text": NaN}', b'{"action": "put", "phrase": "attacker", "text": "x", "table": "styles"}', b'{"action": "__proto__", "phrase": "attacker", "text": "x"}',
          b'{"action": "put", "phrase": "attacker\\ud800", "text": "x"}', b'{"action": "put", "phrase": "attacker", "text": "x\\udfff"}', b'{"action": "put", "phrase": "attacker", "text": "x\\u0000y"}',
          b'{"action": "put", "phrase": "attacker", "text": "\\u001b[2Jx"}', b'{"action": "put", "phrase": "attacker\\nhotkey = 1", "text": "x"}', b'{"action": "put", "phrase": "attacker\\u2028x", "text": "x"}',
          b'{"action": "put", "phrase": "attacker\\u0085x", "text": "x"}', json.dumps({"action": "put", "phrase": "a" * 201, "text": "x"}).encode(), json.dumps({"action": "put", "phrase": "attacker", "text": "x" * 5001}).encode()]
got = [change("replacements", body) for body in bodies]
check("bodies that are not what the page sends — not UTF-8, nested 30,000 deep, huge numbers, control characters, too long — 400, nothing changes, the server lives",
      all(problem(answer, 400) for answer in got) and files() == before and ask("GET", BASE + "api/state").status == 200, repr([a.status for a in got]))

# ------------------------------------------------------------------ paths
MARK = b"def built(folder)"  # a line of settings_web.py
names = ["../settings_web.py", "..%2fsettings_web.py", "..%2f..%2fsettings_web.py", "../../settings_web.py", "....//settings_web.py", "%2e%2e/settings_web.py", "..\\settings_web.py", "/etc/passwd", "//etc/passwd", "history.jsonl",
         "config.toml", "../files/history.jsonl", "index.html/", "index.html%00.js", "index.html/../../x", ".", "..", "api", "api/", "api/state/", "api//state", "./api/state", "api/../api/state", "%61pi/state", "api%2fstate", "API/STATE", "api/state;x"]
found = [ask("GET", BASE + name) for name in names]
check("paths: no way out of the built page, and an address under api/ only as it is written", all(problem(answer, 404) and MARK not in answer.body and b"root:" not in answer.body for answer in found), repr([(n, a.status) for n, a in zip(names, found) if a.status != 404]))
queries = [ask("GET", BASE + name) for name in ("api/history?count=0", "api/history?count=501", "api/history?count=-1", "api/history?count=%31", "api/history?count=1&count=500", "api/history?file=/etc/passwd", "api/state?x=1", "chunk-ab12cd34.js?x=1")]
check("queries: only count=1…500 on the history", all(problem(answer, 400) for answer in queries) and ask("GET", BASE + "api/history?count=500").status == 200)
long = [ask("GET", BASE + "api/history?count=" + "1" * 70000), ask("GET", P, [("X-Long", "x" * 70000)]), ask("GET", P, [(f"X-{number}", "x") for number in range(150)]), sent(b"\x16\x03\x01\x02\x00" + b"\x00" * 300 + b"\r\n\r\n")]
check("very long request lines and headers, and what is not HTTP: refused without the history", [answer.status for answer in long] == [414, 431, 431, 400] and not any(answer.private for answer in long), repr([a.status for a in long]))

# ------------------------------------------------------------------ what is stored
def tables():
    return tomllib.loads(hark.CONFIG.read_text())
start = tables()
PHRASES = ["]", "[replacements]", "[snippets]", "[[transforms]]", 'x" = "y', "x = 1", "a.b.c", '"quoted"', "'single'", "back\\slash", "ends in a backslash\\", "\\n", "\\u0041", "# not a comment", 'key = """', "'''", '{inline = "table"}',
           "history", "hotkey", "<script>alert(1)</script>", "é😀‮", "a=b#c"]
TEXTS = ['line one\n[snippets]\nhotkey = "rightShift"\nhistory = false', '"""', "'''\n[styles]\ny = 1", "\\", '\\"', '"\nhistory = false\n"', "a\tb", "one\r\ntwo\rthree", "sep arated", "\\u0041", "${x} %s {0}", "x" * 5000, "]", "# x", '" # "']
expected = {}
for number, phrase in enumerate(PHRASES):
    for table in ("replacements", "snippets"):
        text = TEXTS[number % len(TEXTS)]
        answer = change(table, {"action": "put", "phrase": phrase, "text": text})
        expected.setdefault(table, dict(start[table]))[phrase] = text.replace("\r\n", "\n").replace("\r", "\n")
        if answer.status != 200: failures.append(f"stored: {phrase!r} was not taken ({answer.status})"); print(f"FAIL stored: {phrase!r} was not taken ({answer.status})")
for number, text in enumerate(TEXTS):
    change("snippets", {"action": "put", "phrase": f"text {number}", "text": text})
    expected["snippets"][f"text {number}"] = text.replace("\r\n", "\n").replace("\r", "\n")
now = tables()
others = {key: value for key, value in now.items() if key not in expected}
check("stored: phrases and texts that look like TOML — brackets, quotes, other tables, other settings — end up as that one value and nothing else",
      now["replacements"] == expected["replacements"] and now["snippets"] == expected["snippets"] and others == {key: value for key, value in start.items() if key not in expected})
loaded = hark.load_config()
check("stored: hark.py reads the file as before — the same settings, the tables as they were put", loaded.snippets == expected["snippets"] and loaded.replacements == expected["replacements"] and loaded.hotkey == "fn" and loaded.history is True and loaded.styles == start["styles"])
state = ask("GET", BASE + "api/state").json
check("stored: the state gives every phrase and text back as it was put", {pair["phrase"]: pair["text"] for pair in state["snippets"]} == expected["snippets"] and {pair["phrase"]: pair["text"] for pair in state["replacements"]} == expected["replacements"])
for table in ("replacements", "snippets"):
    for phrase in expected[table]:
        if phrase not in start[table]: change(table, {"action": "remove", "phrase": phrase})
check("stored: and taken out again, the config file says what it said before", tables() == start)

TERMS = ["[replacements]", "]", 'x = "y"', "<script>alert(1)</script>", '"quoted"', "term # not a comment", "Ünïcödé 😀", "back\\slash", "a,b", "  spaced   out  "]
BAD = ["#comment", "a\nb", "a\rb", "a b", "a b", "a\x0bb", "a\x0cb", "a\x1cb", "a\x85b", "a\x00b", "a\x1bb", "", "   ", "x" * 101]
lines = hark.DICTIONARY.read_text().splitlines()
took = [change("dictionary", {"action": "add", "term": term}).status for term in TERMS]
kept = hark.DICTIONARY.read_text()
turned = [change("dictionary", {"action": "add", "term": term}).status for term in BAD]
check("stored: a dictionary term is one line of the file, whatever it holds; what could become a second line or a comment is refused",
      took == [200] * len(TERMS) and turned == [400] * len(BAD) and hark.DICTIONARY.read_text() == kept and kept.splitlines() == lines + [" ".join(term.split()) for term in TERMS], repr((took, turned)))
gone = change("dictionary", {"action": "remove", "term": lines[0]})
check("stored: a comment line of the dictionary cannot be removed", gone.status == 200 and gone.json["changed"] is False and hark.DICTIONARY.read_text() == kept)

# ------------------------------------------------------------------ what could tell the secret
typed = ("attacker", "ATTACKER", "rightShift", "not a comment", "Ünïcödé", "alert(1)")
check("the secret: in no answer, and no answer sends the browser elsewhere or opens the door to other sites", not any(SECRET.encode() in data or b"\r\nlocation:" in data.lower() or b"access-control" in data.lower() for data in answers))
check("the secret: not in the log, nor the token, nor anything that was typed", logged and not any(SECRET in line or TOKEN in line or any(word in line for word in typed) for line in logged), repr([line for line in logged if SECRET in line or TOKEN in line][:1]))
check("no file is left behind beside the config, the dictionary and the history", sorted(path.name for path in folder.iterdir()) == ["config.toml", "dictionary.txt", "history.jsonl"])
fixed = [b"Cache-Control: no-store", b"Referrer-Policy: no-referrer", b"X-Content-Type-Options: nosniff", b"X-Frame-Options: DENY", b"Cross-Origin-Resource-Policy: same-origin", b"Cross-Origin-Opener-Policy: same-origin",
         b"Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; media-src blob:; form-action 'none'; base-uri 'none'; frame-ancestors 'none'"]
check("every answer, the refusals too, carries the fixed headers", all(all(header in data for header in fixed) for data in answers if data.startswith(b"HTTP/")))

# ------------------------------------------------------------------ connections that say nothing, and many at once
def page_answers(within):
    """Whether the page's own request is answered within so many seconds (asked again and again until then)."""
    end = time.monotonic() + within
    while time.monotonic() < end:
        if ask("GET", BASE + "api/state").status == 200: return True
        time.sleep(0.2)
    return False

# Seen from a real browser engine too: a page of another site that knows only the port holds the
# connections open with <link rel="preconnect">, and the settings page gets no answer while it does.
silent = [socket.create_connection(("127.0.0.1", PORT)) for _ in range(40)]
time.sleep(0.3)
check("40 connections that send nothing do not keep the settings page from being answered (within 5 seconds)", page_answers(5))
for connection in silent: connection.close()
check("… and it is answered again once they are gone", page_answers(20))

def held(start, more=b"x", port=None, limit=8.0):
    """How many seconds the server keeps a connection that sends `start` and then one more byte every
    half second, and what it answered meanwhile."""
    got, began = b"", time.monotonic()
    with socket.create_connection(("127.0.0.1", port or PORT), timeout=0.5) as connection:
        try:
            connection.sendall(start)
            while time.monotonic() - began < limit:
                try:
                    chunk = connection.recv(65536)
                    if not chunk: break
                    got += chunk
                except TimeoutError:
                    connection.sendall(more)
        except OSError:
            pass  # hung up on
    return time.monotonic() - began, got

# The 16 places can also be held by connections that do send — a little, and then a little more.
limit = settings_web.HEAD + 1.5
took, got = held(b"G", b"E")
check("a request that comes a byte at a time is hung up on within seconds, however long each byte takes", took < limit and got == b"", f"{took:.1f} s, {got[:40]!r}")
took, got = held(b"POST /x HTTP/1.1\r\nHost: evil.example\r\nContent-Length: 1000000\r\n\r\n")
check("a refused request is answered at once, and its body, which never ends, is not waited for", took < limit and b" 403 " in got[:15], f"{took:.1f} s, {got[:40]!r}")
real_whole, server.listener.whole = server.listener.whole, 1.0
took, got = held(f"POST {BASE}api/dictionary HTTP/1.1\r\nHost: {HOST}\r\nContent-Type: application/json\r\nX-Hark-Token: {TOKEN}\r\nContent-Length: 60000\r\n\r\n".encode())
server.listener.whole = real_whole
check("a request with the secret has one limit for all of it, not a new one for every byte (here: one second)", took < 3 and b" 200 " not in got, f"{took:.1f} s, {got[:40]!r}")
check("the page is answered after all that", page_answers(5))

counts, stop = {"answered": 0, "turned away": 0}, threading.Event()
def hammer():
    while not stop.is_set():
        counts["answered" if ask("GET", "/x").status == 404 else "turned away"] += 1
crowd = [threading.Thread(target=hammer, daemon=True) for _ in range(100)]
slow = [socket.create_connection(("127.0.0.1", PORT)) for _ in range(12)]  # twelve of the sixteen places are taken meanwhile
resting = threading.active_count()
for thread in crowd: thread.start()
most, began = 0, time.monotonic()
while time.monotonic() - began < 1.5:
    most = max(most, threading.active_count() - resting - len(crowd)); time.sleep(0.005)
stop.set()
for thread in crowd: thread.join(10)
for connection in slow: connection.close()
check("a hundred programs asking at once without the secret: the server's threads stay few, and the page is answered afterwards", most <= 16 and counts["answered"] > 0 and page_answers(20), f"{most} more threads, {counts}")

brief = settings_web.Server(server.app, server.on_main, hark.log, idle=1.0, dist=dist)
there = brief.address()
port = int(there.split(":")[2].split("/")[0])
hung = [socket.create_connection(("127.0.0.1", port)) for _ in range(16)]
began = time.monotonic()
while time.monotonic() - began < 1.6 and brief.running():
    ask("GET", "/x", port=port); ask("GET", f"/{WRONG}/api/state", port=port, host=f"127.0.0.1:{port}")
check("idle: requests without the secret and connections that hang do not keep the server from closing", not brief.running() and time.monotonic() - began < 1.6, f"still running after {time.monotonic() - began:.1f} s")
for connection in hung: connection.close()

last = settings_web.Server(server.app, server.on_main, hark.log, dist=dist)
there = last.address()
port = int(there.split(":")[2].split("/")[0])
hung = [socket.create_connection(("127.0.0.1", port)) for _ in range(16)]
for connection in hung[:8]: connection.sendall(b"GET /")  # half a request
time.sleep(0.2)
began = time.monotonic()
last.stop()
took = time.monotonic() - began
try: socket.create_connection(("127.0.0.1", port), timeout=2).close(); closed = False
except OSError: closed = True
check("stop (as when Hark quits): at once, with sixteen connections hanging half-way — and nothing listens any more", took < 2.5 and closed and not last.running(), f"{took:.1f} s, closed: {closed}")
late = b""
try:
    hung[0].settimeout(3)
    hung[0].sendall(f"{there.split('/', 3)[3]}api/state HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())  # the rest of the request, with the right secret
    while chunk := hung[0].recv(65536): late += chunk
except OSError:
    pass
check("stop: a connection that was open before it is not answered afterwards", late == b"", repr(late[:60]))
for connection in hung: connection.close()

server.stop()
shutil.rmtree(SCRATCH, ignore_errors=True)
print("ALL PASS" if not failures else f"{len(failures)} FAILED: " + "; ".join(failures))
sys.exit(1 if failures else 0)
