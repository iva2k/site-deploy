"""Operator-driven site setup. Authentication and key material live only on tmpfs."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from . import agents, resource
from .checks import SHARED, check, conf_current, deployed, privileged, request
from .sites import Domain, Inventory


def terminal():
    if not sys.stdin.isatty() or os.getenv("SITE_HOSTING_BATCH"):
        raise ValueError("a terminal is required for this step")


def confirm(question):
    terminal()
    if input(question + " [y/N] ").lower() not in ("y", "yes"):
        raise ValueError("declined")


def root_command():
    prefix = privileged()
    if prefix is None:
        terminal()
        subprocess.run(["sudo", "-v"], check=True)
        prefix = privileged()
    if prefix is None:
        raise ValueError("sudo is required")
    return prefix


def apply(inventory, names, shared=False):
    command = [*root_command(), str(resource("scripts/site-apply-conf.sh"))]
    if shared:
        if names:
            raise ValueError("--shared takes no domain")
        terminal()
        subprocess.run([*command, "--shared"], check=True)
        return 0
    for domain in inventory.selected(names):
        if not domain.site:
            continue
        if not names:
            try:
                deployed(domain, domain.name + ".conf", root_command())
                if conf_current(domain, root_command()):
                    continue
            except FileNotFoundError:
                if not domain.site.get("conf_command"):
                    print(f"{domain.name}: no conf deployed yet")
                    continue
        if domain.site.get("conf_command"):
            print(domain.site["conf_command"])
        else:
            terminal()
            subprocess.run([*command, domain.name], check=True)
    return 0


def select(inventory, name):
    if name:
        domain = inventory.primary(name)
        if not domain.site:
            raise ValueError(f"{name} has no site definition")
        return domain
    candidates = [
        d
        for d in inventory.selected([])
        if d.site and not (Path("/etc/apache2/sites-enabled") / (d.name + ".conf")).exists()
    ]
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    terminal()
    choice = input("Choose a site (" + ", ".join(d.name for d in candidates) + "): ")
    for d in candidates:
        if choice == d.name:
            return d
    raise ValueError("unknown selection")


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def output(*args):
    return run(*args, stdout=subprocess.PIPE, text=True).stdout.strip()


def runtime():
    path = Path(os.environ.get("XDG_RUNTIME_DIR", "/nonexistent"))
    if (
        not path.is_absolute()
        or not path.is_dir()
        or not hasattr(os, "getuid")
        or path.stat().st_uid != os.getuid()
        or output("findmnt", "-no", "FSTYPE", "-T", path) != "tmpfs"
    ):
        raise ValueError("XDG_RUNTIME_DIR must be your own directory on tmpfs")
    return path


def plan(inventory: Inventory, d: Domain):
    repo = d.site["repo"]
    print(f"{repo} ({d.site['path']}) -> https://{d.canonical}/ via {inventory.server['host']}")
    if (
        not shutil.which("gh")
        or subprocess.run(["gh", "variable", "--help"], stdout=subprocess.DEVNULL).returncode
    ):
        raise ValueError("install a recent gh with variable support from GitHub's apt repository")
    runtime()
    for setting in ("user.name", "user.email"):
        if subprocess.run(["git", "config", "--get", setting], stdout=subprocess.DEVNULL).returncode:
            raise ValueError("set git config --global " + setting)
    probe = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-T", "git@github.com"],
        capture_output=True,
        text=True,
    )
    if "successfully authenticated" not in probe.stderr:
        raise ValueError("verify GitHub's host key and configure a push key: ssh -T git@github.com")
    print(probe.stderr.strip())
    for module in ("headers", "deflate", "remoteip"):
        if not Path("/etc/apache2/mods-enabled", module + ".load").exists():
            raise ValueError("sudo a2enmod headers deflate remoteip")
    if not SHARED.is_file():
        raise ValueError("install the shared Apache settings: site-hosting apply-conf --shared")
    addresses = set(output("hostname", "-I").split()) | {"127.0.0.1", "::1"}
    for member in inventory.group(d):
        for name in member.names:
            ips = {a[4][0] for a in socket.getaddrinfo(name, 443, type=socket.SOCK_STREAM)}
            if not ips or not ips.issubset(addresses):
                # A public address may be forwarded through a NAT gateway.
                if not ips.issubset({a[4][0] for a in socket.getaddrinfo(inventory.server["host"], 22)}):
                    raise ValueError(f"check DNS for {name}: expected this server")
            request(name)
    print(
        "Verify repository creation or push rights for",
        repo,
        "at sign-in. Then set production secrets, deploy, review Apache and check HTTPS.",
    )


@contextmanager
def session():
    if any(
        os.getenv(k)
        for k in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GH_HOST")
    ):
        raise ValueError("unset GitHub token and host overrides before setup")
    if subprocess.run(["gh", "auth", "status", "--hostname", "github.com"], capture_output=True).returncode == 0:
        raise ValueError("refusing an existing gh login")
    with tempfile.TemporaryDirectory(dir=runtime()) as auth:
        env = dict(os.environ, GH_CONFIG_DIR=auth, GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1")
        # Device login is the only interactive gh invocation. Never request a token in output.
        run(
            "gh",
            "auth",
            "login",
            "--hostname",
            "github.com",
            "--web",
            "--git-protocol",
            "ssh",
            "--skip-ssh-key",
            "--insecure-storage",
            env=env,
        )

        def gh(*args, data=None, optional=False):
            proc = subprocess.run(["gh", *args], input=data, capture_output=True, env=env)
            if proc.returncode:
                if optional and b"HTTP 404" in proc.stderr:
                    return None
                raise ValueError("gh " + " ".join(args[:2]) + " failed. Check repository access and permissions.")
            return proc.stdout.decode().strip()

        yield gh


def starter(inventory, d, folder, notes):
    args = [
        sys.executable,
        resource("examples/starter/new-site.py"),
        folder,
        "--domain",
        d.name,
        "--name",
        d.site["name"],
        "--site-root",
        d.site["path"],
        "--canonical",
        d.site["canonical"],
        "--no-launch-tasks",
    ]
    for item in inventory.group(d):
        if item != d:
            args.extend(["--alias", item.name])
        if not item.www:
            args.extend(["--no-www", item.name])
    run(*args)
    if notes:
        agents.update(folder / d.site["path"], notes)
    run("git", "init", "-q", "-b", "main", folder)
    run("git", "-C", folder, "add", ".")
    run("git", "-C", folder, "commit", "-qm", "Launch " + d.name)
    confirm("Publish these files to " + d.site["repo"] + "?")


def runs(gh, repo, workflow, sha):
    # GitHub answers 404 until it has registered a new repository's workflow.
    return json.loads(
        gh(
            "run",
            "list",
            "-R",
            repo,
            "-w",
            workflow,
            "--branch",
            "main",
            "--commit",
            sha,
            "--json",
            "databaseId,headSha,conclusion,event",
            "--limit",
            "50",
            optional=True,
        )
        or "[]"
    )


def dispatch(gh, repo, workflow, sha, push=None):
    previous = {r["databaseId"] for r in runs(gh, repo, workflow, sha)} if not push else set()
    if push:
        run("git", "-C", push, "push", f"git@github.com:{repo}.git", "main")
    else:
        gh("workflow", "run", workflow, "-R", repo, "--ref", "main")
    for _ in range(60):
        for item in runs(gh, repo, workflow, sha):
            if (
                item["headSha"] == sha
                and item["databaseId"] not in previous
                and item["event"] == ("push" if push else "workflow_dispatch")
            ):
                gh("run", "watch", str(item["databaseId"]), "-R", repo, "--exit-status")
                return
        time.sleep(3)
    raise ValueError(f"no new {workflow} run for {sha}")


def rotate(gh, inventory, d, folder, sha, push):
    repo = d.site["repo"]
    host = inventory.server["host"]
    keys = []
    for file in sorted(Path("/etc/ssh").glob("ssh_host_*_key.pub")):
        kind, blob, *_ = file.read_text().split()
        keys.append(f"{host} {kind} {blob}")
    if not keys:
        raise ValueError("missing server SSH host keys")
    command = [*root_command(), resource("scripts/site-setup.sh"), d.name, "--ssh-host", host]
    key = folder / "deploy"
    run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key)
    public = key.with_suffix(".pub")
    run(*command, "--public-key", public, stdout=subprocess.DEVNULL)
    try:
        for name, value in (
            ("SSH_HOST", host),
            ("SSH_USER", "deploy-" + d.name.replace(".", "-")),
            ("SSH_KNOWN_HOSTS", "\n".join(keys)),
            ("SSH_KEY", key.read_text()),
        ):
            gh("secret", "set", name, "-R", repo, "--env", "production", data=value.encode())
    finally:
        key.unlink(missing_ok=True)
    dispatch(gh, repo, "deploy.yml", sha, push)
    run(*command, "--only-key", public, stdout=subprocess.DEVNULL)


def setup(gh, inventory, d, options, folder):
    repo = d.site["repo"]
    api = "repos/" + repo
    raw = gh("api", api, optional=True)
    existing = json.loads(raw) if raw else None
    if existing and not existing["permissions"]["push"]:
        raise ValueError("no push rights for " + repo)
    if options.server_notes and (options.public or (existing and not existing["private"])):
        raise ValueError("server notes require a private repository")
    rotate_only = options.command == "new-key"
    if not existing:
        if rotate_only:
            raise ValueError("repository missing")
        owner = repo.split("/")[0]
        if gh("api", "user", "--jq", ".login").lower() != owner.lower():
            org = json.loads(gh("api", "orgs/" + owner))
            if not org.get("members_can_create_repositories"):
                raise ValueError("verify repository creation rights for " + owner)
    branches = json.loads(gh("api", api + "/branches")) if existing else []
    push = None
    if not branches:
        if rotate_only:
            raise ValueError("cannot rotate an empty repository")
        push = folder / "site"
        starter(inventory, d, push, options.server_notes)
        sha = output("git", "-C", push, "rev-parse", "HEAD")
        if not existing:
            gh("repo", "create", repo, "--public" if options.public else "--private")
        if options.server_notes and not json.loads(gh("api", api))["private"]:
            raise ValueError("refusing to publish server notes")
    else:
        sha = gh("api", api + "/commits/main", "--jq", ".sha")
        # Refuse to give production secrets to an unrelated repository.
        for path in (".github/workflows/deploy.yml", str(Path(d.site["path"]) / "html/index.html")):
            gh("api", api + "/contents/" + path + "?ref=main", "--jq", ".sha")
    environment = api + "/environments/production"
    if gh("api", environment, optional=True) is None:
        gh("api", "-X", "PUT", environment)
    successful = not push and any(r["conclusion"] == "success" for r in runs(gh, repo, "deploy.yml", sha))
    if (
        rotate_only
        or push
        or not successful
        and not json.loads(
            gh(
                "run",
                "list",
                "-R",
                repo,
                "-w",
                "deploy.yml",
                "--branch",
                "main",
                "--status",
                "success",
                "--limit",
                "1",
                "--json",
                "databaseId",
            )
        )
    ):
        rotate(gh, inventory, d, folder, sha, push)
    elif not successful:
        dispatch(gh, repo, "deploy.yml", sha)
    if rotate_only:
        return 0
    apply(inventory, [d.name])
    if d.site.get("conf_command"):
        print("Run the command above before checking the site.")
        return 2
    gh("variable", "set", "LIVE_CHECK", "-R", repo, "--body", "on")
    dispatch(gh, repo, "check-site.yml", sha)
    return check(inventory, [d.name])


def execute(inventory, options):
    d = select(inventory, options.domain)
    if not d:
        print("No pending sites")
        return 0
    if options.server_notes and options.public:
        raise ValueError("server notes require a private repository")
    if options.command != "plan":
        terminal()
    if options.command != "new-key":
        plan(inventory, d)
    if options.command == "plan":
        return 0
    confirm(f"{options.command} {d.name} using {d.site['repo']}?")
    with session() as gh, tempfile.TemporaryDirectory(dir=runtime()) as tmp:
        return setup(gh, inventory, d, options, Path(tmp))
