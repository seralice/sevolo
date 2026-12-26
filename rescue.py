"""从源码根目录运行 python rescue.py。即使包入口损坏，也能调用上次已验证的恢复逻辑。"""
import importlib.util
import json
from pathlib import Path


def main():
    root = Path(__file__).resolve().parent
    store = Path.home() / ".devagent" / "snapshots"
    sid = json.loads((store / "last_good.json").read_text(encoding="utf-8"))["id"]
    if Path(sid).name != sid or sid in ("", ".", ".."):
        raise ValueError("无效快照")
    folder = store / sid
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    if meta.get("root") != str(root):
        raise ValueError("没有本目录的已验证快照，未改动文件")
    spec = importlib.util.spec_from_file_location("saved_snapshot", folder / "devagent" / "snapshot.py")
    saved = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(saved)
    saved.REPO_DIR, saved.PKG_DIR = root, root / "devagent"
    ok, detail = saved.recover(sid)
    if not ok:
        raise SystemExit(detail)
    print("已恢复", sid, detail)


if __name__ == "__main__":
    main()
