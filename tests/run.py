"""Run the throwaway stack, or keep it between CI steps with up, test and down."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import uuid

HERE = Path(__file__).resolve().parent
RUNNER = os.environ.get("RUNNER_TEMP") if os.environ.get("GITHUB_ACTIONS") else None
STATE = Path(RUNNER or tempfile.gettempdir()) / "site-hosting-test"
SITE = "/var/www/example.test"


def compose(*args, build=False, capture=False):
    project = (STATE / "project").read_text()
    directory = HERE if build else STATE
    cmd = ["docker", "compose", "-p", project, "-f", str(directory / "compose.yaml")]
    if RUNNER:
        cmd.extend(["-f", str(directory / "runner.yaml")])
    result = subprocess.run([*cmd, *args], check=True, stdout=subprocess.PIPE if capture else None)
    if capture:
        return result.stdout.decode().strip()


def up():
    for name in ("run.py", "compose.yaml", "runner.yaml"):
        shutil.copyfile(HERE / name, STATE / name)
    (STATE / "project").write_text("site-hosting-" + uuid.uuid4().hex[:12])
    compose("build", "server", build=True)
    compose("up", "--no-build", "--wait", "--wait-timeout", "60")
    if RUNNER:
        runner_inputs()


def runner_inputs():
    # Only the runner publishes ports. Use the host keys from site-setup,
    # never a scan of whichever service answers on the forwarded port.
    ssh = compose("port", "server", "22", capture=True).split(":")[-1]
    https = compose("port", "server", "443", capture=True).split(":")[-1]

    def credential(name):
        return compose("exec", "-T", "client", "cat", "/credentials/" + name, capture=True)

    (STATE / "ca.pem").write_text(credential("ca.pem") + "\n")
    key = credential("key")
    for line in key.splitlines():
        print(f"::add-mask::{line}", flush=True)
    hosts = credential("known_hosts").replace("server ", f"[www.example.test]:{ssh} ")
    with open(os.environ["GITHUB_OUTPUT"], "a") as outputs:
        print(f"ssh={ssh}\nhttps={https}\nkey<<END\n{key}\nEND\nhosts<<END\n{hosts}\nEND", file=outputs)


def test():
    def server(*args):
        compose("exec", "-T", "server", *args)

    def client(phase):
        compose("exec", "-T", "client", "bash", "tests/client.sh", phase)

    client("first")
    with ThreadPoolExecutor() as pool:
        if RUNNER:
            stall = pool.submit(
                subprocess.run,
                ["python3", HERE / "check.py", "stall", "tests/site/html/index.html"],
                check=True,
            )
        else:
            stall = pool.submit(
                compose,
                "exec",
                "-T",
                "-w",
                "/site",
                "client",
                "python3",
                "/repo/tests/check.py",
                "stall",
                "html/index.html",
            )
        server("test", "-f", SITE + "/html/obsolete")
        server("test", "!", "-e", SITE + "/excluded")
        server("scripts/site-apply-conf.sh", "example.test", "--yes")
        client("second")
        server("test", "!", "-e", SITE + "/html/obsolete")
        server("test", "!", "-e", "/var/www/example.test-other")
        stall.result()
        server("bash", "tests/shared.sh")
        server("bash", "tests/commands.sh")
        client("remote")


def down():
    if not (STATE / "project").exists():
        # Interrupted before anything started. A leftover directory blocks the next up.
        shutil.rmtree(STATE, ignore_errors=True)
        return
    project = (STATE / "project").read_text()
    compose("down", "--volumes", "--timeout", "2")
    image = project + "-ubuntu"
    if (
        subprocess.run(
            ["docker", "image", "inspect", image], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        ).returncode
        == 0
    ):
        subprocess.run(["docker", "image", "rm", image], check=True)
    shutil.rmtree(STATE)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("all", "up", "test", "down"), nargs="?", default="all")
    operation = parser.parse_args().operation
    if operation == "down":
        down()
        return
    if operation != "test":
        STATE.mkdir(mode=0o700)
    try:
        if operation != "test":
            up()
        if operation != "up":
            test()
    except BaseException:
        try:
            if (STATE / "project").exists():
                compose("logs", "--tail", "40", "server", "traefik")
        finally:
            if (STATE / "project").exists():
                down()
            elif operation != "test":
                shutil.rmtree(STATE)
        raise
    if operation == "all":
        down()


if __name__ == "__main__":
    main()
