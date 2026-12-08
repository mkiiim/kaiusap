"""Dispatch hooks before importing the CLI."""
import sys


def main():
    if sys.argv[1:2] == ["hook"]:
        from .hooks import main as hook_main
        return hook_main(sys.argv[2:])
    if sys.argv[1:2] == ["mcp"]:
        from .mcp import main as mcp_main
        return mcp_main(sys.argv[2:])
    from . import system
    if system.WINDOWS:
        # Windows reads and writes a pipe in the locale's code page, which can't hold every character a
        # message may; the sessions that run kaiusap read and write UTF-8.
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8")
    from .cli import main as cli_main
    return cli_main(sys.argv[1:])
