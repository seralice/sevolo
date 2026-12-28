"""Optional local Docker transport for the same confined Python worker."""

from contextlib import contextmanager, suppress
import os
from pathlib import Path
import shutil
import socket
import subprocess
import threading
import uuid

# Update the image digest and its guest interpreter version together.
PYTHON_VERSION = "3.12.16"
IMAGE = "python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76"


def _connect(sock, proc):
    # The Docker CLI needs pipes on Windows. Keep protocol deadlines on the host socket.
    def upload():
        with suppress(OSError, ValueError), proc.stdin:
            while chunk := sock.recv(65536):
                proc.stdin.write(chunk)
                proc.stdin.flush()

    def download():
        with suppress(OSError, ValueError), proc.stdout:
            while chunk := proc.stdout.read1(65536):
                sock.sendall(chunk)
        with suppress(OSError):
            sock.shutdown(socket.SHUT_WR)

    threads = [threading.Thread(target=fn, daemon=True) for fn in (upload, download)]
    for thread in threads:
        thread.start()
    return threads


@contextmanager
def worker(stage, sock):
    docker = shutil.which("docker")
    if not docker:
        raise ValueError("找不到 Docker CLI，请检查本机 Docker 环境")
    # Never inherit remote contexts, proxy settings, model secrets or a project .docker directory.
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR") if k in os.environ}
    host = "npipe:////./pipe/docker_engine" if os.name == "nt" else "unix:///var/run/docker.sock"
    name = "sevolo-" + uuid.uuid4().hex
    config = stage / "docker-config"
    config.mkdir()
    base = [docker, "--host=" + host, "--config", str(config)]
    shutil.copyfile(Path(__file__).with_name("plugin_worker.py"), stage / "worker.py")
    cmd = [
        *base,
        "run",
        "--rm",
        "-i",
        "--name",
        name,
        "--pull=never",
        "--read-only",
        "--network=none",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=8",
        "--memory=256m",
        "--cpus=1",
        "--user=65534:65534",
        "--workdir=/app",
    ]
    # Mount only private staging copies, never the project, credentials or the engine socket.
    for entry in ("app", "wheels", "worker.py"):
        path = stage / entry
        if "," in str(path):
            raise ValueError("Docker 沙箱临时路径不能含逗号")
        for item in (path, *path.rglob("*")):
            item.chmod(0o755 if item.is_dir() else 0o444)
        cmd.extend(["--mount", f"type=bind,src={path},dst=/{entry},readonly"])
    cmd.extend(
        [IMAGE, "/usr/bin/env", "-i", "LC_ALL=C.UTF-8", "/usr/local/bin/python", "-ISB", "/worker.py"]
    )
    proc = subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, cwd=stage
    )
    threads = _connect(sock, proc)
    try:
        yield proc
    finally:
        with suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        if proc.returncode:
            with suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run(
                    [*base, "rm", "-f", name],
                    env=env,
                    cwd=stage,
                    timeout=5,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
        for thread in threads:
            thread.join(timeout=1)
