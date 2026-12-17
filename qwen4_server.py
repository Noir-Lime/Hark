"""Starts the Qwen 4 language model for Hark: MTPLX's local server, on this machine only.

    MTPLX_VENV/bin/python -I qwen4_server.py --pack DIR --port N --key-file FILE --state DIR --owners FILE
                                             [--memory 28G] [--context 16384] [--prewarm auto]

Powered by MTPLX (https://github.com/youssofal/mtplx).

MTPLX is other people's code with a great many features. Hark needs one of them: answer chat requests on
this machine. So this script sets MTPLX up for exactly that and then hands over to it:

  * everything that would go to the internet is switched off, and qwen4_guard.py (installed in the MTPLX
    environment, active in every one of its Python processes) refuses any network use but the loopback address;
  * MTPLX's state folder (~/.mtplx) is moved into Hark's own folder, so nothing appears in the home folder;
  * nothing about what was dictated is kept on disk (no session cache, no saved text, no request log);
  * the server ends by itself once no process named in the owners file is alive any more.

qwen4.py runs this; nobody needs to by hand.
"""
import argparse
import os
import secrets
import sys
import time


def note(text):
    print(f"[hark-qwen4 {time.strftime('%H:%M:%S')}] {text}", flush=True)


def main():
    parser = argparse.ArgumentParser(description="Qwen 4 for Hark, served by MTPLX on this machine only")
    parser.add_argument("--pack", required=True, help="folder with the model pack")
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--key-file", required=True, help="file with the key that requests must carry (made if missing)")
    parser.add_argument("--state", required=True, help="folder for MTPLX's own files")
    parser.add_argument("--owners", required=True, help="file of process ids; the server stops when none of them is alive")
    parser.add_argument("--grace", type=float, default=30.0, help="seconds without a living owner before the server stops")
    parser.add_argument("--memory", default="28G", help="the most memory MTPLX may plan with")
    parser.add_argument("--context", type=int, default=16384, help="longest prompt plus answer, in tokens")
    parser.add_argument("--prewarm", default="auto", help="how much of the n-gram table to read ahead: auto, all, off or GiB")
    options = parser.parse_args()

    if "hark_guard" not in sys.modules:
        sys.exit("hark_guard is not installed in this Python environment: refusing to start the model server (run: ./hark setup --full)")
    os.makedirs(options.state, exist_ok=True)
    if not os.path.exists(options.key_file):             # made here, so that MTPLX never prints it
        handle = os.open(options.key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(handle, "w") as file:
            file.write("hark-" + secrets.token_hex(24) + "\n")
    os.environ.update({
        "HOME": options.state,                      # MTPLX writes under ~/.mtplx: keep that inside Hark's folder
        "HARK_OWNERS": options.owners, "HARK_GRACE": str(options.grace),
        "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
        "MTPLX_OFFLINE": "1", "MTPLX_AUTO_FETCH_DRAFTER": "0",
        "MTPLX_FLIGHT_TEXT": "off",                 # never keep generated text on disk
        "MTPLX_FLIGHT_RECORDER": "off", "MTPLX_REQUEST_LOG_JSONL": "off",    # nor a record of each request
        "MTPLX_PLE_GPU": "0",                       # the n-gram table stays on the SSD
        "MTPLX_SESSION_BANK_IDLE_TTL_S": "0",       # the evaluated prompt stays in memory however long the pause
        "MTPLX_STREAM_PACER": "0",                  # the words of one round are sent together, not spread out for the eye
        "MTPLX_NO_COLOR": "1", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
    })
    os.environ.pop("HARK_GUARD", None)              # the guard cannot be switched off from outside
    note("Powered by MTPLX, https://github.com/youssofal/mtplx")
    from mtplx.cli import main as mtplx
    arguments = ["serve", "--model", options.pack, "--host", "127.0.0.1", "--port", str(options.port),
                 "--api-key-file", options.key_file, "--offline", "--yes",
                 "--ssd-session-cache", "off",        # prompts hold what the user dictated: never on disk
                 "--memory-limit", options.memory, "--context-window", str(options.context),
                 "--reasoning", "off", "--ngram-table", "ssd", "--ngram-prewarm", options.prewarm]
    note("mtplx " + " ".join(arguments))
    return mtplx(arguments)                         # replaces this process with the server itself


if __name__ == "__main__":
    sys.exit(main())
