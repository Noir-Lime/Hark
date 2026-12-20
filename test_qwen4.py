"""Tests of the Qwen 4 client (qwen4.py) against a stand-in for MTPLX's server: mostly of the early end of a
clean-up answer (qwen4.complete, and Engine.request, which uses it).

    python test_qwen4.py        PASS / FAIL lines, then ALL PASS; about 15 seconds

The stand-in is a small server in this file, on the loopback address. It replays answer streams frame by frame
at set times, takes one request of a session at a time and refuses a second one the way MTPLX does, and notes
when the client closed the connection. Some streams were recorded from the real server (RECORDED: what was said,
the answer, when each piece of text arrived and when the finish frame did; the recordings have the time of each
frame and the whole text, not each frame's text, so the text is cut into that many pieces here). The others are
made by hand.

Nothing here contacts or starts a real model server: the port and the state folder are this test's own, and the
engine under test runs without its keeper thread. No model, no microphone, no window.

The last part is about the number in the server's pid file, which can be left over and belong to another process
by now: such a process is never taken for the server and never signalled. The processes there are ones this test
starts itself, and the keeper that runs there can start nothing.

A line that begins with OPEN is a known limit that is still there (FIXED once it is gone): it is reported, and
does not fail the run.
"""
import http.server, json, math, os, re, select, shutil, signal, socket, statistics, subprocess, sys, tempfile, threading, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
SCRATCH = Path(tempfile.mkdtemp(prefix="hark-qwen4-test-"))

failures = []
def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name + (f" — {detail}" if detail and not condition else ""))
    if not condition: failures.append(name)

def known(name, gone):
    """A limit that is known: OPEN while it is there, FIXED when it is not. Never a failure."""
    print(("FIXED " if gone else "OPEN ") + name)


# ---------------------------------------------------------------------------------------------- the stand-in server

ENVELOPE = {"id": "chatcmpl-test", "object": "chat.completion.chunk", "created": 0, "model": "qwen4"}

def frame(delta=None, finish=None, **more):
    """One frame of a stream, in the shape MTPLX gives it."""
    return {**ENVELOPE, "choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}], **more}


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"                       # a stream goes out in chunks, as the real server's does

    def log_message(self, *arguments):
        pass

    def setup(self):
        super().setup()
        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)    # each frame leaves when it is written

    def until(self, moment):
        """Waits until `moment`; False when the client closed the connection before that."""
        while True:
            left = moment - time.monotonic()
            if left <= 0:
                return True
            try:
                if select.select([self.connection], [], [], min(left, 0.2))[0] and self.connection.recv(1, socket.MSG_PEEK) == b"":
                    return False
            except OSError:
                return False

    def event(self, what):
        data = b"data: [DONE]\n\n" if what == "done" else b"data: " + json.dumps(what).encode() + b"\n\n"
        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data) + (b"0\r\n\r\n" if what == "done" else b""))

    def open_stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

    def refuse(self, session):
        """The answer to a request for a session that is still busy, in either of the two ways MTPLX gives it."""
        detail = f"session {session} is already in flight"
        if self.server.refusal == 409:
            body = json.dumps({"detail": detail}).encode()
            self.send_response(409)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.open_stream()
            self.event(frame(finish="error", error={"message": detail, "type": "invalid_request_error", "code": "HTTPException"}))
            self.event("done")

    def do_POST(self):
        start, fake = time.monotonic(), self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        session = self.headers.get("X-MTPLX-Session-Id")
        record = {"session": session, "body": body, "busy": False, "left": None, "frames": 0, "over": threading.Event()}
        with fake.lock:
            fake.seen.append(record)
            record["busy"] = time.monotonic() < fake.flight.get(session, 0.0)
            script = None if record["busy"] else fake.scripts.pop(0)
            if script:
                fake.flight[session] = math.inf         # from here on the session is taken
        try:
            if script is None:
                return self.refuse(session)
            try:
                self.open_stream()
                for at, what in script["steps"]:
                    if not self.until(start + at / 1000):
                        raise ConnectionError("the client left")
                    if what == "cut":                   # the server goes away in the middle of an answer
                        self.connection.shutdown(socket.SHUT_RDWR)
                        break
                    if what == "done":
                        fake.flight[session] = 0.0      # the turn is over before its last frame is out
                    self.event(what)
                    record["frames"] += 1
            except OSError:
                record["left"] = round((time.monotonic() - start) * 1000)
                time.sleep(script["linger"])            # still busy with the turn that the client walked away from
            finally:
                fake.flight[session] = 0.0
        finally:
            self.close_connection = True
            record["over"].set()


