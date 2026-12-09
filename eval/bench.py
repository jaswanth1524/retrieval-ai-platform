"""Latency and memory bench against a running DocRAG server.

Asks each question of a dataset through ``POST /questions/stream`` (the answer cache
bypassed with ``use_cache: false``; the reranker's own score cache is not — start the
server with ``RERANK_CACHE_SIZE=0`` before ``--repeat`` > 1, or repeated questions show
the rerank as nearly free), and reports the median and 95th percentile of
what the server's own timings say each stage took, plus the client-side wait for the
first streamed token. ``--concurrency N`` asks N at once (the wait for the
one-at-a-time reranker shows as ``rerank_wait_ms``). With ``--pid`` or ``--container``
it also samples the API process's resident memory while the questions run (idle
before, peak during, after).

    uv run python -m eval.bench eval/datasets/handbook_eval.jsonl --server http://127.0.0.1:8000 \
        --limit 10 --container docrag-api-1 --output bench.json

It changes nothing on the server beyond what asking questions records (traces, the query
log when on). Single runs on a laptop vary by tens of percent: compare medians of runs
taken back to back, not one figure against another machine's.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx

STAGES = (
    "first_token_ms",
    "condense_ms",
    "embed_ms",
    "search_ms",
    "rerank_ms",
    "rerank_wait_ms",
    "context_expansion_ms",
    "generate_ms",
    "total_ms",
)


def percentile(values: Sequence[float], share: float) -> float:
    """Nearest-rank percentile (``share`` in 0..1) of ``values``; 0.0 when empty."""

    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, min(len(ordered), math.ceil(share * len(ordered))))
    return float(ordered[rank - 1])


def summarize(samples: Sequence[float]) -> dict[str, float]:
    """p50/p95/mean of one stage's samples, rounded to the millisecond."""

    if not samples:
        return {"p50": 0.0, "p95": 0.0, "mean": 0.0}
    return {
        "p50": round(statistics.median(samples), 1),
        "p95": round(percentile(samples, 0.95), 1),
        "mean": round(statistics.fmean(samples), 1),
    }


def load_questions(path: Path, limit: int) -> list[str]:
    """The ``question`` of each row of a .jsonl (or .json list) dataset, first ``limit``."""

    text = path.read_text(encoding="utf-8")
    rows: list[Any]
    if path.suffix == ".json":
        loaded = json.loads(text)
        rows = loaded if isinstance(loaded, list) else loaded.get("examples", [])
    else:
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    questions = [
        str(row["question"]) for row in rows if isinstance(row, dict) and "question" in row
    ]
    return questions[:limit] if limit > 0 else questions


def rss_reader(pid: int | None, container: str | None) -> Callable[[], int] | None:
    """A function returning the API's resident memory in bytes, or None without a target."""

    if container:

        def from_docker() -> int:
            out = (
                subprocess.run(  # noqa: S603 - docker with fixed arguments, the named container
                    ["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", container],  # noqa: S607
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=True,
                )
                .stdout.split("/")[0]
                .strip()
            )
            return parse_size(out)

        return from_docker
    if pid:

        def from_ps() -> int:
            out = subprocess.run(  # noqa: S603 - ps with fixed arguments and a pid
                ["ps", "-o", "rss=", "-p", str(pid)],  # noqa: S607
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
            ).stdout.strip()
            return int(out) * 1024

        return from_ps
    return None


_UNITS = {
    "b": 1,
    "kib": 1024,
    "kb": 1000,
    "mib": 1024**2,
    "mb": 1000**2,
    "gib": 1024**3,
    "gb": 1000**3,
}


def parse_size(text: str) -> int:
    """``docker stats`` sizes ("812.4MiB", "1.2GiB") in bytes."""

    lowered = text.strip().lower()
    for unit in sorted(_UNITS, key=len, reverse=True):
        if lowered.endswith(unit):
            return int(float(lowered[: -len(unit)]) * _UNITS[unit])
    return int(float(lowered))


class MemorySampler:
    """Samples resident memory on a thread until stopped; keeps the peak."""

    def __init__(self, read: Callable[[], int], interval: float = 0.5) -> None:
        self._read = read
        self._interval = interval
        self._stop = threading.Event()
        self.peak = 0
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.peak = max(self.peak, self._read())
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
            self._stop.wait(self._interval)

    def __enter__(self) -> MemorySampler:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join(timeout=60)


