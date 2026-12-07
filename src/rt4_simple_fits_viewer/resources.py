"""Process-local admission for incremental memory and scratch allocations."""

from dataclasses import dataclass
from math import ceil
import os
from pathlib import Path
import re
from shutil import disk_usage
from tempfile import gettempdir
from threading import Lock

import psutil

from .datasets import ViewerError

MiB = 1024 ** 2


@dataclass(frozen=True)
class Hardware:
    total_memory: int | None
    available_memory: int | None
    rss: int | None
    memory_limit: int | None
    memory_headroom: int | None
    temp_free: int | None
    temp_in_memory: bool
    cpus: float | None
    address_limit: int | None = None
    address_headroom: int | None = None


def read_number(path):
    try:
        # v1 uses a page-aligned LONG_MAX sentinel.
        number = int(path.read_text().strip())
        return number if 0 <= number < 2 ** 60 else None
    except (OSError, ValueError):
        return None


def cgroup_dirs(proc=Path("/proc/self")):
    """Locate the applicable controller directories and their visible ancestors."""
    try:
        membership = [line.split(":", 2) for line in (proc / "cgroup").read_text().splitlines()]
        mounts = (proc / "mountinfo").read_text().splitlines()
    except OSError:
        return
    for line in mounts:
        left, right = line.split(" - ", 1)
        fields, (kind, _, options) = left.split(), right.split()
        if kind not in ("cgroup", "cgroup2"):
            continue
        root, mount = (Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), p)) for p in fields[3:5])
        for _, controllers, directory in membership:
            applicable = set(controllers.split(",")) & set(options.split(",")) & {"memory", "cpu"}
            if kind == "cgroup2" and not controllers:
                applicable = {"memory", "cpu"}
            if not applicable:
                continue
            path = Path(directory)
            if path.is_relative_to(root):
                path = mount / path.relative_to(root)
            else:
                # A private cgroup namespace can report a path relative to the mount.
                path = mount / directory.lstrip("/")
            while path.is_relative_to(mount):
                yield kind, applicable, path
                if path == mount:
                    break
                path = path.parent


def group_resources(groups):
    limits, free, cpus = [], [], []
    for kind, controllers, path in groups:
        if "memory" in controllers:
            bound = read_number(path / ("memory.max" if kind == "cgroup2" else "memory.limit_in_bytes"))
            if bound is not None:
                used = read_number(path / ("memory.current" if kind == "cgroup2" else "memory.usage_in_bytes"))
                limits.append(bound)
                free.append(None if used is None else max(0, bound - used))
        if "cpu" in controllers:
            try:
                if kind == "cgroup2":
                    quota, period = map(int, (path / "cpu.max").read_text().split())
                else:
                    quota, period = (read_number(path / name) for name in ("cpu.cfs_quota_us", "cpu.cfs_period_us"))
                if quota and period:
                    cpus.append(quota / period)
            except (OSError, ValueError):
                pass
    return min(limits, default=None), min(free, default=None) if None not in free else None, min(cpus, default=None)


def hardware_detector():
    """Cache mount topology, sample capacity on each admission."""
    groups = tuple(cgroup_dirs())
    scratch = Path(gettempdir()).resolve()
    try:
        mounts = [p for p in psutil.disk_partitions(all=True) if scratch.is_relative_to(p.mountpoint)]
        mount = max(mounts, key=lambda p: len(p.mountpoint), default=None)
        in_memory = mount is None or mount.fstype in {"tmpfs", "ramfs"}
    except (psutil.Error, OSError):
        # If the filesystem type is unknown, charge scratch to memory as well.
        in_memory = True
    process = psutil.Process()

    def detect():
        try:
            memory = psutil.virtual_memory()
        except (psutil.Error, OSError, ValueError, NotImplementedError):
            memory = None
        try:
            usage = process.memory_info()
        except (psutil.Error, OSError, NotImplementedError):
            usage = None
        try:
            temp_free = disk_usage(scratch).free
        except OSError:
            temp_free = None
        try:
            cpus = len(process.cpu_affinity())
        except (AttributeError, psutil.Error, OSError, NotImplementedError):
            cpus = os.cpu_count()
        limit, headroom, quota = group_resources(groups)
        if quota is not None:
            cpus = min(cpus, quota) if cpus else quota
        address_limit = address_headroom = None
        try:
            import resource
            cap, _ = resource.getrlimit(resource.RLIMIT_AS)
            if cap != resource.RLIM_INFINITY:
                address_limit = cap
                if usage is not None:
                    address_headroom = max(0, cap - usage.vms)
        except (ImportError, AttributeError, OSError, ValueError):
            pass
        return Hardware(
            memory.total if memory else None, memory.available if memory else None,
            usage.rss if usage else None, limit, headroom, temp_free, in_memory, cpus,
            address_limit, address_headroom,
        )

    return detect


def readable_bytes(count):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if count < 1024 or unit == "TiB":
            return f"{count:.1f} {unit}" if unit != "B" else f"{count} B"
        count /= 1024


