"""Provision a private, socket-only PostgreSQL cluster for synthetic tests."""

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import os
import signal
import subprocess
from tempfile import TemporaryDirectory, TemporaryFile
from time import monotonic, sleep


ADMIN = "alchemy_test_admin"
SERVER_ENV = {"PATH": os.defpath, "LC_ALL": "C"}


@dataclass(frozen=True)
class Cluster:
    binaries: Path
    socket: Path

    def sql(self, statement, *, role=ADMIN, variables=(), read_only=False, timeout=5):
        options = [option for name, value in variables for option in ("-v", f"{name}={value}")]
        env = {**SERVER_ENV, "PGOPTIONS": "-c default_transaction_read_only=on"} if read_only else SERVER_ENV
        result = subprocess.run(
            [self.binaries / "psql", "-XAtw", "-h", self.socket, "-U", role, "-d", "postgres",
             "-v", "ON_ERROR_STOP=1", *options],
            input=statement, text=True, capture_output=True, env=env, timeout=timeout, check=True,
        )
        return result.stdout.strip()


@contextmanager
def prepared_postgres(*, data_parent=None):
    binaries = Path(subprocess.check_output(["pg_config", "--bindir"], text=True).strip())
    with TemporaryDirectory(prefix="alchemy-pg-", dir="/tmp") as name, TemporaryFile() as log:
        directory = Path(name)
        socket = directory / "socket"
        socket.mkdir(mode=0o700)
        data = (directory if data_parent is None else data_parent) / "data"
        subprocess.run(
            [binaries / "initdb", "-D", data, "-U", ADMIN, "--auth-local=trust",
             "--auth-host=reject", "--no-locale", "--encoding=UTF8"],
            env=SERVER_ENV, stdout=log, stderr=subprocess.STDOUT, timeout=20, check=True,
        )
        yield Cluster(binaries, socket), data, log


@contextmanager
def running_postgres(cluster, data, log):
    with subprocess.Popen(
        [cluster.binaries / "postgres", "-D", data, "-c", "listen_addresses=",
         "-c", f"unix_socket_directories={cluster.socket}", "-c", "unix_socket_permissions=0700"],
        env=SERVER_ENV, stdout=log, stderr=subprocess.STDOUT,
    ) as server:
        try:
            deadline = monotonic() + 10
            while server.poll() is None and monotonic() < deadline:
                probe = subprocess.run(
                    [cluster.binaries / "pg_isready", "-h", cluster.socket, "-U", ADMIN,
                     "-d", "postgres", "-q"], env=SERVER_ENV, timeout=2,
                )
                if probe.returncode == 0:
                    break
                sleep(0.05)
            else:
                raise RuntimeError("Disposable PostgreSQL did not become ready")
            yield cluster
        finally:
            if server.poll() is None:
                server.send_signal(signal.SIGINT)
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=5)


@contextmanager
def disposable_postgres():
    with prepared_postgres() as (cluster, data, log), running_postgres(cluster, data, log):
        yield cluster