def ask(client: httpx.Client, question: str, extra: dict[str, Any]) -> dict[str, float]:
    """One streamed question: the server's timings plus the client's first-token wait."""

    started = time.monotonic()
    first_token: float | None = None
    timings: dict[str, float] = {}
    body = {"question": question, "use_cache": False, **extra}
    with client.stream("POST", "/questions/stream", json=body) as response:
        response.raise_for_status()
        for line in response.iter_lines():
            if not line.startswith("data:"):
                continue
            frame = json.loads(line[5:].strip())
            kind = frame.get("type")
            if kind == "delta" and first_token is None:
                first_token = time.monotonic()
            elif kind == "done":
                timings = {key: float(value) for key, value in (frame.get("timings") or {}).items()}
            elif kind == "error":
                raise RuntimeError(str(frame.get("detail") or frame.get("message") or frame))
    timings["client_first_token_ms"] = ((first_token or time.monotonic()) - started) * 1000
    timings["client_total_ms"] = (time.monotonic() - started) * 1000
    return timings


def run(args: argparse.Namespace) -> dict[str, Any]:
    questions = load_questions(Path(args.dataset), args.limit)
    if not questions:
        raise SystemExit("No questions in the dataset.")
    headers = {}
    if args.key_env and os.environ.get(args.key_env):
        headers["X-API-Key"] = os.environ[args.key_env]
    extra: dict[str, Any] = {}
    if args.provider:
        extra["llm_provider"] = args.provider
    read_rss = rss_reader(args.pid, args.container)
    memory: dict[str, float] = {}
    if read_rss is not None:
        memory["idle_mb"] = round(read_rss() / 1e6, 1)
    samples: dict[str, list[float]] = {}
    with httpx.Client(base_url=args.server, headers=headers, timeout=args.timeout) as client:
        sampler = MemorySampler(read_rss) if read_rss is not None else None
        if sampler is not None:
            sampler.__enter__()
        lock = threading.Lock()

        def one(label: str, question: str) -> None:
            timings = ask(client, question, extra)
            with lock:
                for key, value in timings.items():
                    samples.setdefault(key, []).append(value)
            print(
                f"[{label}] first token "
                f"{timings['client_first_token_ms'] / 1000:.1f}s, total "
                f"{timings['client_total_ms'] / 1000:.1f}s, rerank "
                f"{timings.get('rerank_ms', 0) / 1000:.2f}s, rerank wait "
                f"{timings.get('rerank_wait_ms', 0) / 1000:.2f}s",
                file=sys.stderr,
                flush=True,
            )

        jobs = [
            (f"{round_number + 1}.{index}", question)
            for round_number in range(args.repeat)
            for index, question in enumerate(questions, start=1)
        ]
        started = time.monotonic()
        try:
            # --concurrency askers at once: the head-of-line wait at the reranker (one
            # rerank at a time) shows as rerank_wait_ms.
            with ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as pool:
                for future in [pool.submit(one, label, question) for label, question in jobs]:
                    future.result()
        finally:
            if sampler is not None:
                sampler.__exit__()
                memory["peak_mb"] = round(sampler.peak / 1e6, 1)
    if read_rss is not None:
        memory["after_mb"] = round(read_rss() / 1e6, 1)
    stages = [*STAGES, "client_first_token_ms", "client_total_ms"]
    return {
        "dataset": str(args.dataset),
        "questions": len(questions),
        "repeat": args.repeat,
        "concurrency": args.concurrency,
        "wall_seconds": round(time.monotonic() - started, 2),
        "provider": args.provider or "server default",
        "stages": {
            stage: summarize(samples.get(stage, [])) for stage in stages if stage in samples
        },
        "memory": memory,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("dataset", help="A .jsonl/.json dataset with a question per row.")
    parser.add_argument("--server", default="http://127.0.0.1:8000")
    parser.add_argument("--limit", type=int, default=10, help="First N questions (0 = all).")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument(
        "--concurrency", type=int, default=1, help="Questions asked at once (default 1)."
    )
    parser.add_argument("--provider", help="llm_provider override per question.")
    parser.add_argument("--key-env", default="DOCRAG_API_KEY")
    parser.add_argument("--pid", type=int, help="Sample this process's memory (ps).")
    parser.add_argument("--container", help="Sample this container's memory (docker stats).")
    parser.add_argument("--timeout", type=float, default=600.0)
    parser.add_argument("--output", help="Write the summary as JSON here too.")
    args = parser.parse_args(argv)
    result = run(args)
    text = json.dumps(result, indent=2)
    print(text)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
