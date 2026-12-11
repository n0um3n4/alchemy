"""Run the Synapse integration suite against a disposable socket-only cluster."""

from pathlib import Path
import os
import shlex
import subprocess
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parent


def main():
    binaries = Path(subprocess.check_output(["pg_config", "--bindir"], text=True).strip())
    local_env = {name: value for name, value in os.environ.items() if not name.startswith("PG")}

    with TemporaryDirectory(prefix="alchemy-synapse-") as directory:
        scratch = Path(directory)
        data = scratch / "db"
        socket = scratch / "socket"
        socket.mkdir(mode=0o700)

        def pg(program, *args):
            subprocess.run([binaries / program, *args], check=True, env=local_env)

        pg("initdb", "-D", data, "-U", "synapse_test", "-A", "trust", "--no-locale", "--encoding=UTF8")
        options = f"-c listen_addresses='' -c unix_socket_directories={shlex.quote(str(socket))}"
        pg("pg_ctl", "-D", data, "-l", scratch / "postgres.log", "-o", options, "-w", "start")
        try:
            pg("psql", "-X", "-h", socket, "-U", "synapse_test", "-d", "postgres",
               "-v", "ON_ERROR_STOP=1", "-f", ROOT / "priv/submissions.sql")
            subprocess.run(
                ["mix", "test", "--warnings-as-errors"], cwd=ROOT, check=True,
                env={**local_env, "MIX_ENV": "test", "ALCHEMY_SYN_TEST_SOCKET": str(socket)},
            )
        finally:
            pg("pg_ctl", "-D", data, "-m", "immediate", "-w", "stop")


if __name__ == "__main__":
    main()
