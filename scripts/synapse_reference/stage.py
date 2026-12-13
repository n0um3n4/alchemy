"""Collect the pinned runtime and the host kernel modules for a private benchmark."""

import gzip
import lzma
from pathlib import Path
import shutil
import subprocess


def copy(source, output):
    output.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, output)


def required(name):
    path = shutil.which(name)
    if path is None:
        raise RuntimeError(f"Missing benchmark prerequisite: {name}")
    return Path(path)


def libraries(program):
    result = subprocess.run(["ldd", program], text=True, capture_output=True, timeout=15)
    if result.returncode and "not a dynamic executable" not in result.stderr:
        result.check_returncode()
    for line in result.stdout.splitlines():
        columns = line.split()
        if len(columns) >= 3 and columns[1] == "=>":
            if columns[2] == "not":
                raise RuntimeError(f"Missing dynamic library for {program.name}: {columns[0]}")
            yield Path(columns[2])
        elif columns and columns[0].startswith("/"):
            yield Path(columns[0])


def module_bytes(path):
    if path.suffix == ".xz":
        return lzma.decompress(path.read_bytes())
    if path.suffix == ".zst":
        return subprocess.check_output(["zstd", "-dc", path], timeout=20)
    if path.suffix == ".gz":
        return gzip.decompress(path.read_bytes())
    return path.read_bytes()


def stage_init(directory):
    boot = directory / "initramfs"
    for name in ("bin", "dev", "proc", "sys", "run", "tmp", "lab", "identity", "etc",
                 "usr/bin", "usr/lib", "pgdata", "modules"):
        (boot / name).mkdir(parents=True, exist_ok=True)
    busybox = required("busybox")
    copy(busybox, boot / "bin/busybox")
    for library in libraries(busybox):
        copy(library, boot / library.relative_to("/"))
    commands = (
        "sh", "env", "mount", "umount", "sleep", "ip", "insmod", "mkdir", "cat", "chmod", "chown",
        "grep", "cut", "head", "tail", "touch", "mkfifo", "readlink", "dirname", "setsid", "sync", "poweroff",
        "ln", "cp", "basename",
    )
    for name in commands:
        (boot / "bin" / name).symlink_to("busybox")
    (boot / "usr/bin/env").symlink_to("/bin/busybox")
    modules = dict.fromkeys(
        Path(line.split()[1])
        for name in ("9pnet_virtio", "9p", "virtio_net", "virtio_blk", "ext4")
        for line in subprocess.check_output(["modprobe", "--show-depends", name], text=True, timeout=20).splitlines()
        if line.startswith("insmod ")
    )
    names = []
    for source in modules:
        name = source.name if source.suffix == ".ko" else source.stem
        (boot / "modules" / name).write_bytes(module_bytes(source))
        names.append(f"/modules/{name}\n")
    (boot / "modules.lst").write_text("".join(names), encoding="ascii")
    copy(Path(__file__).with_name("guest-init.sh"), boot / "init")
    (boot / "init").chmod(0o755)
    (boot / "etc/passwd").write_text("root:x:0:0:root:/run:/bin/sh\nlab:x:1000:1000:lab:/run:/bin/sh\n")
    (boot / "etc/group").write_text("root:x:0:\nlab:x:1000:\n")
    copy(Path("/usr/share/zoneinfo/Etc/UTC"), boot / "usr/share/zoneinfo/Etc/UTC")
    (boot / "usr/share/zoneinfo/UTC").symlink_to("Etc/UTC")
    paths = b"\x00".join(str(path.relative_to(boot)).encode() for path in sorted(boot.rglob("*"))) + b"\x00"
    archive = subprocess.check_output(
        ["cpio", "--quiet", "-0", "-o", "-H", "newc", "--owner=0:0"], cwd=boot, input=paths, timeout=30,
    )
    (directory / "initramfs.cpio.gz").write_bytes(gzip.compress(archive, mtime=0))


def stage_runtime(directory, executable):
    lab = directory / "lab"
    otp = Path(subprocess.check_output(
        ["erl", "-noshell", "-eval", 'io:format("~s", [code:root_dir()]), halt().'], text=True, timeout=15,
    ))
    if (otp / "releases/27/OTP_VERSION").read_text().strip() != "27.3.4.21":
        raise RuntimeError("The reference guest requires the pinned OTP 27.3.4.21 runtime")
    postgres_version = subprocess.check_output(["pg_config", "--version"], text=True, timeout=10)
    if not postgres_version.startswith("PostgreSQL 18."):
        raise RuntimeError("The guest startup paths require PostgreSQL 18")
    shutil.copytree(otp, lab / "otp", symlinks=False)
    copy(executable, lab / "synapse")
    pg = Path(subprocess.check_output(["pg_config", "--bindir"], text=True, timeout=10).strip())
    pg_lib = Path(subprocess.check_output(["pg_config", "--pkglibdir"], text=True, timeout=10).strip())
    pg_share = Path(subprocess.check_output(["pg_config", "--sharedir"], text=True, timeout=10).strip())
    shutil.copytree(pg_share, lab / "pgsql/share")
    extensions = [pg_lib / name for name in ("plpgsql.so", "dict_snowball.so")]
    tools = [required(name) for name in ("socat", "setpriv", "ping", "locale")]
    postgres_tools = [pg / name for name in ("postgres", "initdb", "pg_isready")]
    for library in extensions:
        copy(library, lab / "pgsql/lib" / library.name)
    for tool in tools:
        copy(tool, lab / "bin" / tool.name)
    for tool in postgres_tools:
        copy(tool, lab / "pgsql/bin" / tool.name)
    programs = [
        *tools, *postgres_tools, *extensions, *otp.glob("erts-*/bin/beam.smp"),
        *otp.glob("erts-*/bin/escript"), *otp.glob("erts-*/bin/erlexec"), *otp.glob("lib/crypto-*/priv/lib/*.so"),
    ]
    for library in set(library for program in programs for library in libraries(program)):
        copy(library, lab / "libs" / library.name)
