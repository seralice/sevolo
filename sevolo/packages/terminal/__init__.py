"""Bundled interactive terminal frontend."""
from sevolo import ui


def run(agent, run_one):
    from sevolo.repl import Repl

    ui.clear()
    agent.stream_sink = ui.Stream()
    Repl(agent, run_one).run()


def setup(ctx):
    ctx.ui.frontend("terminal", run)
