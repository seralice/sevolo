"""Linux release-wheel smoke check; launch the installed command from a clean home."""
import errno
import fcntl
import json
import os
import pty
import select
import subprocess
import struct
import termios
import tempfile
import time
from pathlib import Path

SECRET = "fake-wheel-smoke-key"
ENDPOINT = "http://127.0.0.1:1/v1"


def run(env, *args, code=0, contains=None):
    result = subprocess.run(["sevolo", *args], env=env, input="", text=True,
                            capture_output=True, timeout=60)
    out = result.stdout + result.stderr
    assert result.returncode == code, out
    if contains:
        assert contains in out, out
    assert SECRET not in out
    return out


def terminal(env, args, exchanges, code=0):
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 30, 100, 0, 0))
    child = subprocess.Popen(["sevolo", *args], env=env, stdin=slave, stdout=slave, stderr=slave)
    os.close(slave)
    output = bytearray()
    deadline = time.monotonic() + 60

    def read_more():
        delay = deadline - time.monotonic()
        if delay <= 0 or not select.select([master], [], [], delay)[0]:
            raise AssertionError("终端等待超时：" + output.decode(errors="replace"))
        try:
            data = os.read(master, 65536)
        except OSError as exc:
            if exc.errno != errno.EIO:
                raise
            return False
        output.extend(data)
        return bool(data)

    try:
        cursor = 0
        for prompt, response in exchanges:
            needle = prompt.encode()
            while output.find(needle, cursor) < 0:
                if not read_more():
                    raise AssertionError("缺少提示：" + prompt + "\n" + output.decode(errors="replace"))
            cursor = output.find(needle, cursor) + len(needle)
            os.write(master, response.encode())
        while read_more():
            pass
        assert child.wait(timeout=5) == code, output.decode(errors="replace")
        assert SECRET.encode() not in output, "API key 被回显"
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        os.close(master)


def main():
    with tempfile.TemporaryDirectory() as home:
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("SEVOLO_") and k != "PYTHONPATH"
               and not k.lower().endswith("_proxy")}
        env.update(HOME=home, USERPROFILE=home, TERM="xterm", PYTHONUTF8="1")
        path = Path(home) / ".sevolo" / "config.json"
        run(env, "--help", contains="doctor")
        run(env, "--help", contains="--swarm")
        run(env, "--swarm", "test task", code=1, contains="没有配置 API key")
        run(env, "doctor", code=1, contains="缺少 API key")
        run(env, "init", code=1, contains="交互终端")
        run(env, "test task", code=1, contains="没有配置 API key")
        run(env, "doctor", "--live", code=1, contains="用法")
        assert not path.exists()

        # First launch reaches the wizard. Cancel at the final confirmation.
        basics = [("协议 [chat]", "\n"), ("模型 [gpt-4o-mini]", "smoke-model\n"),
                  ("接口地址", ENDPOINT + "\n"), ("API key（隐藏", SECRET + "\n"),
                  ("明文保存", "n\n")]
        terminal(env, [], basics + [("保存以上配置", "n\n")])
        assert not path.exists()

        terminal(env, ["--swarm"], basics + [("保存以上配置", "n\n")])
        assert not path.exists()

        # Complete first run with a session-only key, reach the REPL, then EOF.
        terminal(env, [], basics + [("保存以上配置", "y\n"), ("smoke-model", "\x04")])
        assert "api_key" not in json.loads(path.read_text())
        path.unlink()

        # Init persists only after explicit confirmation, then doctor works offline.
        terminal(env, ["init"], basics[:-1] + [("明文保存", "y\n"), ("保存以上配置", "y\n")])
        saved = json.loads(path.read_text())
        assert saved["api_key"] == SECRET and saved["model"] == "smoke-model", "配置写入失败"
        assert path.stat().st_mode & 0o777 == 0o600
        run(env, "doctor", contains="离线检查通过")
        run(env, contains="smoke-model")  # EOF with a configured key, no model request.
        print("Installed-wheel setup smoke passed")


if __name__ == "__main__":
    main()
