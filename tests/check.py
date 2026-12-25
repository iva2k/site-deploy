"""Check the live action's annotations, timings and summaries with real curl and timeout fixtures."""

import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ACTION = HERE.parent / ".github/actions/check-site"
URL = "https://www.example.test/"
CONNECTED = "Connection or TLS handshake timed out"
SUCCESS = "HTTP 200, body matches the commit."


def run_check(reason, url=URL, file="html/index.html", timeout=None, **overrides):
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    with TemporaryDirectory() as temp:
        delays = Path(temp, "delays")
        summary = Path(temp, "summary")
        path = f"{HERE}/bin:{os.environ['PATH']}"
        if timeout:
            path = f"{HERE}/fail:" + path
        env = dict(
            os.environ,
            URL=url,
            FILE=file,
            GITHUB_EVENT_NAME="workflow_run",
            PATH=path,
            TIMEOUT=timeout or "",
            DELAYS=str(delays),
            GITHUB_STEP_SUMMARY=str(summary),
            **overrides,
        )
        subprocess.run(["bash", ACTION / "validate.sh"], env=env, check=True)
        result = subprocess.run(
            ["bash", ACTION / "check.sh"], env=env, capture_output=True, text=True, timeout=40
        )
        if timeout == "retry":
            attempts = [reason, SUCCESS]
        else:
            attempts = [reason] * (1 if reason == SUCCESS else 5)
        failed = attempts[-1] != SUCCESS
        error = f"::error::Live check failed after 5 attempts. {reason}\n" if failed else ""
        expected = [
            "## Check live site",
            "",
            f"URL `{url}`  ",
            f"File `{file}`  ",
            f"Commit `{commit}`",
            "",
            "The deploy succeeded. Nothing was rolled back.",
            "",
            *(f"{i}. {line}" for i, line in enumerate(attempts, 1)),
        ]
        if (
            result.returncode != int(failed)
            or result.stdout != error
            or result.stderr
            or summary.read_text().splitlines() != expected
            or (delays.read_text() if delays.exists() else "") != "10\n" * (len(attempts) - 1)
        ):
            raise AssertionError((url, reason, result, summary.read_text()))
        print(f"Passed {url} in {len(attempts)} attempt(s), first result was {reason}", flush=True)


def stalled():
    # The kernel accepts all five connections into the backlog. Nobody answers TLS.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(10)
        port = listener.getsockname()[1]
        run_check(CONNECTED, f"https://127.0.0.1:{port}/", file=sys.argv[2], NO_PROXY="*")


if __name__ == "__main__":
    if sys.argv[1:2] == ["stall"]:
        stalled()
    else:
        sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        run_check(SUCCESS)
        run_check(f"HTTP 200, content differs from html/404.html at {sha}", file="html/404.html")
        run_check("Unexpected HTTP status 404", URL + "missing")
        run_check("Unexpected redirect (HTTP 301)", "https://example.test/")
        run_check("DNS lookup failed", "https://unknown.invalid/")
        run_check("TLS certificate check failed", CURL_CA_BUNDLE="/etc/ssl/certs/ca-certificates.crt")
        run_check("DNS lookup timed out", timeout="dns")
        run_check(CONNECTED, timeout="connect")
        run_check("Connected, but the full response didn't arrive within 20 seconds", timeout="response")
        run_check("DNS lookup failed", timeout="retry")
