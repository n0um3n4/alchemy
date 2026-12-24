"""Check local SYN-3.2 prerequisites without staging packages or starting guests."""
import argparse
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess


MINIMUM = {"logical_cpus": 12, "available_memory_bytes": 22 * 1024**3,
           "free_scratch_bytes": 512 * 1024**2}
TOOLS = ("busybox", "cpio", "erl", "findmnt", "ip", "ldd", "locale", "lsblk", "mkfs.ext4",
         "modprobe", "openssl", "pg_config", "ping", "qemu-system-x86_64", "setpriv", "socat",
         "systemd-run", "taskset", "unshare")
MODULES = ("9pnet_virtio", "9p", "virtio_net", "virtio_blk", "ext4")


def query(*command):
    try:
        return subprocess.check_output(command, stderr=subprocess.DEVNULL, timeout=10, text=True).strip()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None


def available_bytes(meminfo):
    match = re.search(r"^MemAvailable:[ \t]+([0-9]+)[ \t]+kB$", meminfo, re.MULTILINE)
    return int(match[1]) * 1024 if match else None


def shortfalls(readings):
    return [name for name, size in MINIMUM.items() if readings[name] is None or readings[name] < size]


def ssd(scratch):
    source = query("findmnt", "-n", "-o", "SOURCE", "--target", scratch)
    if not source or not source.startswith("/dev/"):
        return False
    return query("lsblk", "-dn", "-o", "ROTA", source.partition("[")[0]) == "0"


def check(scratch):
    if platform.system() != "Linux":
        return {"ready": False, "blockers": ["linux_x86_64"]}
    try:
        memory = available_bytes(Path("/proc/meminfo").read_text(encoding="ascii"))
    except OSError:
        memory = None
    try:
        free = shutil.disk_usage(scratch).free if scratch.is_dir() else None
    except OSError:
        free = None
    readings = {"logical_cpus": len(os.sched_getaffinity(0)), "available_memory_bytes": memory,
                "free_scratch_bytes": free}
    missing = [tool for tool in TOOLS if not shutil.which(tool)]
    modules = [query("modprobe", "--show-depends", name) for name in MODULES]
    if any(".ko.zst" in (deps or "") for deps in modules) and not shutil.which("zstd"):
        missing.append("zstd")
    otp = query("erl", "-no_dot_erlang", "-noshell", "+S", "1", "-eval",
                'Path = filename:join([code:root_dir(), "releases", "27", "OTP_VERSION"]), '
                'case file:read_file(Path) of {ok, V} -> io:put_chars(V); _ -> ok end, halt().')
    checks = {
        "linux_x86_64": platform.machine() == "x86_64",
        "scratch_writable": scratch.is_dir() and os.access(scratch, os.W_OK | os.X_OK),
        "scratch_ssd": ssd(scratch),
        "kvm": os.access("/dev/kvm", os.R_OK | os.W_OK),
        "tun": os.access("/dev/net/tun", os.R_OK | os.W_OK),
        "kernel": os.access(Path("/boot") / f"vmlinuz-{platform.release()}", os.R_OK),
        "modules": all(deps is not None for deps in modules),
        "otp": otp == "27.3.4.21",
        "postgresql": (query("pg_config", "--version") or "").startswith("PostgreSQL 18."),
        "user_manager": bool(query("systemctl", "--user", "show", "--property=Version", "--value")),
        "namespaces": query("unshare", "--user", "--map-root-user", "--net", "--pid", "--fork",
                            "--mount-proc", "--kill-child", "/bin/true") == "",
        "tools": not missing,
    }
    blockers = shortfalls(readings) + [key for key, ok in checks.items() if not ok]
    return {"ready": not blockers, "blockers": blockers, "missing_tools": missing, "minimum": MINIMUM,
            "available": readings, "checks": checks}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-scratch", type=Path, default=Path("/tmp"))
    result = check(parser.parse_args().database_scratch.resolve())
    print(json.dumps(result, indent=2, sort_keys=True))
    raise SystemExit(0 if result["ready"] else 1)
