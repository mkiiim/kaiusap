"""`python -m installer`, as `./install.sh` runs it."""
import sys

from kaiusap import system

from .context import Context, Terminal, windows_streams
from .flow import main


def run():
    if system.WINDOWS:
        windows_streams()
    terminal = Terminal()
    ctx = Context(ask=terminal.ask, interactive=terminal.interactive)
    return main(sys.argv[1:], ctx)


if __name__ == "__main__":
    sys.exit(run())
