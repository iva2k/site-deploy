from __future__ import annotations

import argparse
import ctypes
import getpass
import os
import platform
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

# Common ssh options applied to master + every slave invocation.
# ConnectTimeout caps a stalled handshake at 30 s instead of the OS
# default (~130 s on Linux); short enough to reject ISP-level outages
# quickly, long enough to tolerate a slow link.
DEFAULT_SSH_OPTS: list[str] = [
    "-o",
    "StrictHostKeyChecking=accept-new",
    "-o",
    "ConnectTimeout=30",
]

# On Windows, MSYS2 / Cygwin AF_UNIX socket emulation makes slave-attach
# unreliable for exec sessions (`mux_client_request_session: read from
# master failed: Connection reset by peer`). The master itself works, and
# rsync's `-O proxy` stdio-tunnel mode also works, but `ssh -o ControlPath
# = host cmd` falls back to a fresh connection and re-prompts. Skipping
# the ControlPath on those slaves avoids the wasted "try then fall back"
# round trip without losing functionality.
WIN_DIRECT_SLAVE_UNRELIABLE = platform.system() == "Windows"


@dataclass
class SshTools:
    """Discovered local toolchain.

    ``sshpass`` may be None. ``ssh`` is chosen from PATH (or near
    ``rsync`` on Windows where MSYS2 / Cygwin / Git-Bash bundle their
    own ssh next to rsync - taking ssh from there avoids the broken
    Windows-native OpenSSH). ``sshpass`` is searched the same way;
    when present and password auth is needed, every ssh invocation is
    prefixed with ``sshpass -f <pwd_file>`` so the user is prompted
    for the password exactly once.
    """

    ssh: str
    sshpass: str | None


def to_msys_path(p: str) -> str:
    r"""Convert a Windows-style path to MSYS / Cygwin ``/c/...`` form.

    rsync and scp built for MSYS2 / Cygwin / Git-Bash on Windows treat
    the first ``:`` in a positional argument as the ``host:path``
    separator. So ``C:\Users\foo`` becomes ``host=C path=\Users\foo``,
    which rsync then rejects as "source and destination cannot both be
    remote" when the other arg is a real ``user@host:path`` remote.

    The MSYS canonical form ``/c/Users/foo`` has no ``:`` and is treated
    as a local path. This function converts a Windows-style path to
    that form; on non-Windows or for paths without a drive letter, it
    only normalizes backslashes to forward slashes (also safe for the
    MSYS toolchain, which prefers ``/`` separators).
    """
    if os.name != "nt":
        return p
    if len(p) >= 2 and p[1] == ":" and p[0].isalpha():
        drive = p[0].lower()
        rest = p[2:].replace("\\", "/")
        if not rest.startswith("/"):
            rest = "/" + rest
        return f"/{drive}{rest}"
    return p.replace("\\", "/")


def find_app(name: str, near_dir: Path | None) -> str | None:
    """Find an executable, preferring ``near_dir`` then PATH.

    Probes a specific directory first, falls back to PATH. Tries both bare
    names and the ``.exe`` variant for Windows.
    """
    if near_dir is not None:
        for ext in ("", ".exe"):
            candidate = near_dir / (name + ext)
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
    return shutil.which(name)


def find_tools() -> SshTools:
    """Locate ssh + optional sshpass, preferring MSYS-toolchain-mates on Windows.

    On MSYS2 / Cygwin / Git-Bash, ``rsync`` lives next to a working ssh
    that's compatible with this script's heredoc-over-stdin approach;
    Windows-native OpenSSH (often first on PATH) breaks that with
    ``getsockname failed: Not a socket``. So if ``rsync`` is found,
    ssh is taken from the same directory; otherwise from PATH.

    Aborts the script if ssh cannot be found.
    """
    rsync = shutil.which("rsync")
    near_dir = Path(rsync).parent if rsync else None

    ssh = find_app("ssh", near_dir)
    sshpass = find_app("sshpass", near_dir)

    if not ssh:
        raise SystemExit("ssh not found on PATH; install OpenSSH client.")

    return SshTools(ssh=ssh, sshpass=sshpass)


def ssh_args(identity: str | None, port: int | None) -> list[str]:
    """Build the optional [-i KEY] [-p PORT] argv tail for ssh.

    Identity is path-converted via to_msys_path so MSYS-side ssh on
    Windows doesn't choke on a Windows-style ``C:\\users\\...`` argument.
    No-op on non-Windows.
    """
    out: list[str] = []
    if identity:
        out += ["-i", to_msys_path(identity)]
    if port:
        out += ["-p", str(port)]
    return out


def ssh_command_hint(args: argparse.Namespace) -> str:
    """The ``ssh ...`` command to print for the user, with the ``-i`` and ``-p`` this run uses."""
    cmd = ["ssh"]
    if args.identity:
        cmd += ["-i", str(args.identity)]
    if args.port:
        cmd += ["-p", str(args.port)]
    return shlex.join([*cmd, args.ssh_target])