class Fake(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.lock = threading.Lock()
        self.scripts = []                               # the answers to the next requests, in order
        self.seen = []                                  # one record per request
        self.flight = {}                                # session -> until when it is busy
        self.refusal = "stream"                         # how a busy session is refused: inside a stream, or with 409


def stream(pieces, times, finish=None, *, kept=1792, read=55, made=None, note=True, reason="stop", linger=0.0, cut=None):
    """The script of one answer, times in ms after the request: the server's progress note just before the first
    text, the pieces of text, then the finish frame with the token counts and [DONE] — or, with `cut`, the
    connection closed at that time instead. `linger`: seconds the session stays busy after the client left."""
    steps = [(times[0] - 1, frame(mtplx_progress={"completion_tokens": 1, "cached_tokens": kept, "new_prefill_tokens": read}))] if note else []
    steps += [(at, frame({"content": piece})) for at, piece in zip(times, pieces)]
    if cut is not None:
        steps.append((cut, "cut"))
    else:
        made = made or len(pieces) + 1
        usage = {"prompt_tokens": kept + read, "completion_tokens": made, "total_tokens": kept + read + made,
                 "prompt_tokens_details": {"cached_tokens": kept}}
        steps += [(finish, frame(finish=reason, usage=usage, timings={"prompt_n": kept + read, "predicted_n": made})), (finish + 0.1, "done")]
    return {"steps": steps, "linger": linger}


fake = Fake()
threading.Thread(target=fake.serve_forever, daemon=True).start()
os.environ.update(HARK_QWEN4_PORT=str(fake.server_address[1]), HARK_QWEN4_STATE=str(SCRATCH / "state"),
                  HARK_QWEN4_LOG=str(SCRATCH / "server.log"))
os.environ.pop("HARK_QWEN4_SESSION", None)
import qwen4
assert qwen4.PORT == fake.server_address[1] and qwen4.STATE == SCRATCH / "state", "the test must not reach the real server"


class Quiet(qwen4.Engine):
    """The engine without its keeper: nothing looks for a real server, and nothing starts one."""
    def mind(self):
        pass

def never():
    raise AssertionError("a test must not start a model server")

engine = Quiet(SCRATCH / "pack")
engine.server.start = never
engine.up = True
for job in ("clean", "command"):
    engine.add_spec(job, {"system": "Tidy the dictation.", "template": "{{text}}"})
engine.fresh.clear()


def ask(said, script, *, job="clean", deadline=2.0, settle=True):
    """One request through Engine.run, answered by `script`: (the result, the ms it took, the stand-in's records
    of it — more than one when the session was busy at first). `settle` waits until the stand-in is done with it."""
    fake.scripts[:] = [script]
    first = len(fake.seen)
    start = time.monotonic()
    result = engine.run(job, {"text": said}, deadline=deadline)
    took = (time.monotonic() - start) * 1000
    records = fake.seen[first:]
    if settle:
        for record in records:
            record["over"].wait(5)
    return result, took, records

def early(result, records):
    """The answer was taken before the server's finish frame: the client left a stream that had more to send."""
    return result["finish"] == "stop" and records[-1]["left"] is not None and result["gen_tokens"] is None

def whole(result, records, script):
    """The answer was read to the server's last frame, as it always was before."""
    return records[-1]["left"] is None and records[-1]["frames"] == len(script["steps"]) and result["gen_tokens"] is not None

def spaced(count, start=20, step=15):
    return [start + step * index for index in range(count)]

def cut(text, count):
    """A recorded answer in (at most) `count` pieces: the first word alone, as the server sends it, the rest spread
    evenly, a mark apart from its word."""
    bits = re.findall(r"\s*\w+|\s*[^\w\s]", text)
    assert "".join(bits) == text, text
    count = min(count, len(bits))
    if count == 1:
        return [text]
    rest, groups, pieces, at = bits[1:], count - 1, [bits[0]], 0
    size, extra = divmod(len(rest), groups)
    for index in range(groups):
        take = size + (index >= groups - extra)
        pieces.append("".join(rest[at:at + take]))
        at += take
    return pieces


# Recorded from the real server (MTPLX 3.1.0, Qwen4-35B-A3B, Hark's clean-up prompt), each line: a name, whether the
# rule is expected to take the answer early (judged by hand), what was said, the answer, when each piece of text
# arrived and when the finish frame did (ms after the request was sent), and the finish frame's token counts
# (prompt, of which kept by the server, generated). "pacer0" rows: the server ran with MTPLX_STREAM_PACER=0.
RECORDED = [
    ("samp:4:s", True,
     "see you tomorrow",
     "See you tomorrow.",
     [55.5, 97.4], 144.1, 1845, 1845, 5),
    ("run1:8:m", True,
     "can you send me the slides before the meeting starts",
     "Can you send me the slides before the meeting starts?",
     [171.9, 215.6, 221.2, 226.8, 232.3, 237.9, 243.5, 248.6, 254.2, 254.3], 336.3, 1852, 1792, 12),
    ("run1:4:l", True,
     "so um I looked at the numbers again this morning and I think we should move the launch to the second week of March because the the testing team still needs about ten more days and nobody wants to ship it half finished",
     "So I looked at the numbers again this morning and I think we should move the launch to the second week of March because the testing team still needs about ten more days and nobody wants to ship it half finished.",
     [49.4, 99.2, 106.5, 113.7, 120.9, 128.3, 135.7, 142.9, 143.1, 148.8, 154.3, 159.9, 164.9, 170.5, 176.1, 181.7, 181.9, 187.3, 192.6, 198.0, 203.3,
     208.6, 214.1, 219.4, 219.6, 245.2, 250.3, 255.4, 260.5, 265.3, 270.4, 275.1, 280.2, 280.5, 285.2, 289.9, 294.6, 299.3, 304.0, 308.7, 313.5],
     370.0, 1885, 1885, 43),
    ("run2:0:rep", True,
     "good morning everyone",
     "Good morning, everyone.",
     [51.1, 95.2, 138.1], 186.7, 1845, 1845, 6),
    ("run2:2:rep", True,
     "I will be about ten minutes late to the meeting this afternoon",
     "I will be about ten minutes late to the meeting this afternoon.",
     [49.8, 87.5, 92.8, 98.2, 103.5, 108.8, 114.2, 119.5, 126.9, 127.0], 173.8, 1854, 1854, 14),
    ("run2:3:new", True,
     "the report is almost done and I just need to check the numbers in the second table before I send it to you tonight",
     "The report is almost done, and I just need to check the numbers in the second table before I send it to you tonight.",
     [198.4, 243.4, 276.8, 282.7, 288.6, 294.5, 300.4, 306.3, 312.2, 317.2, 317.4, 323.3, 328.5, 334.2, 340.0, 345.8, 351.6, 357.4, 360.4], 410.0,
     1866, 1792, 27),
    ("run2:4:rep", True,
     "we talked about the budget for next year and agreed that the marketing team gets a little more while the travel budget stays the same and everything else will be decided at the meeting in January when the final numbers are in",
     "We talked about the budget for next year and agreed that the marketing team gets a little more, while the travel budget stays the same, and everything else will be decided at the meeting in January when the final numbers are in.",
     [47.4, 92.3, 98.3, 104.6, 111.0, 117.3, 123.7, 129.0, 135.4, 135.6, 141.6, 146.8, 152.8, 157.7, 162.9, 169.0, 175.1, 175.2, 195.3, 199.8, 205.2,
     210.7, 216.2, 221.6, 227.0, 232.5, 240.9, 246.7, 252.4, 258.1, 263.8, 269.5, 275.3, 280.2, 280.4, 286.1, 291.7, 297.3, 302.4, 308.0, 317.2,
     322.8, 322.9], 359.4, 1884, 1884, 46),
    ("run2:5:rep", False,    # an "and" left out at a new sentence
     "yesterday I spoke with the landlord about the broken heating in the kitchen and he promised to send someone on Thursday morning between eight and ten so one of us has to be at home then and I also asked him about the window in the hallway that does not close properly and he said he would have a look at it at the same time but could not promise anything before the end of the month",
     "Yesterday I spoke with the landlord about the broken heating in the kitchen, and he promised to send someone on Thursday morning between eight and ten, so one of us has to be at home then. I also asked him about the window in the hallway that does not close properly, and he said he would have a look at it at the same time but could not promise anything before the end of the month.",
     [50.1, 92.7, 98.7, 104.2, 109.7, 115.8, 121.8, 127.9, 133.9, 134.1, 160.6, 166.0, 171.4, 176.8, 182.2, 187.8, 192.3, 197.8, 198.0, 204.8, 211.7,
     217.1, 223.9, 229.7, 230.0, 235.2, 240.4, 245.6, 250.9, 256.1, 261.3, 266.5, 280.4, 286.2, 292.0, 297.8, 303.6, 309.4, 315.2, 320.5, 325.1,
     359.2, 366.7, 374.1, 380.9, 388.4, 394.6, 394.9, 400.3, 405.7, 411.1, 416.4, 421.6, 425.9, 431.4, 431.7, 436.7, 441.5, 446.7, 451.8, 457.0,
     461.7, 466.9, 467.2, 472.2, 477.2, 482.3, 487.3, 492.3, 497.4, 502.4, 505.5], 561.4, 1920, 1920, 82),
    ("run2:7:rep", True,
     "so um I think the the best option is to take the early train on Friday because the later one is always full and we would have to stand the whole way which nobody wants after a long week",
     "So I think the best option is to take the early train on Friday because the later one is always full and we would have to stand the whole way, which nobody wants after a long week.",
     [51.8, 92.6, 98.4, 104.2, 109.9, 115.7, 121.4, 126.3, 132.1, 132.4, 137.4, 142.9, 148.3, 153.8, 159.3, 164.1, 169.6, 169.8, 175.3, 180.7, 185.4,
     190.8, 196.2, 201.6, 206.4, 206.6, 213.9, 221.2, 228.5, 235.8, 242.7, 243.0, 248.4, 253.8, 259.1, 264.5, 269.8, 276.2, 281.6], 321.5, 1881, 1881,
     40),
    ("run6:clean:1", True,
     "Thanks, that works for me.",
     "Thanks, that works for me.",
     [169.2, 207.9, 215.5, 221.6, 228.1, 234.7, 241.2], 260.2, 1849, 1792, 8),
    ("run6:clean:3", True,
     "I'll be there in ten minutes.",
     "I'll be there in ten minutes.",
     [171.4, 209.9, 215.4, 220.4, 225.9, 231.5, 237.0, 242.5], 317.7, 1850, 1792, 9),
    ("run6:clean:4", False,    # no mark at the end
     "Sounds good.",
     "Sounds good",
     [166.5, 204.6], 256.5, 1845, 1792, 3),
    ("run6:clean:5", False,    # no mark at the end
     "Yes, let's do that.",
     "Yes, let's do that",
     [168.5, 207.0], 259.5, 1849, 1792, 7),
    ("run6:clean:7", True,
     "Um, I think we should wait.",
     "I think we should wait.",
     [171.3, 210.3], 262.4, 1850, 1792, 7),
    ("run6:clean:8", False,    # a correction carried out
     "Let's meet at 3, no, at 4.",
     "Let's meet at 4.",
     [173.3, 212.4], 264.5, 1855, 1792, 8),
    ("run6:clean:9", True,
     "Open the settings page and check the log.",
     "Open the settings page and check the log.",
     [173.2, 211.2, 216.1, 221.0, 225.9, 230.7, 235.6, 240.5, 251.0], 295.6, 1851, 1792, 10),
    ("pacer0:1", True,
     "call me when you land",
     "Call me when you land.",
     [168.4, 210.3], 262.1, 1847, 1792, 7),
    ("pacer0:4", True,
     "I have not heard back from them yet so I will write again tomorrow morning",
     "I have not heard back from them yet, so I will write again tomorrow morning.",
     [195.0, 296.4, 332.3], 411.6, 1857, 1792, 18),
    ("pacer0:5", True,
     "the main problem with the current setup is that every change has to go through three people before it is merged which slows everything down and makes small fixes take days instead of hours",
     "The main problem with the current setup is that every change has to go through three people before it is merged, which slows everything down and makes small fixes take days instead of hours.",
     [191.9, 235.7, 265.7, 301.1, 332.1, 363.4], 880.2, 1876, 1792, 37),
    ("pacer0:6", True,
     "um so what I would suggest is that we we keep the old system running until the end of the quarter and move the first two teams over in January when things are a bit quieter and people have time to learn it",
     "So what I would suggest is that we keep the old system running until the end of the quarter and move the first two teams over in January when things are a bit quieter and people have time to learn it.",
     [232.1, 271.7, 304.1, 332.9, 361.4, 389.3, 424.6], 518.8, 1885, 1792, 43),
]

HAND = [                                                # said, the whole answer: more pairs for the prefix check
    ("sure i will send it tomorrow", "Sure. I will send it tomorrow."),
    ("send it tomorrow or the day after tomorrow", "Send it tomorrow. Or the day after tomorrow."),
    ("we ship it tomorrow not tomorrow morning but tomorrow", "We ship it tomorrow. Not tomorrow morning, but tomorrow."),
    ("he said see you tomorrow", 'He said, "See you tomorrow."'),
    ("call me tomorrow thanks tomorrow", "Call me tomorrow. Thanks, tomorrow."),
    ("do it today do not do it today", "Do it today. Do not do it today."),
    ("um the meeting is at 5 pm on friday uh at 5 pm", "The meeting is at 5 p.m. on Friday. At 5 p.m."),
    ("the rate is 3.5 percent or 3.5", "The rate is 3.5 percent. Or 3.5."),
    ("is it done yes it is done", "Is it done? Yes, it is done."),
]


# ---------------------------------------------------------------------------------------------- the rule by itself

RULE = [                                                # said, the answer as far as it has arrived, whole?
    ("see you tomorrow", "See you tomorrow.", True),
    ("see you tomorrow", "See you tomorrow. \n", True),
    ("see you tomorrow", "See you tomorrow", False),                        # no mark at the end
    ("see you tomorrow", "See you", False),
    ("can you send me the file", "Can you send me the file?", True),
    ("that is great", "That is great!", True),
    ("sure i will send it tomorrow", "Sure.", False),                       # a mark in the middle of the answer
    ("sure i will send it tomorrow", "Sure. I will send it tomorrow.", True),
    ("send it tomorrow or the day after tomorrow", "Send it tomorrow.", False),     # the last word, but too few words
    ("send it tomorrow or the day after tomorrow", "Send it tomorrow. Or the day after tomorrow.", True),
    ("let's meet at four", "Let's meet at 4.", False),                      # the last word is written differently
    ("let's meet at 3 no at 4", "Let's meet at 4.", False),                 # a correction carried out: too few words
    ("um I think we should wait", "I think we should wait.", True),         # a sound taken out
    ("I think the the best one is here", "I think the best one is here.", True),    # a word said twice
    ("it was fine fine", "It was fine.", False),                            # … but the last word said twice may be meant:
    ("it was fine fine", "It was fine. Fine.", True),                       #   its first time is not taken for the end
    ("go go go", "Go! Go!", False),
    ("I don't know...", "I don't know.", False),                            # what was said ends in several marks: so may the answer
    ("I don't know...", "I don't know...", False),
    ("wait, what?!", "Wait, what?", False),
    ("the the plan is fine fine", "The plan is fine.", False),
    ("so I think we should wait", "I think we should wait.", False),        # "so" is a word, not a sound
    ("see you tomorrow um", "See you tomorrow.", False),                    # what was said ends on a sound
    ("he said see you tomorrow", 'He said, "See you tomorrow.', False),     # a quote still open
    ("he said see you tomorrow", 'He said, "See you tomorrow."', True),
    ("he said see you tomorrow", "He said, \u201cSee you tomorrow.", False),
    ("he said see you tomorrow", "He said, \u201cSee you tomorrow.\u201d", True),
    ("call me after lunch", "Call me (after lunch.", False),                # a bracket still open
    ("call me after lunch", "Call me (after lunch).", True),
    ("the meeting is at 5 pm", "The meeting is at 5 p.", False),            # a full stop inside the last word
    ("the meeting is at 5 pm", "The meeting is at 5 p.m.", True),
    ("it costs 3.5", "It costs 3.", False),
    ("go to example.com", "Go to example.", False),
    ("see you tomorrow", "", False),
    ("", "See you tomorrow.", False),
    ("\u660e\u5929\u89c1", "\u660e\u5929\u89c1\u3002", False),             # no spaces between words: not recognised
]
wrong = [(said, sofar) for said, sofar, expected in RULE if qwen4.complete(said, sofar) is not expected]
check(f"the rule: {len(RULE)} answers judged whole or not, as expected", not wrong, str(wrong))

pairs = [(said, answer) for _, _, said, answer, *_ in RECORDED] + HAND
wrong = [(said, answer[:size]) for said, answer in pairs for size in range(1, len(answer))
         if qwen4.complete(said, answer[:size]) and answer[:size].rstrip() != answer.rstrip()]
check(f"the rule: no beginning of an answer is taken for the whole answer ({len(pairs)} answers, cut after every character)",
      not wrong, str(wrong[:3]))
check("the rule: every answer ending in a mark that keeps all the words is recognised when whole",
      all(qwen4.complete(said, answer) for said, answer in HAND))


# ---------------------------------------------------------------------------------------------- recorded streams

saved, taken = [], 0
for name, expected, said, answer, times, finish, prompt, kept, made in RECORDED:
    pieces = cut(answer, len(times))
    times = times[-len(pieces):]
    script = stream(pieces, times, finish, kept=kept, read=prompt - kept, made=made)
    result, took, records = ask(said, script, deadline=4.0)
    right = result["finish"] == "stop" and result["output"] == answer and len(records) == 1
    counts = result.get("prompt_tokens") == prompt and result.get("cached_tokens") == kept
    way = early(result, records) if expected else whole(result, records, script) and result["gen_tokens"] == made
    if expected:
        taken += 1
        saved.append(finish - took)
    check(f"recorded {name}: {len(said.split())} words, {'taken at its last word' if expected else 'read to the finish frame'}",
          right and counts and way, f"{result} took {took:.0f} ms, left {records[-1]['left']}, frames {records[-1]['frames']}")
check(f"recorded: {taken} of {len(RECORDED)} answers taken early, a median of {statistics.median(saved):.0f} ms before the finish frame "
      f"was due (least {min(saved):.0f}, most {max(saved):.0f})", statistics.median(saved) > 20)


# ---------------------------------------------------------------------------------------------- streams made by hand

SHORT = ["See", " you", " tomorrow", "."]

script = stream(SHORT, spaced(4), 465)
result, took, records = ask("see you tomorrow", script)
check("whole text, then a finish frame 400 ms late: the answer is taken at once",
      early(result, records) and result["output"] == "See you tomorrow." and took < 300, f"{result} {took:.0f} ms")
check("taken early: the request was the usual one, and the token counts of the prompt are known",
      records[-1]["body"]["stream"] is True and records[-1]["session"] == "hark-clean"
      and result["prompt_tokens"] == 1847 and result["cached_tokens"] == 1792 and result["first_ms"] is not None, str(result))
engine.EARLY = ()
late, took_late, records_late = ask("see you tomorrow", script)
engine.EARLY = Quiet.EARLY
check("the same stream with the early end switched off: read to the finish frame, as before",
      whole(late, records_late, script) and late["output"] == "See you tomorrow." and took_late >= 460, f"{late} {took_late:.0f} ms")
check("taken early: the result has the same fields as a normal one", set(result) == set(late) and result["finish"] == late["finish"] == "stop")

times = [20, 35, 235, 250, 265, 280, 295, 310]
result, took, records = ask("sure i will send it tomorrow", stream(["Sure", ".", " I", " will", " send", " it", " tomorrow", "."], times, 710))
check('"Sure." and a pause, then the rest: not taken at the first mark',
      result["finish"] == "stop" and result["output"] == "Sure. I will send it tomorrow." and took >= 305, f"{result} {took:.0f} ms")

times = [20, 35, 50, 65, 265, 280, 295, 310, 325, 340]
pieces = ["Send", " it", " tomorrow", ".", " Or", " the", " day", " after", " tomorrow", "."]
result, took, records = ask("send it tomorrow or the day after tomorrow", stream(pieces, times, 740))
check("the last word and a mark in the middle of the answer, and a pause: not taken there",
      result["finish"] == "stop" and result["output"] == "Send it tomorrow. Or the day after tomorrow." and took >= 335, f"{result} {took:.0f} ms")

script = stream(["Let", "'s", " meet", " at", " 4", "."], spaced(6), 245)
result, took, records = ask("let's meet at four", script)
check("the last word differs (four, 4): read to the finish frame",
      whole(result, records, script) and result["output"] == "Let's meet at 4." and took >= 240, f"{result} {took:.0f} ms")

script = stream(["Sounds", " good"], spaced(2), 185)
result, took, records = ask("sounds good", script)
check("no mark at the end: read to the finish frame", whole(result, records, script) and result["output"] == "Sounds good" and took >= 180,
      f"{result} {took:.0f} ms")

script = stream(SHORT, spaced(4), 215, note=False)
result, took, records = ask("see you tomorrow", script)
check("no progress note from the server (the prompt's token counts unknown): read to the finish frame",
      whole(result, records, script) and result["output"] == "See you tomorrow." and result["cached_tokens"] == 1792, f"{result} {took:.0f} ms")

times = spaced(8) + [325]
pieces = ["He", " said", ",", ' "', "See", " you", " tomorrow", ".", '"']
result, took, records = ask("he said see you tomorrow", stream(pieces, times, 725))
check("a closing quote that comes late: waited for", result["finish"] == "stop" and result["output"] == 'He said, "See you tomorrow."' and took >= 320,
      f"{result} {took:.0f} ms")

script = stream(SHORT, spaced(4), 215)
result, took, records = ask("see you tomorrow", script, job="command")
check("a command (its answer is not the request's text): read to the finish frame",
      whole(result, records, script) and records[-1]["session"] == "hark-command" and took >= 210, f"{result} {took:.0f} ms")

result, took, records = ask("see you tomorrow", stream(SHORT, spaced(4), 465, kept=0, read=1847))
check("taken early when the server had let go of the prompt: the prompt is still marked to be evaluated again",
      early(result, records) and "clean" in engine.fresh and result["cached_tokens"] == 0, f"{result} fresh {engine.fresh}")
engine.fresh.clear()
result, took, records = ask("see you tomorrow", stream(SHORT, spaced(4), 465))
check("taken early with the prompt kept: nothing is marked", early(result, records) and not engine.fresh)

script = stream(["See", " you"], spaced(2), 65, reason="length")
result, took, records = ask("see you tomorrow", script)
check("an answer cut by the token limit is still reported as cut", result["finish"] == "length" and result["output"] == "See you", str(result))


# ---------------------------------------------------------------------------------------------- the request after

NEXT = ["Call", " me", " when", " you", " land", "."]
for refusal, how in (("stream", "inside a stream"), (409, "with 409")):
    fake.refusal = refusal
    first, _, records_first = ask("see you tomorrow", stream(SHORT, spaced(4), 465, linger=0.12), settle=False)
    result, took, records = ask("call me when you land", stream(NEXT, spaced(6), 500), deadline=0.975)
    check(f"a request right after an early end, the server still busy for 120 ms and refusing {how}: it waits its turn and is answered",
          early(first, records_first) and result["finish"] == "stop" and result["output"] == "Call me when you land."
          and any(record["busy"] for record in records) and not records[-1]["busy"] and took < 450,
          f"{result} {took:.0f} ms, refused {sum(record['busy'] for record in records)} times")
fake.refusal = "stream"

result, took, records = ask("call me when you land", stream(NEXT, spaced(6), 500))
check("a request after an early end that the server is done with: answered at once, never refused",
      early(result, records) and len(records) == 1 and took < 250, f"{took:.0f} ms, {len(records)} requests")

first, _, records_first = ask("see you tomorrow", stream(SHORT, spaced(4), 465, linger=1.0), settle=False)
result, took, records = ask("call me when you land", stream(NEXT, spaced(6), 500), deadline=0.4)
check("the server busy with the old turn for longer than the next request may take: that one ends as 'deadline', in time",
      result["finish"] == "deadline" and 350 <= took < 600 and all(record["busy"] for record in records), f"{result} {took:.0f} ms")
records_first[-1]["over"].wait(5)
result, took, records = ask("call me when you land", stream(NEXT, spaced(6), 500))
check("and the one after that is answered", early(result, records) and result["output"] == "Call me when you land.", str(result))


# ---------------------------------------------------------------------------------------------- a server that goes away

result, took, records = ask("see you tomorrow", stream(["See", " you"], spaced(2), cut=60))
check("the server closes the connection in the middle of an answer: an error, not an answer", result["finish"] == "error", str(result))
result, took, records = ask("see you tomorrow", stream(SHORT, spaced(4), 215))
check("the request after that is answered", result["finish"] == "stop" and result["output"] == "See you tomorrow.", str(result))
result, took, records = ask("see you tomorrow", stream(SHORT, spaced(4), cut=120))
check("the server closes the connection after the whole text: the text had been taken already",
      result["finish"] == "stop" and result["output"] == "See you tomorrow." and took < 115, f"{result} {took:.0f} ms")

result, took, records = ask("see you tomorrow", stream(["See"], [20], 3000, linger=0.1), deadline=0.3, settle=False)
check("a stream that stalls: 'deadline', as before", result["finish"] == "deadline" and 280 <= took < 450, f"{result} {took:.0f} ms")
result, took, records = ask("see you tomorrow", stream(SHORT, spaced(4), 215), deadline=0.9)
check("the request after a deadline is answered", result["finish"] == "stop" and result["output"] == "See you tomorrow.", str(result))


# ---------------------------------------------------------------------------------------------- the guard afterwards

# polish.py runs guard2 on the text whichever way the answer ended. What it would do with an answer cut short:
import guard2

def shortened(answer, words):
    return " ".join(answer.split()[:-words]).rstrip(",") + "."

long_ones = [(said, answer) for _, _, said, answer, *_ in RECORDED if len(answer.split()) >= 10]
passed = [answer for said, answer in long_ones if guard2.check(said, shortened(answer, len(answer.split()) // 2))[0]]
check(f"guard2 sets aside each of the {len(long_ones)} recorded answers of ten words or more when its second half is missing", not passed, str(passed))
unseen = [answer for said, answer in long_ones if guard2.check(said, shortened(answer, 1))[0]]
check("what guard2 does not see, the rule does not take: the same answers with the last word missing",
      not any(qwen4.complete(said, shortened(answer, 1)) for said, answer in long_ones))
known(f"guard2 by itself does not notice a missing last word ({len(unseen)} of {len(long_ones)} recorded answers) or a short missing last "
      "sentence: only the rule in qwen4.complete stands against those", not unseen)
said, answer = "is paris the capital of france", "Yes, Paris is the capital of France."
check("an answer to the dictation instead of its clean-up may be taken early, and guard2 sets it aside as before",
      qwen4.complete(said, answer) and not guard2.check(said, answer)[0])
check('a last word said twice: "It was fine." is not taken for the whole of "It was fine. Fine." (guard2 would let the loss pass)',
      not qwen4.complete("it was fine fine", "It was fine.") and qwen4.complete("it was fine fine", "It was fine. Fine.")
      and guard2.check("it was fine fine", "It was fine.")[0])


# ---------------------------------------------------------------------------------------------- the number in the pid file

# The pid file outlives its server, so by the time a Hark process reads it the number can belong to anything. All of
# this is the test's own: the files are in the scratch folder (in a folder with a space in its name, as the real one
# has), nothing listens on the port, and every process is one that the test starts. While these checks run, each
# signal is noted in `sent`, and is sent on only to a process that the test started to stand in for a server.

kill, sent, mine = os.kill, [], set()
def watched(pid, number):
    if number:
        sent.append((pid, number))
        if pid not in mine:
            return
    return kill(pid, number)
os.kill = watched

with socket.socket() as spare:
    spare.bind(("127.0.0.1", 0))
    quiet = spare.getsockname()[1]                      # a port where nothing listens

def found(name):
    """A Server as a Hark process has it that did not start the server itself, its files in a folder of that name."""
    server = qwen4.Server(SCRATCH / "pack")
    server.start, server.port = never, quiet
    (SCRATCH / name).mkdir()
    server.key_file, server.owners_file, server.pid_file = SCRATCH / name / "key", SCRATCH / name / "owners", SCRATCH / name / "server.pid"
    return server

def sleeper(*arguments):
    """A process that does nothing, with these words at the end of its command line."""
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", *arguments])

def left(server, pid):
    server.pid_file.write_text(f"{pid}\n")

def end(process):
    """Ends a process of the test's own, past the watch on signals."""
    kill(process.pid, signal.SIGKILL)
    process.wait()

server = found("Application Support")
bystander = subprocess.Popen(["/bin/sleep", "120"])     # stands for whatever process has the old number by now
check("ps: the command line of a process, and nothing for a number that no process has",
      qwen4.command(bystander.pid) == "/bin/sleep 120" and qwen4.command(99999999) == "")
odd = sleeper("--key-file", "/J\u00f6rg M\u00fcller/\u65e5\u672c/key")
check("ps: a path with a space and letters beyond ASCII is printed as it is", "--key-file /J\u00f6rg M\u00fcller/\u65e5\u672c/key" in qwen4.command(odd.pid),
      qwen4.command(odd.pid))
end(odd)

left(server, bystander.pid)
check("the pid file names a process that is not the server: no server is running, and the file is removed",
      not server.running() and not server.pid_file.exists())
left(server, bystander.pid)
check("… the state is 'down' (it was 'loading', for five minutes)", server.state() == "down" and not server.pid_file.exists())
left(server, bystander.pid)
server.stop()
check("… and stop() sends that process nothing", not sent and bystander.poll() is None, str(sent))

rows = subprocess.run(["/bin/ps", "-axo", "uid=,pid="], capture_output=True, text=True).stdout.split()
others = [int(pid) for uid, pid in zip(rows[::2], rows[1::2]) if int(uid) != os.getuid() and int(pid) > 1]
left(server, others[0])
check("the pid file names a process of another user: no server is running, the state is 'down', and the file is removed",
      not server.running() and not server.pid_file.exists() and server.state() == "down")
left(server, others[0])
server.stop()
check("… and stop() sends it nothing either", not sent, str(sent))

elsewhere = sleeper("--model", "pack", "--api-key-file", str(SCRATCH / "another Hark" / "key"))
left(server, elsewhere.pid)
check("the pid file names a model server with another key file: not this Hark's server", not server.running() and not server.pid_file.exists())
end(elsewhere)

for stage, arguments in (("as qwen4_server.py is started", ["qwen4_server.py", "--pack", "pack", "--port", str(quiet), "--key-file", str(server.key_file), "--state", "home"]),
                         ("as MTPLX's server runs", ["-m", "mtplx.server.openai", "--model", "pack", "--api-key-file", str(server.key_file), "--temperature", "1.0"])):
    standin = sleeper(*arguments)
    mine.add(standin.pid)
    left(server, standin.pid)
    up = server.running() and server.state() == "loading" and server.pid_file.exists()
    threading.Thread(target=standin.wait, daemon=True).start()    # its parent takes note of its end, as the Hark process that started a server does
    start = time.monotonic()
    server.stop()
    check(f"a server that another Hark process started, {stage}, its key file in a folder with a space: found, and ended by stop()",
          up and standin.wait(5) == -signal.SIGTERM and sent == [(standin.pid, signal.SIGTERM)] and time.monotonic() - start < 3, f"up {up}, sent {sent}")
    del sent[:]

ask_ps, asked = qwen4.command, []
def noted(pid):
    asked.append(pid)
    return ask_ps(pid)
qwen4.command = noted
own = found("own")
own.process = started = sleeper()                       # nothing in its command line says that it is a server
mine.add(started.pid)
up = own.running() and own.state() == "loading"
own.stop()
check("a server that this process started itself: running, and ended by stop(), as before; ps is not asked",
      up and started.returncode == -signal.SIGTERM and own.process is None and sent == [(started.pid, signal.SIGTERM)] and not asked, f"up {up}, sent {sent}, asked {asked}")
del sent[:]

def silent(pid):
    return ""
qwen4.command = silent
left(server, bystander.pid)
up = server.running() and server.state() == "loading" and server.pid_file.exists()
server.stop()
check("ps cannot be asked: the number counts as the server's, as before (no second server beside a real one), the file stays, and stop() sends nothing",
      up and not sent and bystander.poll() is None, f"up {up}, sent {sent}")

def meanwhile(pid):
    line = ask_ps(pid)
    left(server, os.getpid())                           # another Hark process starts a server just then, and writes its number
    return line
qwen4.command = meanwhile
left(server, bystander.pid)
check("the file is removed only while it still holds the number that was looked at",
      not server.running() and server.pid_file.read_text().split() == [str(os.getpid())])
qwen4.command = ask_ps

# The keeper, as it runs in Hark, with half a second of patience instead of five minutes. Its start() is replaced:
# it notes the call and starts nothing.
class Hasty(qwen4.Engine):
    PATIENCE = 0.5

starts = []
def refused(self):
    starts.append(time.monotonic())
    raise RuntimeError("a test starts no model server")

start_server, qwen4.Server.start, qwen4.PORT = qwen4.Server.start, refused, quiet
for whose, pid in (("another process of this user", bystander.pid), ("a process of another user", others[0])):
    (qwen4.STATE / "server.pid").write_text(f"{pid}\n")
    del starts[:]
    lines, began = [], time.monotonic()
    keeper = Hasty(SCRATCH / "pack", log=lines.append)
    time.sleep(2.0)
    keeper.close()
    keeper.minder.join(8)
    check(f"the keeper, the number of {whose} in the pid file: it goes on to start a server at once, the file is gone, and that process is sent nothing",
          bool(starts) and starts[0] - began < 1.0 and not (qwen4.STATE / "server.pid").exists() and not sent
          and not any("starting over" in line for line in lines) and not keeper.minder.is_alive(), f"starts {len(starts)}, sent {sent}, log {lines}")
    del sent[:]
qwen4.Server.start, qwen4.PORT = start_server, fake.server_address[1]
check("the process that stood for another one is still running at the end", bystander.poll() is None)
end(bystander)
os.kill = kill

engine.close()
fake.shutdown()
shutil.rmtree(SCRATCH, ignore_errors=True)
print("ALL PASS" if not failures else f"{len(failures)} FAILED: {failures}")
