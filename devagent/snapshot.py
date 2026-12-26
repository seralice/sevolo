"""自举自救：改自己之前拍快照，改完自检（新进程启动并完成 Bash 往返），起不来就用上一份验证过的快照恢复。

参考的三个实现：
- opencode / Cline：每一步模型调用前后各拍一次快照，`/undo` 能连文件一起回；
- Aider：每次改动前自动提交，改坏了 `git reset --hard`；
- 这三个都没有解决"改坏了重启起不来"——所以这里加一层**启动自检 + 自动回滚**。

为什么能在会话里救回来：Python 的模块在进程启动时就 import 完了，之后改文件不会影响正在跑的进程。
所以"改坏"只会影响**下一次启动**；当前会话可以照常用 /rollback 把文件恢复，再重启就没事了。
真正危险的是"改坏了还重启"，这时由 boot.py 在 import 之前检查并自动恢复。

快照只覆盖 devagent 包本身（能弄坏启动的就是它）。用户写的扩展出错时 load_extensions 已经会跳过。
"""
import hashlib
import json
import os
import shutil
import site
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

HOME_DIR = Path.home() / ".devagent"  # config.py 损坏时仍能恢复

PKG_DIR = Path(__file__).resolve().parent     # 被快照的目录：devagent/
REPO_DIR = PKG_DIR.parent                     # 给自检子进程用的 sys.path
STORE = HOME_DIR / "snapshots"
GOOD = STORE / "last_good.json"               # 上一份"自检通过"的快照 id
MAX_KEEP = 20                                 # 最多保留多少份，超出删最旧的

IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache")


# ---------- 快照 ----------

def _digest(folder):
    """目录内容指纹：用来判断"源码变没变"，一样就没必要再存一份。"""
    h = hashlib.sha256()
    for f in sorted(folder.rglob("*.py")):
        h.update(f.relative_to(folder).as_posix().encode())
        h.update(f.read_bytes())
    return h.hexdigest()