def run(cmd: list[str]) -> None:
    """Print and execute a command, raising CalledProcessError on non-zero exit."""
    print(f"  $ {' '.join(cmd)}")
    subprocess.run(cmd, check=True)


def repair_console_output() -> None:
    """Turn the Windows console's newline handling back on if a child left it off.

    An MSYS2 / Cygwin ssh shares this script's console and can exit with
    ``ENABLE_PROCESSED_OUTPUT`` cleared. The console then draws each
    CR LF as the glyphs ``♪◙`` and never starts a new line. Call this
    after every ssh child that inherits the console. Does nothing on
    other platforms or when stdout is redirected.
    """
    if sys.platform != "win32":
        return
    enable_processed_output = 0x0001
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetStdHandle.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(kernel32.GetStdHandle(-11))  # STD_OUTPUT_HANDLE
    mode = ctypes.c_ulong()
    if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
        return
    if not mode.value & enable_processed_output:
        kernel32.SetConsoleMode(handle, mode.value | enable_processed_output)


def run_streaming_ssh(cmd: list[str], script: str) -> int:
    """Open one ssh session, stream a bash script through stdin, print output live.

    Threading model: a daemon thread feeds the script into the child's stdin
    while the main thread reads stdout/stderr (merged) line by line and
    prints. This lets the deploy run as a single ssh authentication: the
    child is ``ssh user@host bash -s``, all the deploy work flows through
    that one connection, fail2ban / sshguard see only one auth attempt for
    the whole deploy.

    Bytes-mode I/O on both ends so Windows-side TextIOWrapper can't
    translate ``\\n`` to ``\\r\\n`` on the way to bash, and so any non-UTF-8
    byte in remote output gets replacement-decoded instead of crashing.

    Returns the bash session's exit code. KeyboardInterrupt during
    streaming terminates the child cleanly and re-raises.
    """
    with subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
    ) as proc:

        def feed() -> None:
            try:
                assert proc.stdin is not None
                proc.stdin.write(script.encode("utf-8"))
                proc.stdin.close()
            except OSError:  # BrokenPipeError
                pass

        feeder = threading.Thread(target=feed, daemon=True)
        feeder.start()

        assert proc.stdout is not None
        try:
            while True:
                line_bytes = proc.stdout.readline()
                if not line_bytes:
                    break
                repair_console_output()
                sys.stdout.write(line_bytes.decode("utf-8", errors="replace"))
                sys.stdout.flush()
        except KeyboardInterrupt:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            raise

        feeder.join(timeout=2)
        return proc.wait()


