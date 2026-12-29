"""上下文压缩：turn_start 钩子。上下文超过阈值时，把较早的消息交给模型总结成一段摘要；
原文存到 .sevolo/archives/ 下，摘要里写明路径，模型需要细节时可以自己 grep 找回。"""
import json
import os
import time
import uuid

from sevolo import ui

MAX_CONTEXT = int(os.getenv("SEVOLO_MAX_CONTEXT", "272000"))  # 上一次请求的输入 + 输出超过这个数就压缩
KEEP_RECENT = 6  # 最近几条消息保留原文
OUTPUT_BATCH = 16000  # 累积一批再缩短，避免每轮破坏前缀缓存


def request_history(messages):
    """只缩短发给模型的旧工具输出，保留本地原文、工具配对和最近两轮。"""
    if any((m.get("reasoning") or {}).get("api") == "anthropic" for m in messages):
        return messages  # 签名依赖原始上下文
    turns = [i for i, m in enumerate(messages) if m["role"] == "assistant" and m.get("tool_calls")]
    if len(turns) <= 2:
        return messages
    result = messages
    pending = []
    size = 0
    names = {}
    for i in range(turns[-2]):
        m = messages[i]
        if m["role"] == "assistant":
            names = {c["id"]: c["name"] for c in m.get("tool_calls") or []}
        if m["role"] != "tool":
            continue
        text = m.get("content")
        if not isinstance(text, str) or len(text) < 1200:
            continue
        name = names.get(m.get("tool_call_id"))
        if not ((name == "bash" and text.startswith("exit=0\n"))
                or (name == "read" and "│" in text[:20])
                or (name in ("edit", "write") and text.startswith("+"))):
            continue
        pending.append(i)
        size += len(text)
        if size >= OUTPUT_BATCH:
            if result is messages:
                result = messages.copy()
            for j in pending:
                body = messages[j]["content"]
                brief = body[:320] + f"\n[历史输出省略 {len(body)-640} 字符，按需重新查看]\n" + body[-320:]
                result[j] = dict(messages[j], content=brief)
            pending.clear()
            size = 0
    return result

SUMMARY_PROMPT = """把下面的对话记录压缩成一段摘要，后续对话会用这段摘要代替原文。必须保留：
1. 用户的原始要求和后来补充的要求，尽量用原话
2. 具体的值：数字、金额、文件路径、命令、报错信息、ID
3. 已经做完了什么、得出了什么结论、还剩什么没做
如果记录开头已经有一段之前的摘要，把它的内容也合并进来。只输出摘要本身。

对话记录：
"""


def find_cut(messages, keep):
    """返回切点下标 cut：messages[:cut] 拿去总结，messages[cut:] 保留原文。
    先取 len(messages) - keep；如果切点落在 tool 消息上就往前退，直到不是 tool 为止，
    这样 assistant 和它的工具结果总在同一边。没东西可压缩时返回 0。"""
    cut = len(messages) - keep
    while cut > 0 and messages[cut]["role"] == "tool":
        cut -= 1
    return max(cut, 0)


def strip_images(messages):
    """摘要用纯文本：base64 图片塞进去会让总结请求本身爆掉上下文，换成占位符。"""
    out = []
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            m = dict(m)
            m["content"] = [{"type": "text", "text": f"[图片 {b['media_type']}]"} if b["type"] == "image" else b
                            for b in content]
        out.append(m)
    return out


def drop_reasoning(messages, apis=None):
    """去掉消息里的思考内容。apis 为 None 时全部去掉，否则只去掉这些协议的。"""
    return [{k: v for k, v in m.items() if k != "reasoning"}
            if "reasoning" in m and (apis is None or m["reasoning"].get("api") in apis) else m
            for m in messages]


def summarize(agent, old):
    # 转成纯文本发过去：原始消息里有 tool_use，不带 tools 参数直接发，Anthropic 会拒绝。
    # 思考内容不参与总结（加密内容 / 签名对总结没用，只会撑大请求）
    text = json.dumps(strip_images(drop_reasoning(old)), ensure_ascii=False)
    from sevolo.runtime import operation

    with operation(getattr(agent, "current_task", None), "model"):
        reply = agent.provider.complete("你负责压缩对话记录。", [{"role": "user", "content": SUMMARY_PROMPT + text}], [])
    agent.add_usage(reply["usage"])
    return reply["text"]


def archive(agent, old):
    """被压缩掉的原文存成文件，返回路径。"""
    folder = agent.cwd / ".sevolo" / "archives"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex}.json"
    path.write_text(json.dumps(old, ensure_ascii=False, indent=2), encoding="utf-8")
    return path.as_posix()


def register(agent, on=None):
    def compact(step):
        if agent.context_tokens <= MAX_CONTEXT:
            return
        cut = find_cut(agent.messages,KEEP_RECENT)
        if cut == 0:
            return
        old = agent.messages[:cut]
        try:
            path = archive(agent, old)
            summary = summarize(agent, old)
        except Exception as exc:
            ui.error(f"上下文压缩失败，已保留原消息：{type(exc).__name__}")
            return
        # Anthropic 的 thinking 签名绑定了产生它时的全部前文，前面换成摘要后再回传会 400，所以保留下来的消息里去掉；
        # DeepSeek 的 reasoning_content 是明文、不校验前文，而且带 tools 时必须回传，留着
        kept = drop_reasoning(agent.messages[cut:], apis={"anthropic"})
        agent.messages = [{"role": "user", "source": "summary", "archive": path, "content": f"上下文已压缩，原会话存储在:{path} 摘要:{summary}"}] + kept
        ui.info(f"上下文已压缩：{len(old)} 条消息 → 摘要")

    (on or agent.on)("turn_start", compact)


def setup(ctx):
    register(ctx.agent, ctx.on)
    ctx.on("request_history", lambda messages: request_history(messages)
           if ctx.agent.config.get("compress_tool_history") is True else None)