class ResourceError(ViewerError):
    def __init__(self, resource, required, available, reserved, capacity):
        contention = bool(reserved and capacity is not None and required <= capacity and required > available)
        reason = "The estimate exceeds the configured or hardware capacity. Choose a smaller operation or increase the available capacity." if capacity is not None and required > capacity else ""
        if contention:
            reason = "Other active operations are using capacity. Try again when they finish."
        elif not reason:
            reason = "Free space or memory, close a dataset, or choose a smaller operation."
        amount = readable_bytes(available) if available is not None else "unavailable"
        active = f" Other active operations hold {readable_bytes(reserved)}." if reserved and not contention else ""
        super().__init__(
            "resource_busy" if contention else "insufficient_resources",
            f"Insufficient {resource}. Estimated requirement {readable_bytes(required)}, "
            f"available capacity {amount}.{active} {reason}", 503,
        )
        self.details = {"resource": resource, "required_bytes": required, "available_bytes": available,
                        "reserved_bytes": reserved, "contention": contention}


class Admission:
    def __init__(self, config):
        self.measure = config.get("RESOURCE_MEASURE") or hardware_detector()
        self.memory_reserve = config["RESOURCE_MEMORY_RESERVE"]
        self.memory_fraction = config["RESOURCE_MEMORY_RESERVE_FRACTION"]
        self.temp_reserve = config["RESOURCE_TEMP_RESERVE"]
        self.factor = config["RESOURCE_ESTIMATE_FACTOR"]
        self.memory_budget = config["RESOURCE_MEMORY_BUDGET"]
        self.temp_budget = config["RESOURCE_TEMP_BUDGET"]
        self.limits = {key: config[name] for key, name in (
            ("upload", "UPLOAD_CONCURRENCY"), ("load", "FITS_CONCURRENT_LOADS"),
            ("science", "SCIENCE_CONCURRENCY"), ("export", "EXPORT_CONCURRENCY"),
        )}
        amounts = (self.memory_reserve, self.temp_reserve, self.memory_budget, self.temp_budget, *self.limits.values())
        if not (0 <= self.memory_fraction < 1 and 1 <= self.factor < float("inf")) or any(
            value is not None and value < 0 for value in amounts
        ):
            raise ValueError("Invalid resource safety margins or budgets")
        self.lock = Lock()
        self.active = {}

    def begin(self, operation, *, memory=0, temp=0):
        ticket = Reservation(self, operation)
        self.resize(ticket, memory, temp)
        return ticket

    def resize(self, ticket, memory, temp):
        with self.lock:
            if ticket.closed:
                raise RuntimeError("Resource reservation already closed")
            others = [entry for entry in self.active if entry is not ticket]
            limit = self.limits[ticket.operation]
            if limit is not None and sum(entry.operation == ticket.operation for entry in others) >= limit:
                raise ViewerError("operation_busy", f"All {limit} configured {ticket.operation} slots are in use. "
                                  "Try again when an active operation finishes.", 503)
            hw = self.measure()
            effective = min((n for n in (hw.total_memory, hw.memory_limit) if n is not None), default=None)
            margin = max(self.memory_reserve, int((effective or 0) * self.memory_fraction))
            free = hw.available_memory
            if hw.memory_limit is not None:
                free = min(free, hw.memory_headroom) if None not in (free, hw.memory_headroom) else None
            if hw.address_limit is not None:
                free = min(free, hw.address_headroom) if None not in (free, hw.address_headroom) else None
            if free is not None:
                free = max(0, free - margin)
                if self.memory_budget is not None:
                    free = min(free, self.memory_budget)
            scratch = None if hw.temp_free is None else max(0, hw.temp_free - self.temp_reserve)
            if scratch is not None and self.temp_budget is not None:
                scratch = min(scratch, self.temp_budget)
            disk_need = ceil(temp * self.factor)
            ram_need = ceil(memory * self.factor) + (disk_need if hw.temp_in_memory else 0)
            for name, need, available, committed, maxima in (
                ("temporary storage", disk_need, scratch, sum(entry.temp for entry in others), (self.temp_budget,)),
                ("memory", ram_need, free, sum(entry.memory for entry in others),
                 (self.memory_budget, None if effective is None else max(0, effective - margin),
                  None if hw.address_limit is None else max(0, hw.address_limit - margin))),
            ):
                left = None if available is None else max(0, available - committed)
                if need and (left is None or need > left):
                    maximum = min((value for value in maxima if value is not None), default=None)
                    # Compare against live unreserved capacity to identify contention.
                    ceiling = available if left is not None and need <= available else None
                    if maximum is not None and need > maximum:
                        ceiling = maximum
                    raise ResourceError(name, need, left, committed, ceiling)
            ticket.memory, ticket.temp = ram_need, disk_need
            self.active[ticket] = None


class Reservation:
    def __init__(self, admission, operation):
        self.admission = admission
        self.operation = operation
        self.memory = self.temp = 0
        self.closed = False

    def resize(self, *, memory=0, temp=0):
        self.admission.resize(self, memory, temp)

    def materialized(self):
        # Subsequent probes see these pages/blocks in live usage.
        with self.admission.lock:
            self.memory = self.temp = 0

    def close(self):
        with self.admission.lock:
            self.closed = True
            self.admission.active.pop(self, None)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
