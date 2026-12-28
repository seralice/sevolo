"""工作目录内的 UTF-8 文件工具。已有文件需在当前会话中先读取。"""
import difflib
import hashlib
import os
import re
import stat
import tempfile
import threading
from pathlib import Path

_LOCK = threading.Lock()


TEXT = {"type": "string"}
LINE = {"type": "integer", "minimum": 1}
PAIR = {"old_string": TEXT, "new_string": TEXT}


def spec(name, description, required=(), **fields):
    return {"name": name, "description": description, "parameters": {
        "type": "object", "properties": {"path": TEXT, **fields},
        "required": ["path", *required], "additionalProperties": False}}


TOOLS = [
    spec("read", "Read numbered UTF-8 lines and register them for edit. offset starts at 1, "
         "limit counts lines. Follow the returned offset for more. Shell output cannot register lines.",
         offset=LINE, limit=LINE),
    spec("write", "Create a UTF-8 file or overwrite after reading every line with read. "
         "Prefer edit for partial changes.", ("content",), content=TEXT),
    spec("edit", "After read, replace exact text in one file. Pass old_string and new_string "
         "or batch multiple pairs in edits. Omit line numbers. Empty new_string deletes text. "
         "Checks every match for uniqueness, read coverage and overlap against the unchanged "
         "original before one atomic write. Returns a unified diff. Read ranges stay valid across "
         "edits, including replacement text. Prefer over sed -i or Python rewrites.",
         **PAIR, edits={"type": "array", "minItems": 1, "items": {
             "type": "object", "properties": PAIR, "required": list(PAIR), "additionalProperties": False}}),
]
NAMES = {t["name"] for t in TOOLS}
HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@.*")


def read_page(text, args, spans):
    offset, limit = args.get("offset", 1), args.get("limit", len(text) + 1)
    if any(type(v) is not int or v < 1 for v in (offset, limit)):
        raise ValueError("offset 和 limit 必须为正整数，首行为 1")
    lines = text.splitlines(keepends=True)
    if offset > max(1, len(lines)):
        raise ValueError(f"起始行越界，共 {len(lines)} 行")
    # 在输出截断钩子之前分页，只记录真正返回给模型的原文范围。
    start = sum(map(len, lines[:offset - 1]))
    end = start
    rows = []
    size = 0
    for i in range(offset - 1, min(len(lines), offset - 1 + limit)):
        line = lines[i]
        row = f"{i + 1:4} │ " + line.removesuffix("\n")
        if size + len(row) + 1 > 3900:
            if not rows:
                raise ValueError(f"第 {offset} 行过长，无法整行返回，请用 Bash 查看")
            break
        rows.append(row)
        size += len(row) + 1
        end += len(line)
    # 合并相邻或重叠的区间，允许乱序续读。
    merged = []
    for lo, hi in sorted([*spans, (start, end)]):
        if merged and lo <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    spans[:] = merged
    if end < len(text):
        rows.append(f"（共 {len(lines)} 行，继续读取请用 offset={offset + len(rows)}）")
    return "\n".join(rows) or "（空文件）"


def replace_batch(text, args, spans):
    edits = args.get("edits")
    if "edits" not in args:
        edits = [{k: v for k, v in args.items() if k != "path"}]
    elif set(args) != {"path", "edits"}:
        raise ValueError("批量编辑只传 path 和 edits")
    if not isinstance(edits, list) or not edits:
        raise ValueError("edits 必须是非空数组")
    matches = []
    for i, item in enumerate(edits, 1):
        if not isinstance(item, dict) or item.keys() != PAIR.keys() or not all(
                isinstance(v, str) for v in item.values()):
            raise ValueError(f"第 {i} 项需要 old_string 和 new_string 字符串")
        old = item["old_string"].replace("\r\n", "\n")
        start = text.find(old)
        if not old or start < 0 or start != text.rfind(old):
            raise ValueError(f"第 {i} 项 old_string 必须唯一匹配，请增加上下文")
        end = start + len(old)
        if not any(lo <= start and end <= hi for lo, hi in spans):
            raise ValueError(f"第 {i} 项超出已读范围，请先 read 对应行")
        matches.append((start, end, item["new_string"].replace("\r\n", "\n")))
    parts = []
    pos = 0
    matches.sort()
    for start, end, new in matches:
        if start < pos:
            raise ValueError("替换范围重叠，请合并相邻修改")
        parts.extend((text[pos:start], new))
        pos = end
    # 每个替换完全落在某一个已读区间内。只平移后面的范围，不跨过未读空隙。
    updated = []
    shift = index = 0
    for lo, hi in spans:
        left = lo + shift
        while index < len(matches) and matches[index][1] <= hi:
            start, end, new = matches[index]
            shift += len(new) - (end - start)
            index += 1
        updated.append((left, hi + shift))
    return "".join(parts) + text[pos:], updated


