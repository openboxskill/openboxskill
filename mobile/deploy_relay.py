"""Deploy the isolated Bigbox relay to the existing Shanghai Ubuntu server."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RELAY_ROOT = PROJECT_ROOT / "mobile" / "relay"
PRIVATE_ROOT = PROJECT_ROOT / "mobile" / "private"
REMOTE_ROOT = "/home/ubuntu/bigbox-relay"


def _connect():
    configured = os.getenv("BIGBOX_SSH_SCRIPTS", "").strip()
    if not configured:
        raise RuntimeError(
            "Set BIGBOX_SSH_SCRIPTS to a directory containing vps_ssh.py "
            "before using the operator deployment helper"
        )
    ssh_scripts = Path(configured).expanduser().resolve()
    if not (ssh_scripts / "vps_ssh.py").is_file():
        raise RuntimeError(f"vps_ssh.py was not found under {ssh_scripts}")
    sys.path.insert(0, str(ssh_scripts))
    from vps_ssh import connect

    return connect(timeout=25)


def _run(client, command: str, *, timeout: int = 600) -> str:
    _, stdout, stderr = client.exec_command(command, timeout=timeout)
    exit_code = stdout.channel.recv_exit_status()
    output = (stdout.read() + stderr.read()).decode("utf-8", errors="replace").strip()
    if exit_code:
        raise RuntimeError(f"Remote command failed ({exit_code}): {output[-2000:]}")
    return output


def _upload_tree(client) -> None:
    directories = [
        REMOTE_ROOT,
        f"{REMOTE_ROOT}/app",
        f"{REMOTE_ROOT}/nginx",
    ]
    _run(client, "mkdir -p " + " ".join(directories))
    files = {
        RELAY_ROOT / "Dockerfile": f"{REMOTE_ROOT}/Dockerfile",
        RELAY_ROOT / "docker-compose.yml": f"{REMOTE_ROOT}/docker-compose.yml",
        RELAY_ROOT / "requirements.txt": f"{REMOTE_ROOT}/requirements.txt",
        RELAY_ROOT / "app" / "__init__.py": f"{REMOTE_ROOT}/app/__init__.py",
        RELAY_ROOT / "app" / "blobs.py": f"{REMOTE_ROOT}/app/blobs.py",
        RELAY_ROOT / "app" / "main.py": f"{REMOTE_ROOT}/app/main.py",
        RELAY_ROOT / "app" / "models.py": f"{REMOTE_ROOT}/app/models.py",
        RELAY_ROOT / "app" / "store.py": f"{REMOTE_ROOT}/app/store.py",
        RELAY_ROOT / "nginx" / "relay.bootstrap.conf": (
            f"{REMOTE_ROOT}/nginx/relay.bootstrap.conf"
        ),
        RELAY_ROOT / "nginx" / "relay.openboxskill.cn.conf": (
            f"{REMOTE_ROOT}/nginx/relay.openboxskill.cn.conf"
        ),
        PRIVATE_ROOT / "relay.env": f"{REMOTE_ROOT}/.env",
    }
    sftp = client.open_sftp()
    try:
        for local, remote in files.items():
            sftp.put(str(local), remote)
        sftp.chmod(f"{REMOTE_ROOT}/.env", 0o600)
    finally:
        sftp.close()


def deploy(*, issue_certificate: bool) -> None:
    client = _connect()
    try:
        _upload_tree(client)
        print(
            _run(
                client,
                f"cd {REMOTE_ROOT} && docker compose config --quiet "
                "&& docker compose up -d --build",
                timeout=900,
            )
        )
        print(
            _run(
                client,
                "for i in $(seq 1 20); do "
                "curl -fsS http://127.0.0.1:8100/health && exit 0; "
                "sleep 1; "
                "done; exit 1",
            )
        )
        if issue_certificate:
            _run(
                client,
                "sudo mkdir -p /var/www/certbot "
                "&& sudo cp "
                f"{REMOTE_ROOT}/nginx/relay.bootstrap.conf "
                "/etc/nginx/sites-available/bigbox-relay "
                "&& sudo ln -sfn /etc/nginx/sites-available/bigbox-relay "
                "/etc/nginx/sites-enabled/bigbox-relay "
                "&& sudo nginx -t && sudo systemctl reload nginx",
            )
            print(
                _run(
                    client,
                    "sudo certbot certonly --webroot -w /var/www/certbot "
                    "-d relay.openboxskill.cn --non-interactive --agree-tos "
                    "--register-unsafely-without-email",
                    timeout=300,
                )
            )
        _run(
            client,
            "sudo cp "
            f"{REMOTE_ROOT}/nginx/relay.openboxskill.cn.conf "
            "/etc/nginx/sites-available/bigbox-relay "
            "&& sudo nginx -t && sudo systemctl reload nginx",
        )
        print(
            _run(
                client,
                "curl -fsS --resolve relay.openboxskill.cn:443:127.0.0.1 "
                "https://relay.openboxskill.cn/health",
            )
        )
    finally:
        client.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--issue-certificate", action="store_true")
    args = parser.parse_args()
    deploy(issue_certificate=args.issue_certificate)


if __name__ == "__main__":
    main()
