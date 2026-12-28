def render(event):
    count = event["state"] or 0
    if event["type"] == "start":
        return {"text": "沙箱演示 · 输入 note 读取 note.txt，输入 ? 查看帮助。", "prompt": "消息"}
    if event["type"] == "input":
        if event["line"] == "?":
            return {"action": "continue", "text": "普通文本会原样回显，输入 /exit 退出。"}
        return {"action": "submit"}
    count += int(event["ok"])
    return {"state": count, "prompt": f"已完成 {count} 条"}
