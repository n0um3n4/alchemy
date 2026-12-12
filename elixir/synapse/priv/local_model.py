"""Run the registered Synapse model on an isolated Linux CPU worker."""

import ctypes
import fcntl
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import resource
import selectors
import signal
import socket
import struct
import subprocess
import sys
from time import monotonic_ns


MODEL = "2e8040ceae7815abe0dcb3540b9995eaa1fa0d2ca9e797d0a635ae4433c68c2d"
ENGINE = "a00914f3d4ee0a1f3e287274c48a3358e5b0d7caeab92a9c91c74a95ba9a4803"
LIBRARIES = "70322d6f6c9957f6bef279259699dfd9e53094a2e3588b5b2bb359bd8d72d573"
CONTEXT = 256
MAX_ADDRESS_SPACE = 768 * 1024 * 1024
MAX_OUTPUT = 4096
DEADLINE_NS = 4_000_000_000
PR_SET_PDEATHSIG = 1
SIOCGIFFLAGS = 0x8913
IFF_UP = 1


def digest(file):
    if not file.is_file() or file.is_symlink():
        raise ValueError("unavailable")
    with file.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def verify(executable, weights):
    if not executable.is_absolute() or not weights.is_absolute():
        raise ValueError("unavailable")
    if weights.stat().st_size != 105_454_432 or digest(weights) != MODEL:
        raise ValueError("unavailable")
    libraries = sorted(executable.parent.glob("*.so"))
    if len(libraries) != 13 or any(path.stat().st_size > 5 * 1024 * 1024 for path in [executable, *libraries]):
        raise ValueError("unavailable")
    manifest = "".join(f"{p.name} {digest(p)}\n" for p in libraries)
    if digest(executable) != ENGINE or sha256(manifest.encode()).hexdigest() != LIBRARIES:
        raise ValueError("unavailable")


def emit(event, **fields):
    print(json.dumps({"event": event, **fields}, separators=(",", ":")), flush=True)


def isolated_network():
    if [name for _, name in socket.if_nameindex()] != ["lo"]:
        return False
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as observer:
        flags = fcntl.ioctl(observer, SIOCGIFFLAGS, struct.pack("16sH22x", b"lo", 0))
        return struct.unpack_from("H", flags, 16)[0] & IFF_UP == 0


def kill(pid):
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def launch(executable, weights, count, stress):
    if count not in (1, 2):
        raise ValueError("unavailable")
    parent = os.getpid()
    libc = ctypes.CDLL(None)

    def constrain():
        # PR_SET_PDEATHSIG covers abrupt loss of the Python process.
        if libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != parent:
            os._exit(125)
        resource.setrlimit(resource.RLIMIT_AS, (MAX_ADDRESS_SPACE, MAX_ADDRESS_SPACE))
        resource.setrlimit(resource.RLIMIT_CPU, (4, 4))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    prefix = []
    if not isolated_network():
        prefix = ["/usr/bin/unshare", "--user", "--map-current-user", "--net", "--"]
    prompt = f"Inventory has {count} stock reservations. Answer with one digit. How many reservations? Answer:"
    flags = ["--grammar", "root ::= [0-9]"]
    if stress:
        flags = ["--grammar", 'root ::= "x"+', "--ignore-eos"]
        prompt = "Repeat the letter x:"
    return subprocess.Popen(
        [*prefix, executable, "--model", weights, "--ctx-size", str(CONTEXT),
         "--n-predict", "128" if stress else "4", "--threads", "2", "--n-gpu-layers", "0",
         "--no-conversation", "--simple-io", "--no-display-prompt", "--temp", "0", "--seed", "42",
         *flags, "--prompt", prompt],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={"LANG": "C", "PATH": "/usr/bin:/bin", "OMP_NUM_THREADS": "2"},
        cwd=executable.parent, preexec_fn=constrain,
    )


def observe(process, start):
    output = bytearray()
    first_token = None
    cancel_at = None
    stop_reason = None
    def collect(chunk):
        nonlocal first_token
        output.extend(chunk)
        if first_token is None and chunk.strip():
            first_token = (monotonic_ns() - start) // 1000
            emit("first_token", ttft_us=first_token)

    with selectors.DefaultSelector() as selector:
        selector.register(sys.stdin, selectors.EVENT_READ, "control")
        selector.register(process.stdout, selectors.EVENT_READ, "model")
        while True:
            for key, _ in selector.select(0.025):
                if key.data == "control":
                    os.read(key.fd, 1)
                    selector.unregister(key.fileobj)
                    cancel_at = monotonic_ns()
                    stop_reason = "cancelled"
                    kill(process.pid)
                else:
                    chunk = os.read(key.fd, MAX_OUTPUT)
                    if not chunk:
                        selector.unregister(key.fileobj)
                    collect(chunk)

            if stop_reason is None and (len(output) > MAX_OUTPUT or monotonic_ns() - start > DEADLINE_NS):
                stop_reason = "limit"
                kill(process.pid)

            pid, status, resources = os.wait4(process.pid, os.WNOHANG)
            if pid:
                process.returncode = os.waitstatus_to_exitcode(status)
                os.set_blocking(process.stdout.fileno(), False)
                try:
                    collect(os.read(process.stdout.fileno(), MAX_OUTPUT))
                except BlockingIOError:
                    pass
                elapsed = (monotonic_ns() - cancel_at) // 1000 if cancel_at is not None else None
                return output, first_token, elapsed, stop_reason, resources.ru_maxrss


def run(executable, weights, count, stress):
    start = monotonic_ns()
    with launch(executable, weights, count, stress) as process:
        try:
            emit("started", pid=process.pid)
            output, first, cancel_us, stopped, rss = observe(process, start)
        finally:
            if process.returncode is None:
                process.kill()

        match = re.fullmatch(rb"([0-9])(?: \[end of text\])?", bytes(output).strip())
        succeeded = (process.returncode == 0 and first is not None and match and stopped is None
                     and not stress and len(output) <= MAX_OUTPUT)
        emit("finished", state="succeeded" if succeeded else stopped or "exited",
             value=int(match[1]) if succeeded else None,
             returncode=process.returncode, model_sha256=MODEL, engine_sha256=ENGINE,
             context=CONTEXT, address_space_bytes=MAX_ADDRESS_SPACE, peak_rss_kib=rss,
             ttft_us=first, cancellation_us=cancel_us)


def main(args):
    mode, binary, model, *rest = args
    executable = Path(binary)
    weights = Path(model)
    verify(executable, weights)
    if mode == "verify" and not rest:
        emit("verified", model_sha256=MODEL)
    elif mode == "count" and rest in (["1"], ["2"]):
        run(executable, weights, int(rest[0]), False)
    elif mode == "stress" and not rest:
        run(executable, weights, 1, True)
    else:
        raise ValueError("unavailable")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, ValueError, subprocess.SubprocessError):
        emit("unavailable")
        sys.exit(1)
