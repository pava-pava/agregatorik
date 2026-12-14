"""Start one TunnelHunt SSH session and publish its verified HTTPS origin locally."""

import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from queue import Empty, Queue
from tempfile import NamedTemporaryFile
from threading import Thread

from .miniapp import public_url_file
from .miniapp_menu import health_at

PUBLIC = re.compile(r"https://[a-z0-9][a-z0-9-]{0,62}\.tunnelhunt\.ru(?![a-zA-Z0-9.-])")


def ssh_command(port, known_hosts, identity):
    ssh = shutil.which("ssh")
    if not ssh:
        raise ValueError("Установите компонент OpenSSH Client для Windows.")
    return [
        ssh, "-F", "none", "-T", "-p", "2222", "-o", f"UserKnownHostsFile={known_hosts}",
        "-o", "StrictHostKeyChecking=accept-new", "-o", "IdentityAgent=none",
        "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
        "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=20",
        "-i", str(identity), "-R", f"80:127.0.0.1:{port}", "guest@tunnelhunt.ru",
    ]


def identity_file():
    if key := os.getenv("TUNNELHUNT_SSH_KEY"):
        return Path(key).expanduser().resolve(strict=True)
    identity = Path(".local/tunnelhunt_ed25519").resolve()
    identity.parent.mkdir(parents=True, exist_ok=True)
    if not identity.is_file():
        keygen = shutil.which("ssh-keygen")
        if not keygen:
            raise ValueError("Для отдельного ключа TunnelHunt нужен ssh-keygen из OpenSSH.")
        created = subprocess.run(
            [keygen, "-q", "-t", "ed25519", "-N", "", "-C", "agregatorik-tunnelhunt", "-f", str(identity)],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
        )
        if created.returncode:
            raise ValueError("Не удалось создать отдельный локальный ключ TunnelHunt.")
    return identity


def write_origin(destination, url):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent, delete=False) as temp:
        pending = Path(temp.name)
        temp.write(url + "\n")
    try:
        pending.replace(destination)
    finally:
        pending.unlink(missing_ok=True)


def read_output(pipe, queue):
    for line in pipe:
        queue.put(line)
    queue.put(None)


def find_origin(output, expected):
    deadline = time.monotonic() + 30
    candidates = set()
    while time.monotonic() < deadline:
        try:
            line = output.get(timeout=min(1, max(0, deadline - time.monotonic())))
            if line is None:
                raise ValueError("SSH-сессия завершилась до подтверждения HTTPS-адреса TunnelHunt.")
            candidates.update(PUBLIC.findall(line))
        except Empty:
            pass
        for origin in candidates:
            try:
                if health_at(origin) == expected:
                    return origin
            except (OSError, ValueError):
                continue
    raise ValueError("TunnelHunt не выдал HTTPS-адрес, ведущий к этому экземпляру Mini App.")


def main():
    process = None
    url = None
    output = Queue()
    publication = public_url_file()
    try:
        port = int(os.getenv("AGREGATORIK_PORT", "8080"))
        if not 1 <= port <= 65535:
            raise ValueError("AGREGATORIK_PORT должен быть номером TCP-порта.")
        expected = health_at(f"http://127.0.0.1:{port}")
        if not isinstance(expected, dict) or expected.get("service") != "agregatorik" or not expected.get("instance"):
            raise ValueError("На указанном локальном порту не найден Mini App.")
        identity = identity_file()
        known_hosts = Path(".local/tunnelhunt-known-hosts").resolve()
        known_hosts.parent.mkdir(parents=True, exist_ok=True)
        process = subprocess.Popen(
            ssh_command(port, known_hosts, identity), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
        )
        Thread(target=read_output, args=(process.stdout, output), daemon=True).start()
        url = find_origin(output, expected)
        write_origin(publication, url)
        print(f"TunnelHunt: {url}", flush=True)
        if process.wait():
            raise ValueError("SSH-сессия TunnelHunt завершилась.")
    except KeyboardInterrupt:
        pass
    except (OSError, subprocess.TimeoutExpired):
        raise SystemExit("Не удалось подключиться к локальному Mini App или запустить OpenSSH.") from None
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    finally:
        if process is not None:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            process.stdin.close()
            process.stdout.close()
        if url is not None:
            try:
                if publication.read_text(encoding="utf-8").strip() == url:
                    publication.unlink(missing_ok=True)
            except FileNotFoundError:
                pass


if __name__ == "__main__":
    main()
