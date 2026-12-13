"""Record the resources available to an isolated qualification workload."""

import os
from pathlib import Path
import platform


def runner_configuration():
    group = next((line[3:] for line in Path("/proc/self/cgroup").read_text().splitlines()
                  if line.startswith("0::")), None)
    limits = {}
    if group is not None:
        directory = Path("/sys/fs/cgroup") / group.lstrip("/")
        for name in ("memory.max", "memory.swap.max"):
            field = directory / name
            if field.exists():
                value = field.read_text().strip()
                limits[name] = int(value) if value != "max" else None
    return {
        "kernel": platform.release(),
        "cpu_affinity": sorted(os.sched_getaffinity(0)),
        "host_memory_bytes": os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"),
        "cgroup_limits_bytes": limits,
    }
