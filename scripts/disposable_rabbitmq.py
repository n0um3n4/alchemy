"""Start RabbitMQ in a disposable PID and network namespace for ACKcident."""

from base64 import b64encode
from contextlib import closing, contextmanager
from dataclasses import dataclass
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory, TemporaryFile
from time import monotonic, sleep


PORT = 5672
METRICS_PORT = 15672
COOKIE = "alchemy_ack_disposable"


@dataclass(frozen=True)
class Broker:
    port: int

    def queues(self):
        credential = b64encode(b"guest:guest").decode("ascii")
        with closing(HTTPConnection("127.0.0.1", METRICS_PORT, timeout=3)) as http:
            http.request("GET", "/api/queues/alchemy_ack_lab?disable_stats=true",
                         headers={"Authorization": f"Basic {credential}"})
            response = http.getresponse()
            assert response.status == 200, response.status
            return {entry["name"] for entry in json.loads(response.read(65_536))}


def verify_namespace(outer_network):
    if os.getpid() != 1 or Path("/proc/self/ns/net").stat().st_ino == outer_network:
        raise RuntimeError("The broker test needs a fresh PID and network namespace")
    links = json.loads(subprocess.check_output(["ip", "-json", "link", "show"], text=True))
    if [link["ifname"] for link in links] != ["lo"]:
        raise RuntimeError("The broker namespace must contain only loopback")
    if "UP" not in links[0]["flags"]:
        subprocess.run(["ip", "link", "set", "lo", "up"], check=True)


@contextmanager
def disposable_rabbitmq(distribution, outer_network):
    verify_namespace(outer_network)
    executable = distribution.resolve() / "sbin/rabbitmq-server"
    with TemporaryDirectory(prefix="alchemy-rabbitmq-lab-", dir="/tmp") as name, TemporaryFile() as log:
        directory = Path(name)
        config = directory / "rabbitmq.conf"
        config.write_text(
            f"listeners.tcp.1 = 127.0.0.1:{PORT}\n"
            "distribution.listener.interface = 127.0.0.1\n"
            "default_vhost = alchemy_ack_lab\n"
            "management.tcp.ip = 127.0.0.1\n"
            f"management.tcp.port = {METRICS_PORT}\n"
            "log.console = true\n"
            "log.file = false\n",
            encoding="utf8",
        )
        enabled_plugins = directory / "enabled_plugins"
        enabled_plugins.write_text("[rabbitmq_management].\n", encoding="ascii")
        environment = {
            "PATH": os.environ.get("PATH", os.defpath),
            "LC_ALL": "C.UTF-8",
            "ERL_EPMD_ADDRESS": "127.0.0.1",
            "RABBITMQ_CONF_ENV_FILE": str(directory / "rabbitmq-env.conf"),
            "RABBITMQ_CONFIG_FILE": str(config),
            "RABBITMQ_ENABLED_PLUGINS_FILE": str(enabled_plugins),
            "RABBITMQ_LOG_BASE": str(directory / "logs"),
            "RABBITMQ_MNESIA_BASE": str(directory / "mnesia"),
            "RABBITMQ_NODENAME": "alchemy_ack@localhost",
            "RABBITMQ_PID_FILE": str(directory / "rabbitmq.pid"),
            "RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS": f"+S 2:2 -setcookie {COOKIE}",
        }
        with subprocess.Popen(
            [executable], cwd=directory, env=environment, stdout=log, stderr=subprocess.STDOUT,
        ) as broker:
            try:
                deadline = monotonic() + 30
                while broker.poll() is None and monotonic() < deadline:
                    try:
                        with socket.create_connection(("127.0.0.1", PORT), timeout=0.3):
                            break
                    except OSError:
                        sleep(0.10)
                else:
                    log.seek(max(0, log.tell() - 4_000))
                    raise RuntimeError(log.read().decode(errors="replace"))
                yield Broker(PORT)
            finally:
                if broker.poll() is None:
                    broker.terminate()
                    try:
                        broker.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        broker.kill()
                        broker.wait(timeout=5)
