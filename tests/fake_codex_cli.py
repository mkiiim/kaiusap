"""The fake `codex` program's body, as `fake_codex` writes it (tests/fake_program.py).

`daemon version` prints the configured JSON and exits with the configured code; `app-server proxy --sock P`
carries stdin and stdout to the fake daemon, whose TCP port is written in the file at P.
"""
import json
import os
import socket
import sys
import threading


def proxy(path):
    try:
        with open(path, encoding="utf-8") as file:
            port = int(file.read())
        connection = socket.create_connection(("127.0.0.1", port), timeout=5)
    except (OSError, ValueError):
        return 1
    connection.settimeout(None)
    stdin, stdout = sys.stdin.buffer.raw, sys.stdout.buffer.raw

    def to_daemon():
        try:
            while data := stdin.read(65536):
                connection.sendall(data)
        except OSError:
            pass
        try:
            connection.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    sender = threading.Thread(target=to_daemon, daemon=True)
    sender.start()
    try:
        while data := connection.recv(65536):
            stdout.write(data)
    except OSError:
        pass
    sender.join()  # like codex's proxy: it exits once its input has ended
    return 0


def main(config_path, args):
    with open(config_path, encoding="utf-8") as file:
        config = json.load(file)
    if config["fail_if"] and os.path.exists(config["fail_if"]):
        return 1
    if config["env_file"]:
        with open(config["env_file"], "w", encoding="utf-8") as file:
            file.writelines(f"{key}={value}\n" for key, value in os.environ.items())
    if args[:2] == ["app-server", "proxy"] and "--sock" in args:
        return proxy(args[args.index("--sock") + 1])
    sys.stdout.write(config["payload"] + "\n")
    return config["exit_code"]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2:]))
