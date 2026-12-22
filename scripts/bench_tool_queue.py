import argparse
import os
import re
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import geopandas
import httpx
import jwt
import numpy

REPOSITORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY))

PLATFORM_SECRET = "bench-platform-secret-0123456789abcdef"
EXECUTOR_SECRET = "bench-executor-secret"
POINTS_NAME = "points.gpkg"
SECONDS_BETWEEN_CALLS = 1.0
LIGHT = "light"
WORKER = "short, in a worker"
HEAVY = "heavy"
ONE_ROUND = [
    (LIGHT, "viewer_control", {"action": "run", "name": "camera.fly_to", "lon": 1, "lat": 2}),
    (HEAVY, "cluster_points", {"input_path": POINTS_NAME, "eps_km": 2.0}),
    (LIGHT, "list_outputs", {}),
    (
        WORKER,
        "emit_ui_spec",
        {"ui_type": "map", "layers": f"Points|outputs/{POINTS_NAME}|#ff0000"},
    ),
    (LIGHT, "viewer_control", {"action": "run", "name": "layer.show", "layer": "Points"}),
]


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@contextmanager
def service(application: str, log_path: Path, environment: dict):
    port = free_port()
    address = f"http://127.0.0.1:{port}"
    with open(log_path, "w") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", application, "--port", str(port)],
            cwd=REPOSITORY,
            env={**os.environ, **environment},
            stdout=log,
            stderr=log,
        )
    try:
        while True:
            try:
                httpx.get(f"{address}/health")
                break
            except httpx.ConnectError:
                if process.poll() is not None:
                    raise RuntimeError(log_path.read_text())
                time.sleep(0.2)
        yield address, process.pid
    finally:
        process.terminate()
        process.wait()


@contextmanager
def api_and_executor(directory: Path):
    files = {"TOOL_EXEC_DIR": str(directory), "GEOLANG_EXECUTOR_SECRET": EXECUTOR_SECRET}
    with service("src.api.executor:app", directory / "executor.log", files) as (
        executor_address,
        executor_pid,
    ):
        api_settings = {
            **files,
            "PLATFORM_JWT_SECRET": PLATFORM_SECRET,
            "CORS_ORIGINS": "http://localhost",
            "GEOLANG_EXECUTOR_URL": executor_address,
        }
        with service("src.api.server:app", directory / "api.log", api_settings) as (
            api_address,
            _,
        ):
            time.sleep(15)
            yield api_address, executor_pid


def bearer(subject: str) -> dict:
    expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    token = jwt.encode(
        {"sub": subject, "exp": expiry, "role": "editor"}, PLATFORM_SECRET, "HS256"
    )
    return {"Authorization": f"Bearer {token}"}


def write_points(directory: Path, subject: str, count: int) -> None:
    from src.core.utils import caller_directory_name

    outputs = directory / "outputs" / caller_directory_name(subject)
    outputs.mkdir(parents=True)
    random = numpy.random.default_rng(1)
    geometry = geopandas.points_from_xy(random.uniform(0, 4, count), random.uniform(50, 54, count))
    geopandas.GeoDataFrame(geometry=geometry, crs="EPSG:4326").to_file(outputs / POINTS_NAME)


def call(address: str, headers: dict, name: str, args: dict) -> tuple[float, str]:
    started = time.monotonic()
    response = httpx.post(
        f"{address}/tools/{name}", json={"args": args}, headers=headers, timeout=900
    )
    seconds = time.monotonic() - started
    if response.status_code != 200:
        return seconds, f"❌ {response.status_code} {response.text}"
    return seconds, response.json()["result"]


def descendants(pid: int) -> list[int]:
    children = Path(f"/proc/{pid}/task/{pid}/children").read_text().split()
    return [int(child) for child in children] + [
        grandchild for child in children for grandchild in descendants(int(child))
    ]


def proportional_megabytes(pid: int) -> float:
    for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
        if line.startswith("Pss:"):
            return int(line.split()[1]) / 1024
    raise RuntimeError(f"no Pss line for process {pid}")


def tree_megabytes(pid: int) -> float:
    total = 0.0
    for member in [pid, *descendants(pid)]:
        try:
            total += proportional_megabytes(member)
        except (FileNotFoundError, ProcessLookupError):
            continue
    return total


