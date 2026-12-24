"""Проверенные промежуточные данные одного поколения городской модели."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from zipfile import BadZipFile

import numpy as np


def _digest(key):
    return hashlib.sha256(json.dumps(key, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _checksum(key, arrays):
    digest = hashlib.sha256(key.encode())
    for name, value in sorted(arrays.items()):
        digest.update(repr((name, value.shape, value.dtype.str)).encode())
        digest.update(np.ascontiguousarray(value).view("u1"))
    return digest.hexdigest()


class ScenarioCache:
    def __init__(self, root, inputs):
        self.root = root / "scenario-cache" / _digest(["v1", inputs])
        self.stats = Counter()
        self.lock = Lock()

    def count(self, operation, amount=1):
        with self.lock:
            self.stats[operation] += amount

    def read(self, key, fields):
        token = _digest(key)
        try:
            with np.load(self.root / (token + ".npz"), allow_pickle=False) as archive:
                if set(archive.files) != set(fields) | {"checksum"}:
                    return None
                data = {field: archive[field] for field in fields}
                if archive["checksum"].item() != _checksum(token, data):
                    return None
        except (OSError, EOFError, ValueError, KeyError, TypeError, BadZipFile):
            return None
        self.count(key[0] + "_hits")
        return data

    def write(self, key, **data):
        token = _digest(key)
        arrays = {name: np.asarray(value) for name, value in data.items()}
        if any(value.dtype.hasobject for value in arrays.values()):
            raise TypeError("В кеше допустимы только массивы без объектов Python.")
        temp = None
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=self.root, delete=False) as output:
                temp = Path(output.name)
                np.savez(output, checksum=_checksum(token, arrays), **arrays)
            temp.replace(self.root / (token + ".npz"))
            self.count(key[0] + "_writes")
        except OSError:
            logging.getLogger(__name__).warning("Не удалось записать кеш сценария", exc_info=True)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)


def _limit(path):
    try:
        return int(Path("/sys/fs/cgroup", path).read_text().split()[0])
    except (OSError, ValueError):
        return None


def resources(options):
    cpus = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
    quota = _limit("cpu.max")
    if quota:
        period = int(Path("/sys/fs/cgroup/cpu.max").read_text().split()[1])
        cpus = min(cpus, max(1, quota // period))
    memory = _limit("memory.max")
    if memory is None:
        memory = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 0
    cpu = min(cpus, options.get("cpu", 4))
    budget = min(memory // (1024 ** 2), options.get("memory_mib", 8192))
    # Одна крупная матрица одновременно. Резерв под второй расчёт и обе сетки.
    parallel = options.get("workers", 2) > 1 and cpu >= 2 and budget >= 6144
    return parallel, max(1, min(2, cpu // (2 if parallel else 1)))


@contextmanager
def execution(settings, inputs):
    if inputs is None:
        yield None, None, 2
        return
    path = settings.configuration("scenario_execution.json")
    options = json.loads(path.read_text()) if path.is_file() else {}
    if not options.get("enabled", True):
        yield None, None, 2
        return
    cache = ScenarioCache(settings.artifacts_dir, inputs)
    parallel, threads = resources(options)
    from threadpoolctl import threadpool_limits

    try:
        with threadpool_limits(limits=threads):
            if parallel:
                # Координатор сам выполняет второе задание и один передаёт прогресс в API.
                with ThreadPoolExecutor(1, thread_name_prefix="scenario") as pool:
                    yield cache, pool, threads
            else:
                yield cache, None, threads
    finally:
        # В контейнере glibc может удерживать освобождённые буферы до следующего запуска.
        import ctypes
        import gc
        gc.collect()
        trim = getattr(ctypes.CDLL(None), "malloc_trim", None)
        if trim:
            trim(0)
