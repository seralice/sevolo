from .measure import measure


def setup(ctx):
    ctx.tool(
        {
            "name": "text_width",
            "description": "Measure the display width of a single line in terminal columns.",
            "parameters": {
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
        },
        lambda args: measure(args["text"]),
    )
    ctx.command("width", measure, "计算一行文本占用的终端列数")
    ctx.ui.badge(lambda: "列宽")