def create(tag="task"):
    """拍一份快照，返回 id。tag 只是给人看的（task / good / manual）。"""
    STORE.mkdir(parents=True, exist_ok=True)
    digest = _digest(PKG_DIR)
    sid = f"{time.strftime('%Y%m%d-%H%M%S')}-{tag}-{uuid.uuid4().hex[:8]}"
    path = STORE / sid
    shutil.copytree(PKG_DIR, path / "devagent", ignore=IGNORE)
    meta = {"root": str(REPO_DIR), "id": sid, "tag": tag, "digest": digest, "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            "files": len(list((path / "devagent").rglob("*.py")))}
    (path / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    _prune(keep=sid)
    return meta


def _prune(keep=None):
    folders = sorted((p for p in STORE.glob("*/") if (p / "meta.json").is_file()),
                     key=lambda p: (p / "meta.json").stat().st_mtime_ns)
    protected = last_good()
    for folder in folders[:-MAX_KEEP]:
        if folder.name in (protected, keep):
            continue
        shutil.rmtree(folder, ignore_errors=True)


def verified_source(sid):
    if not sid or Path(sid).name != sid or sid in (".", ".."):
        raise ValueError("快照 ID 无效")
    src = STORE / sid / "devagent"
    if not src.is_dir():
        raise FileNotFoundError(f"没有快照 {sid}")
    meta = json.loads((src.parent / "meta.json").read_text(encoding="utf-8"))
    if meta.get("root", str(REPO_DIR)) != str(REPO_DIR):
        raise ValueError("快照来自另一个安装目录")
    if _digest(src) != meta["digest"]:
        raise ValueError("快照内容不完整，取消恢复")
    return src


def restore(sid):
    """恢复包内 Python 文件，清除不再属于快照的源码和旧字节码。"""
    src = verified_source(sid)
    known = {p.relative_to(src) for p in src.rglob("*.py")}
    for rel in known:
        dst = PKG_DIR / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / rel, dst)
    for f in PKG_DIR.rglob("*.py"):
        if f.relative_to(PKG_DIR) not in known:
            f.unlink()
    for f in PKG_DIR.rglob("__pycache__/*.pyc"):
        f.unlink(missing_ok=True)
    return sid


def list_all(n=10):
    folders = sorted((p for p in STORE.glob("*/") if (p / "meta.json").is_file()), reverse=True)
    out = []
    for folder in folders[:n]:
        try:
            out.append(json.loads((folder / "meta.json").read_text(encoding="utf-8")))
        except Exception:
            continue
    return out


# ---------- 已验证标记 ----------

def last_good():
    try:
        return json.loads(GOOD.read_text(encoding="utf-8"))["id"]
    except Exception:
        return None


def mark_good():
    """当前源码自检通过：存成一份"已验证"快照，并把指针指过来。源码没变就不重复存。"""
    digest = _digest(PKG_DIR)
    previous = last_good()
    if previous:
        meta_file = STORE / previous / "meta.json"
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            if (meta.get("root") == str(REPO_DIR) and meta.get("digest") == digest
                    and _digest(meta_file.parent / "devagent") == digest):
                return previous
        except Exception:
            pass
    meta = create("good")
    tmp = GOOD.with_suffix(".tmp-" + meta["id"])
    tmp.write_text(json.dumps({"id": meta["id"], "digest": meta["digest"]}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(GOOD)
    return meta["id"]


# ---------- 自检 ----------

def self_check(timeout=30, *, live=False, root=REPO_DIR):
    """隔离用户目录和字节码缓存。只有手动 --live 才读取真实模型设置。"""
    try:
        settings = None
        if live:
            from devagent.config import load_config, DEFAULTS
            config = load_config()
            if not config["api_key"]:
                return False, "未配置模型 API key"
            settings = {k: config[k] for k in DEFAULTS}
        with tempfile.TemporaryDirectory(prefix="devagent-check-") as tmp:
            env = {k: v for k, v in os.environ.items()
                   if not k.upper().startswith(("DEVAGENT_", "OPENAI_", "ANTHROPIC_"))
                   and k.upper() not in ("BASH_ENV", "ENV")}
            if not live:
                env["NO_PROXY"] = "*"
                env["no_proxy"] = "*"
            if os.getenv("DEVAGENT_BASH"):
                env["DEVAGENT_BASH"] = os.environ["DEVAGENT_BASH"]
            env.update(HOME=tmp, USERPROFILE=tmp, PYTHONIOENCODING="utf-8")
            # 使用无缓存副本，避免同一秒内等长改写命中旧 .pyc。
            if not (root / "devagent" / "__init__.py").is_file():
                return False, "缺少 devagent/__init__.py"
            work = Path(tmp) / "work"
            work.mkdir()
            shutil.copytree(root / "devagent", Path(tmp) / "devagent", ignore=IGNORE)
            user_site = site.getusersitepackages() if site.ENABLE_USER_SITE else ""
            code = ("import sys, site; sys.path.insert(0, sys.argv[1]); "
                    "sys.argv[2] and site.addsitedir(sys.argv[2]); "
                    "from devagent.probe import run; run()")
            result = subprocess.run(
                [sys.executable, "-I", "-X", "utf8", "-c", code, tmp, user_site],
                input=json.dumps(settings), cwd=work, env=env, capture_output=True,
                encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, "自检超时"
    except Exception as exc:
        return False, type(exc).__name__ if live else str(exc)
    if result.returncode == 0 and result.stdout.rstrip().endswith("DEVAGENT_PROBE_OK"):
        return True, "启动 → " + ("在线模型" if live else "模拟模型") + " → Bash → 结果回填  ✓"
    if live:
        return False, "在线验证失败，检查模型连接、工具调用支持和返回格式。源码未回滚。"
    return False, (result.stdout + result.stderr).strip()[-1600:] or "自检进程异常退出"


def recover(sid):
    """先在相同环境试跑旧快照，避免因缺少依赖、Bash 不可用而覆盖源码。"""
    ok, detail = self_check(root=verified_source(sid).parent)
    if not ok:
        return False, "旧快照也未通过自检，保留当前文件。\n" + detail
    if sid == last_good():
        create("before-recovery")
    restore(sid)
    return self_check(root=REPO_DIR)


class Guard:
    """挂在 cli.run_one 上的守门人：任务前拍快照，任务后自检，坏了就回滚到任务前的状态。"""

    def __init__(self, ui_module):
        self.ui = ui_module
        self.before = None
        self.before_digest = None

    def task_started(self):
        self.before = self.before_digest = None
        try:
            self.before_digest = _digest(PKG_DIR)
            self.before = create("task")["id"]
        except Exception as e:
            self.before = None
            self.ui.info(f"[快照失败，本次改动无法自动回滚] {e!r}")

    def task_finished(self):
        if self.before_digest == _digest(PKG_DIR):
            return True
        ok, detail = self_check()
        if ok:
            try:
                mark_good()
            except OSError as exc:
                self.ui.error(f"记录快照失败：{exc}")
            self.ui.info("源码自检通过 · 重启后生效")
            return True
        self.ui.error("源码自检失败\n" + detail)
        if self.before:
            try:
                ok, reason = recover(self.before)
                if ok:
                    self.ui.info("已恢复任务前源码并重新验证 Bash 调用")
                else:
                    self.ui.error(reason)
            except Exception as exc:
                self.ui.error(f"恢复失败：{exc!r}")
        return False