def changes(before, after):
    rows = list(difflib.unified_diff(before.splitlines(True), after.splitlines(True), n=3))[2:]
    plus = sum(r.startswith("+") for r in rows)
    minus = sum(r.startswith("-") for r in rows)
    body = "".join(r if r.endswith("\n") else r + "\n\\ No newline at end of file\n" for r in rows)
    return f"+{plus} -{minus}\n{body}".rstrip("\n")


class Files:
    def __init__(self, cwd):
        self.root = Path(cwd).resolve()
        self.seen = {}

    def run(self, name, args):
        with _LOCK:
            return self._run(name, args)

    def _run(self, name, args):
        capture, verify = name == "_capture", name == "_evidence"
        if capture or verify:
            name = "read"
        if name not in NAMES:
            raise ValueError("未知文件工具")
        path = self.root / args["path"]
        if path.is_symlink() or not path.resolve().is_relative_to(self.root):
            raise ValueError("路径超出工作目录或为符号链接")
        path = path.resolve()
        if ".git" in (s.casefold() for s in path.relative_to(self.root).parts):
            raise ValueError("不允许操作 Git 内部文件")
        exists = path.exists()
        if exists and (not path.is_file() or path.stat().st_size > 1024 * 1024):
            raise ValueError("仅支持 1 MiB 以内的普通文本文件")
        if not exists and name != "write":
            raise FileNotFoundError(args["path"])
        raw = path.read_bytes() if exists else b""
        if b"\0" in raw:
            raise ValueError("不支持二进制文件")
        bom = b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b""
        if b"\r\n" in raw and b"\n" in raw.replace(b"\r\n", b"") and name != "read":
            raise ValueError("换行符混用，请先统一换行格式")
        before = raw.decode("utf-8-sig").replace("\r\n", "\n")
        digest = hashlib.sha256(raw).digest()
        seen, spans = self.seen.get(path, (None, []))
        if name == "read":
            if verify and args["version"] != digest.hex():
                raise ValueError("文件已变化，请重新 read")
            if seen != digest:
                spans = []
            page = read_page(before, args, spans)
            self.seen[path] = digest, spans
            if capture:
                count = sum(bool(re.match(r"^ *[0-9]+ │ ", line)) for line in page.splitlines())
                return page, digest.hex(), args.get("offset", 1), count
            return page
        if (exists and seen != digest) or (not exists and path in self.seen):
            self.seen.pop(path, None)
            raise ValueError("尚未读取或文件已变化，请先 read")
        if name == "edit":
            after, updated = replace_batch(before, args, spans)
        else:
            if exists and spans != [(0, len(before))]:
                raise ValueError("覆盖前请先 read 完整文件，局部修改请用 edit")
            after = args["content"].replace("\r\n", "\n")
        if exists and after == before:
            return "内容未变化"
        data = bom + (after.replace("\n", "\r\n") if b"\r\n" in raw else after).encode()
        if len(data) > 1024 * 1024 or b"\0" in data:
            raise ValueError("仅支持 1 MiB 以内的普通文本文件")
        result = changes(before, after)
        if not exists:
            with path.open("xb") as f:
                f.write(data)
        else:
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
                tmp = Path(f.name)
            try:
                tmp.write_bytes(data)
                tmp.chmod(stat.S_IMODE(path.stat().st_mode))
                if path.is_symlink() or path.read_bytes() != raw:
                    raise ValueError("文件已变化，请重新 read")
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)
        # 写入成功后才更新记录。换行或 BOM 规范化改变文本时，要求重新读取。
        if name == "edit" and data.decode("utf-8-sig").replace("\r\n", "\n") == after:
            self.seen[path] = hashlib.sha256(data).digest(), updated
        else:
            self.seen.pop(path, None)
        return result