def ssh_supports_multiplex(ssh_bin: str) -> bool:
    """Return True iff the local ssh binary reliably supports ControlMaster.

    Windows native OpenSSH (banner ``OpenSSH_for_Windows_*``) handles the
    control socket inconsistently and fails subsequent commands with
    ``getsockname failed: Not a socket``. Cygwin / MSYS2 / Git-Bash and
    Linux / macOS work - though direct-exec slave attach on Windows MSYS2
    is still flaky (handled separately with WIN_DIRECT_SLAVE_UNRELIABLE).
    """
    try:
        result = subprocess.run([ssh_bin, "-V"], capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return False
    banner = (result.stderr + result.stdout).lower()
    return "for_windows" not in banner


def can_connect_without_password(ssh_bin: str, ssh_target: str, identity: str | None, port: int | None) -> bool:
    """Probe whether SSH key / agent auth works (no password required).

    Uses ``BatchMode=yes`` so ssh refuses to prompt - if it returns 0 the
    server accepts our keys, if it returns non-zero we'll need a password.
    Capped at 10 seconds so an unreachable host fails the probe quickly.
    """
    cmd = [
        ssh_bin,
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ControlMaster=no",
        "-o",
        "ControlPath=none",
        *DEFAULT_SSH_OPTS,
    ]
    if identity:
        cmd += ["-i", to_msys_path(identity)]
    if port:
        cmd += ["-p", str(port)]
    cmd += [ssh_target, "true"]
    try:
        # BatchMode never reads input; DEVNULL keeps ssh off the console.
        result = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False, timeout=15
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    finally:
        repair_console_output()
    return result.returncode == 0


def write_password_file(password: str) -> str:
    """Write ``password`` to a fresh 0600 temp file for ``sshpass -f``.

    Returns the path. Caller is responsible for unlinking it.
    """
    fd, path = tempfile.mkstemp(prefix="lan-edge-pwd-")
    try:
        os.write(fd, password.encode())
    finally:
        os.close(fd)
    try:
        os.chmod(path, 0o600)
    except OSError:
        # Windows ignores POSIX mode bits; permissions are inherited from the
        # temp dir, which is per-user anyway.
        pass
    return path


def verify_ssh_password(
    sshpass_bin: str,
    ssh_bin: str,
    ssh_target: str,
    sshopts: list[str],
) -> tuple[str, str] | None:
    """Prompt for SSH password and verify with one test connection.

    Single attempt only: rapid in-script password retries are exactly the
    pattern fail2ban / sshguard / similar brute-force blacklists are tuned
    to detect, and a wrong password tripping the lockout is much worse
    than just bailing now and letting the user re-run after they've
    confirmed the password manually (e.g. via ``ssh <target>`` once).

    On sshpass exit 5 the helper unlinks the password file, prints a
    pointed diagnostic, and returns None. Any other non-zero exit aborts
    the same way (network / host-key / transport problems aren't fixed
    by re-prompting).

    Returns ``(password, password_file_path)`` on success - caller owns
    unlinking ``password_file_path``. Returns None on user abort,
    rejection, transport failure, or timeout.
    """
    try:
        password = getpass.getpass(f"  SSH password for {ssh_target}: ")
    except (EOFError, KeyboardInterrupt):
        print("\nAborted.")
        return None
    if not password:
        print("  No password entered.", file=sys.stderr)
        return None

    pwd_file = write_password_file(password)
    # sshpass is the cmd[0] exec - keep its path in native form for
    # subprocess CreateProcess. The -f arg gets MSYS-converted because
    # MSYS sshpass parses it as a file path. ssh_bin similarly stays
    # native; sshpass execs it via the MSYS layer which accepts either.
    test_cmd = [sshpass_bin, "-f", to_msys_path(pwd_file), ssh_bin, *sshopts, ssh_target, "true"]
    try:
        proc = subprocess.run(
            test_cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        try:
            os.unlink(pwd_file)
        except OSError:
            pass
        print("  ssh test connection timed out.", file=sys.stderr)
        return None
    finally:
        repair_console_output()

    if proc.returncode == 0:
        print("  Password accepted.\n")
        return password, pwd_file

    try:
        os.unlink(pwd_file)
    except OSError:
        pass

    if proc.returncode == 5:
        print(
            "  Password rejected by ssh.\n"
            "  Verify it manually before re-running this script:\n"
            f"    ssh {ssh_target} true\n"
            "  Avoid rapid retries - they can trip fail2ban / sshguard /\n"
            "  similar brute-force blacklists on the remote host. If you've\n"
            "  recently failed several attempts, wait the lockout window\n"
            "  (typically 10 minutes) before trying again.",
            file=sys.stderr,
        )
        return None

    print(f"  ssh test failed (exit {proc.returncode}):", file=sys.stderr)
    if proc.stderr:
        print(proc.stderr.rstrip(), file=sys.stderr)
    return None


def make_master_socket_path(ssh_target: str, port: int | None) -> str:
    """Return a socket path under ``~/.ssh/`` for the multiplex master.

    Using ``~/.ssh/`` instead of a system temp dir avoids two classes of
    bug: socket-path-too-long (Linux's ``sun_path`` is 108 bytes and
    ``$TMPDIR`` can be deep) and Windows AF_UNIX flakiness in NTFS temp
    locations. Creates the directory if needed.
    """
    ssh_dir = Path.home() / ".ssh"
    ssh_dir.mkdir(mode=0o700, exist_ok=True)
    safe_target = ssh_target.replace("@", "+at+").replace("/", "_")
    port_part = f"+{port}" if port else ""
    suffix = secrets.token_hex(4)
    return str(ssh_dir / f"lan-edge.{safe_target}{port_part}.{suffix}")


def open_ssh_master(
    ssh_bin: str, ssh_target: str, identity: str | None, port: int | None, socket_path: str
) -> bool:
    """Open an SSH multiplex master connection to ``ssh_target``.

    Uses ``-M -f -N`` so the master backgrounds itself after authentication
    - this is the single password / 2FA prompt for the whole deploy.
    Verifies the result with ``ssh -O check``. Returns True on success,
    False if the master could not be established (in which case the caller
    falls back to per-command authentication).
    """
    sock_arg = to_msys_path(socket_path)
    cmd = [
        ssh_bin,
        "-M",
        "-f",
        "-N",
        *DEFAULT_SSH_OPTS,
        "-o",
        f"ControlPath={sock_arg}",
        "-o",
        "ControlPersist=yes",
    ]
    if identity:
        cmd += ["-i", to_msys_path(identity)]
    if port:
        cmd += ["-p", str(port)]
    cmd.append(ssh_target)

    print(f"  Opening SSH master connection to {ssh_target} (auth prompt here, if any)...")
    try:
        result = subprocess.run(cmd, check=False)
    except FileNotFoundError:
        print(f"  {ssh_bin} not found.", file=sys.stderr)
        return False
    finally:
        repair_console_output()
    if result.returncode != 0:
        return False

    check = subprocess.run(
        [ssh_bin, "-O", "check", "-o", f"ControlPath={sock_arg}", ssh_target],
        capture_output=True,
        text=True,
        check=False,
    )
    return check.returncode == 0


def close_ssh_master(ssh_bin: str, ssh_target: str, socket_path: str) -> None:
    """Tell the SSH multiplex master to exit. Silent on errors (best effort)."""
    subprocess.run(
        [ssh_bin, "-O", "exit", "-o", f"ControlPath={to_msys_path(socket_path)}", ssh_target],
        check=False,
        capture_output=True,
        text=True,
    )
