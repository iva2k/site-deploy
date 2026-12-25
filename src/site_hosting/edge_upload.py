from __future__ import annotations

import base64
import secrets
import shlex


def build_unified_deploy_script(
    *,
    remote_dir: str,
    sudo_password: str | None,
    use_sudo: bool,
    files: list[tuple[str, bytes]],
    do_backup: bool,
    do_recreate: bool,
    no_up: bool,
) -> str:
    """Build the full bash deploy script: one big text fed to one ssh session.

    Sections (each prints a banner so the live output is readable):

      1. Setup variables, sudo helper.
      2. Pre-flight: docker / docker-compose / docker-info / KVM / port check
         with self-detection of our own running traefik. When the ports are
         taken and nothing runs from ``remote_dir``, it names the directory
         of any other running edge (compose service ``traefik``), with the
         ``--remote-dir`` to pass.
      3. Backup (when ``do_backup``) of every existing remote file that
         ``files`` overwrites, owner-only. A failed copy exits 20 before any
         upload.
      4. File uploads via base64 heredocs (no rsync / scp needed,
         everything goes through the existing ssh stdin pipe). A remote
         directory that can't be made or entered exits 21 before any upload.
         ``.env`` and its backups are made mode 600 first, also when an
         older deploy left them readable.
      5. ``docker compose up -d`` (unless ``no_up``).
      6. Post-launch: container status, port mappings, host listeners,
         HTTP probes, recent traefik log entries. Exits 32 when Traefik
         isn't running, or has restarted, a few seconds after the start.

    All in one bash session = one ssh authentication for the whole
    deploy. ``files`` is a list of ``(remote_relpath, content_bytes)``
    pairs - content is base64-encoded and decoded on the remote.
    """
    lines: list[str] = []
    add = lines.append

    # ---- header / variables ----
    add("set -uo pipefail")
    if use_sudo and sudo_password:
        add(f"PASSWORD={shlex.quote(sudo_password)}")
    else:
        add("PASSWORD=")
    add(f"WANT_SUDO={'1' if use_sudo else '0'}")
    add(f"REMOTE_DIR={shlex.quote(remote_dir)}")
    add(
        'case "$REMOTE_DIR" in "~/"*) REMOTE_DIR="$HOME/${REMOTE_DIR:2}";; /*) ;; *) REMOTE_DIR="$HOME/$REMOTE_DIR";; esac'
    )
    add("")

    # ---- sudo helper ----
    add("sudo_priv() {")
    add('    if [ -n "${PASSWORD:-}" ]; then')
    add('        echo "$PASSWORD" | sudo -S -p "" -- "$@"')
    add("    else")
    add('        sudo -n -- "$@"')
    add("    fi")
    add("}")
    add("")

    # ---- existing-deployment self-detection ----
    add('echo "=== detect existing deployment ==="')
    add("HAS_DIR=0")
    add('SELF_TRAEFIK_ID=""')
    add('SELF_TRAEFIK_STATE=""')
    add('if cd -- "$REMOTE_DIR" 2>/dev/null; then')
    add("    HAS_DIR=1")
    add("    SELF_TRAEFIK_ID=$(docker compose ps -q traefik 2>/dev/null)")
    add('    if [ -n "$SELF_TRAEFIK_ID" ]; then')
    add(
        "        SELF_TRAEFIK_STATE=$(docker inspect --format='{{.State.Status}}' \"$SELF_TRAEFIK_ID\" 2>/dev/null)"
    )
    add("    fi")
    add("fi")
    add('echo "  HAS_DIR=$HAS_DIR  SELF_TRAEFIK_STATE=${SELF_TRAEFIK_STATE:-<none>}"')
    add("")

    # ---- pre-flight: docker, kvm, ports ----
    add('echo "=== pre-flight: docker / compose / kvm ==="')
    add('command -v docker >/dev/null 2>&1 || { echo "  FAIL: docker not installed"; exit 10; }')
    add('docker compose version >/dev/null 2>&1 || { echo "  FAIL: docker compose plugin missing"; exit 11; }')
    add(
        "docker info >/dev/null 2>&1 || "
        '{ echo "  FAIL: docker daemon socket not accessible (user not in docker group?)"; exit 12; }'
    )
    add('echo "  docker + compose OK"')
    add("if [ -e /dev/kvm ]; then")
    add('    echo "  KVM: /dev/kvm present"')
    add("else")
    add('    echo "  KVM: /dev/kvm missing (informational; not required for plain Docker)"')
    add("fi")
    add("")

    add('echo "=== pre-flight: ports :80 / :443 ==="')
    add("if command -v ss >/dev/null 2>&1; then")
    add("    SUDO_OK=0")
    add('    if [ "$WANT_SUDO" = "1" ] && sudo_priv true >/dev/null 2>&1; then')
    add("        SUDO_OK=1")
    add("    fi")
    add("    port_busy=0")
    add("    for p in 80 443; do")
    add('        if ss -tln "sport = :$p" 2>/dev/null | tail -n +2 | grep -q LISTEN; then')
    add('            if [ "$SUDO_OK" = "1" ]; then')
    add(
        '                proc=$(sudo_priv ss -tlnp "sport = :$p" 2>/dev/null | tail -n +2'
        ' | sed -n \'s/.*users:(("\\([^"]*\\)".*/\\1/p\' | head -1)'
    )
    add("            else")
    add(
        '                proc=$(ss -tlnp "sport = :$p" 2>/dev/null | tail -n +2'
        ' | sed -n \'s/.*users:(("\\([^"]*\\)".*/\\1/p\' | head -1)'
    )
    add("            fi")
    add('            if [ -z "$proc" ]; then')
    add("                for svc in apache2 httpd nginx lighttpd caddy traefik; do")
    add('                    if systemctl is-active --quiet "$svc" 2>/dev/null; then')
    add('                        proc="$svc (probable)"')
    add("                        break")
    add("                    fi")
    add("                done")
    add("            fi")
    add('            [ -z "$proc" ] && proc="unknown"')
    add("            is_self=0")
    add('            case "$proc" in')
    add("                docker-proxy*|traefik*)")
    add('                    [ -n "$SELF_TRAEFIK_ID" ] && is_self=1')
    add("                    ;;")
    add("            esac")
    add('            if [ "$is_self" = "1" ]; then')
    add('                echo "  :$p is held by THIS deployment ($proc) - OK"')
    add("            else")
    add('                echo "  FAIL: :$p is held by $proc"')
    add("                port_busy=1")
    add("            fi")
    add("        fi")
    add("    done")
    add("    if [ $port_busy -eq 1 ]; then")
    # Nothing runs from REMOTE_DIR, yet the ports are taken: the usual cause is
    # this edge running from another directory, such as an install made with an
    # older default --remote-dir. Docker names a compose project's directory.
    add('        if [ -z "$SELF_TRAEFIK_ID" ]; then')
    add(
        "            other_dirs=$(docker ps --filter label=com.docker.compose.service=traefik"
        " --format '{{.Label \"com.docker.compose.project.working_dir\"}}' 2>/dev/null | sort -u)"
    )
    add('            if [ -n "$other_dirs" ]; then')
    add(
        '                echo "  An edge (Traefik) is running from another directory. If it is this edge, deploy to it:"'
    )
    add("                while IFS= read -r d; do")
    add('                    [ -n "$d" ] || continue')
    add('                    case "$d" in')
    add('                        "$HOME"/*) arg=${d#"$HOME"/} ;;')
    add("                        *) arg=$d ;;")
    add("                    esac")
    add('                    echo "    $d  ->  --remote-dir $arg"')
    add('                done <<< "$other_dirs"')
    add("            fi")
    add("        fi")
    add("        exit 13")
    add("    fi")
    add('    echo "  ports :80 / :443 OK"')
    add("else")
    add('    echo "  ss not available; skipping port check"')
    add("fi")
    add("")

    # ---- optional backup ----
    if do_backup:
        backup_paths = " ".join(shlex.quote(relpath) for relpath, _ in files)
        add('echo "=== backup existing config ==="')
        add('if cd -- "$REMOTE_DIR" 2>/dev/null; then')
        add("    TS=$(date +%Y%m%d-%H%M%S)")
        add(f"    for f in {backup_paths}; do")
        add('        if [ -f "$f" ]; then')
        # A backup is the operator's own copy, and .env's holds secrets: owner-only.
        add('            (umask 077 && cp "$f" "$f.bak-$TS") || { echo "  FAIL: could not back up $f"; exit 20; }')
        add('            echo "  backed up $f -> $f.bak-$TS"')
        add("        fi")
        add("    done")
        add("else")
        add('    echo "  (first deploy; nothing to back up)"')
        add("fi")
        add("")

    # ---- file uploads via base64 heredocs ----
    add('echo "=== push files (base64 over the existing ssh) ==="')
    # Without this check a directory that can't be made or entered sends the
    # files, .env included, to the login directory instead.
    add(
        'mkdir -p -- "$REMOTE_DIR" "$REMOTE_DIR/dynamic" && cd -- "$REMOTE_DIR" || '
        '{ echo "  FAIL: could not create or enter $REMOTE_DIR"; exit 21; }'
    )
    # Overwriting a file keeps its mode, and older deploys left .env and its
    # backups 0644 or 0664: tighten them on every deploy, pushed or not, and
    # before the push, so new contents never sit in a readable file.
    add("for f in .env .env.bak-*; do")
    add('    if [ -f "$f" ]; then chmod 600 "$f" || echo "  WARN: could not chmod 600 $f"; fi')
    add("done")
    for relpath, content in files:
        content_b64 = base64.b64encode(content).decode("ascii")
        eof = f"EDGE_EOF_{secrets.token_hex(8)}"
        # .env holds the DNS provider's API key and the dashboard's credentials:
        # a new one is created owner-only (an existing one was made so above).
        decode = f"base64 -d > {shlex.quote(relpath)}"
        if relpath == ".env":
            decode = f"(umask 077 && {decode})"
        add(f"{decode} <<'{eof}'")
        # base64 output wraps lines automatically; embed verbatim.
        add(content_b64)
        add(eof)
        add(f'echo "  pushed {relpath} ($(wc -c < {shlex.quote(relpath)}) bytes)"')
    add("")

    # ---- compose up ----
    if not no_up:
        add('echo "=== docker compose up -d ==="')
        up = "docker compose up -d --remove-orphans"
        if do_recreate:
            up += " --force-recreate"
        add(f'{up} || {{ echo "  FAIL: docker compose up returned non-zero"; exit 40; }}')
        add("")

    # ---- post-launch ----
    if not no_up:
        add('echo "=== post-launch: container status ==="')
        add("TRAEFIK_ID=$(docker compose ps -q traefik 2>/dev/null)")
        add('if [ -z "$TRAEFIK_ID" ]; then')
        add('    echo "  FAIL: traefik service not found after up -d"')
        add("    docker compose ps -a")
        add("    exit 31")
        add("fi")
        add("NAME=$(docker inspect --format='{{.Name}}' \"$TRAEFIK_ID\" | sed 's|^/||')")
        add("STATUS=$(docker inspect --format='{{.State.Status}}' \"$TRAEFIK_ID\")")
        add("RESTARTS=$(docker inspect --format='{{.RestartCount}}' \"$TRAEFIK_ID\")")
        add('echo "  $NAME: $STATUS"')
        add('echo "  ports: $(docker port "$TRAEFIK_ID" | paste -s -d, -)"')
        add("")

        add('echo "=== post-launch: host listeners ==="')
        add("SUDO_OK=0")
        add('if [ "$WANT_SUDO" = "1" ] && sudo_priv true >/dev/null 2>&1; then SUDO_OK=1; fi')
        add('if [ "$SUDO_OK" = "1" ]; then')
        add("    sudo_priv ss -tlnp '( sport = :80 or sport = :443 )' 2>/dev/null | sed 's/^/  /'")
        add("else")
        add("    ss -tlnp '( sport = :80 or sport = :443 )' 2>/dev/null | sed 's/^/  /'")
        add("fi")
        add("")

        add('echo "=== post-launch: HTTP probes from edge host ==="')
        add('for url in "http://localhost/" "https://localhost/"; do')
        add("    code=$(curl -sk -o /dev/null -w '%{http_code} (%{time_total}s)' --max-time 5 \"$url\" 2>&1)")
        add('    echo "  $url -> ${code:-FAIL}"')
        add("done")
        add("")

        # A Traefik that exits on a bad config is "running" right after the
        # bring-up, then Docker restarts it over and over: look again later.
        add("sleep 5")
        add("STATUS=$(docker inspect --format='{{.State.Status}}' \"$TRAEFIK_ID\")")
        add("RESTARTS_NOW=$(docker inspect --format='{{.RestartCount}}' \"$TRAEFIK_ID\")")
        add('echo "=== post-launch: traefik log highlights ==="')
        add(
            'docker logs --tail=200 "$TRAEFIK_ID" 2>&1'
            " | grep -iE 'error|warn|cert|entrypoint|listening|panic|fatal|denied|failed|bind'"
            " | tail -25 | sed 's/^/  /' || true"
        )
        add("")
        add('if [ "$STATUS" != "running" ] || [ "$RESTARTS_NOW" != "$RESTARTS" ]; then')
        add(
            '    echo "  FAIL: container is not running steadily (state: $STATUS, restarts: $RESTARTS -> $RESTARTS_NOW)"'
        )
        add("    exit 32")
        add("fi")
        add("")

    add('echo "=== DEPLOY COMPLETE ==="')
    return "\n".join(lines) + "\n"
