"""Keyless, local provider. Only the 'note' input requests the named file."""

from .screen import render


def setup(ctx):
    def echo(request):
        message = request["messages"][-1]["content"]
        if message == "note":
            return ctx.request("read:note.txt")
        return "回声 · " + str(message)

    ctx.provider("box-echo", echo)
    ctx.ui.frontend("box-ui", render)