def described(seconds: list[float]) -> str:
    if len(seconds) < 2:
        return f"{seconds}"
    ninety_fifth = statistics.quantiles(seconds, n=20, method="inclusive")[-1]
    return (
        f"median {statistics.median(seconds):6.2f} s  p95 {ninety_fifth:6.2f} s  "
        f"max {max(seconds):6.2f} s"
    )


def bench_worker_start() -> None:
    from src.api.tool_worker_pool import ToolWorkerPool, _stop

    pool = ToolWorkerPool()
    for at_once in (1, 1, 1, 2, 4):
        started = time.monotonic()
        workers = [pool._start_worker() for _ in range(at_once)]
        for worker in workers:
            worker.connection.recv()
        seconds = time.monotonic() - started
        memory = [proportional_megabytes(worker.process.pid) for worker in workers]
        threads = [
            len(list(Path(f"/proc/{worker.process.pid}/task").iterdir())) for worker in workers
        ]
        print(
            f"{at_once} started together: ready after {seconds:.2f} s, "
            f"{[round(m) for m in memory]} MiB Pss, {threads} threads",
            flush=True,
        )
        for worker in workers:
            _stop(worker)


def bench_single_calls(address: str, points: int, directory: Path) -> None:
    write_points(directory, "solo", points)
    headers = bearer("solo")
    for name, args in {name: args for _, name, args in ONE_ROUND}.items():
        seconds = []
        for _ in range(6):
            time.sleep(3)
            elapsed, answer = call(address, headers, name, args)
            if answer.startswith("❌"):
                raise RuntimeError(answer)
            seconds.append(elapsed)
        print(f"alone {name:15} {described(seconds)}", flush=True)


def bench_callers(address: str, executor_pid: int, directory: Path, callers: int, args) -> None:
    results = []
    subjects = [f"caller-{number}" for number in range(callers)]
    for subject in subjects:
        write_points(directory, subject, args.points)
    finish_at = time.monotonic() + args.seconds
    peak = 0.0

    def chat(subject: str) -> None:
        headers = bearer(subject)
        while True:
            for kind, name, tool_args in ONE_ROUND:
                if time.monotonic() >= finish_at:
                    return
                results.append((kind, *call(address, headers, name, tool_args)))
                time.sleep(SECONDS_BETWEEN_CALLS)

    threads = [threading.Thread(target=chat, args=(subject,)) for subject in subjects]
    for thread in threads:
        thread.start()
    while any(thread.is_alive() for thread in threads):
        peak = max(peak, tree_megabytes(executor_pid))
        time.sleep(0.5)
    print(f"{callers} callers, {args.seconds} s, executor peak {peak:.0f} MiB Pss")
    for kind in (LIGHT, WORKER, HEAVY):
        of_kind = [(seconds, answer) for result, seconds, answer in results if result == kind]
        answered = [seconds for seconds, answer in of_kind if not answer.startswith("❌")]
        failures = {answer for _, answer in of_kind if answer.startswith("❌")}
        print(
            f"  {kind:20} calls {len(of_kind):4}  failed {len(of_kind) - len(answered):4}  "
            f"{described(answered)}"
        )
        for failure in failures:
            print(f"    {failure[:200]}")
    waits = re.findall(r"waited ([0-9.]+) s for its turn", (directory / "executor.log").read_text())
    print(f"  wait for a worker slot {described([float(wait) for wait in waits])}")
    sys.stdout.flush()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--callers", type=int, nargs="*", default=[2, 5, 10, 20])
    parser.add_argument("--seconds", type=int, default=45)
    parser.add_argument("--points", type=int, default=120000)
    parser.add_argument("--worker-start", action="store_true")
    parser.add_argument("--single-calls", action="store_true")
    args = parser.parse_args()
    if args.worker_start:
        bench_worker_start()
    if args.single_calls:
        with tempfile.TemporaryDirectory() as directory:
            with api_and_executor(Path(directory)) as (address, _):
                bench_single_calls(address, args.points, Path(directory))
    for callers in args.callers:
        with tempfile.TemporaryDirectory() as directory:
            with api_and_executor(Path(directory)) as (address, executor_pid):
                bench_callers(address, executor_pid, Path(directory), callers, args)


if __name__ == "__main__":
    main()
