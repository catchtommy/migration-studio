"""An agent worker: executes the steps of runs that change code, queued by the API (app/runqueue.py).

    STUDIO_RUN_MODE=db python -m app.worker [--slots N]

Start the API first (it creates and upgrades the database); start as many workers as you like, on this machine or
others that share the data folder (STUDIO_DATA_DIR) and the database. Each worker claims up to N jobs at once (one per
run), renews its claims while it works, and on Ctrl+C / SIGTERM gives back what it hasn't finished: another worker
continues those runs from their last finished step.
"""

import argparse
import logging
import os
import signal
import socket
import threading
from concurrent.futures import ThreadPoolExecutor

import truststore
from sqlalchemy import inspect

from app import cache, runqueue
from app.config import queued_runs, settings
from app.db import config as db_config
from app.db import session
from app.orchestrator import questions
from app.orchestrator.runner import Runner, use_runner

log = logging.getLogger("app.worker")

CACHE_SECONDS = 5  # settings, agents and workflows changed in the API reach the workers this soon (app/cache.py)


class Worker:
    def __init__(self, slots: int | None = None, worker_id: str | None = None):
        self.slots = slots or settings.worker_slots
        self.id = worker_id or f"{socket.gethostname()}-{os.getpid()}"
        self.runner = Runner(max_workers=self.slots, role="worker")
        self._pool = ThreadPoolExecutor(max_workers=self.slots, thread_name_prefix="worker")
        self._jobs: set[int] = set()
        self._lock = threading.Lock()
        self.stopping = threading.Event()

    def busy(self) -> int:
        with self._lock:
            return len(self._jobs)

    def claim_once(self) -> bool:
        """Claim one job if a slot is free and start it; False when there was none to take."""
        if self.stopping.is_set() or self.busy() >= self.slots:
            return False
        claim = runqueue.claim(self.id)
        if claim is None:
            return False
        with self._lock:
            self._jobs.add(claim.id)
        self._pool.submit(self._execute, claim)
        return True

    def _execute(self, claim: runqueue.Claim) -> None:
        error = None
        try:
            self.runner.execute(claim)
        except Exception as e:  # noqa: BLE001 - the run records its own failure; this is the worker's
            log.exception("Job %s (run %s) failed on worker %s", claim.id, claim.job.run_id, self.id)
            error = str(e)
        finally:
            with self._lock:
                self._jobs.discard(claim.id)
            if not self.stopping.is_set():
                runqueue.finish(claim.id, error)

    def heartbeat(self) -> None:
        with self._lock:
            jobs = list(self._jobs)
        runqueue.heartbeat(self.id, jobs)
        runqueue.worker_alive(self.id, self.slots, len(jobs))

    def run(self) -> None:
        """Claim and execute jobs until stopped."""
        log.info("Agent worker %s: %d slot(s), polling every %.1fs", self.id, self.slots, settings.worker_poll_seconds)

        def beat():
            while not self.stopping.wait(settings.heartbeat_seconds):
                try:
                    self.heartbeat()
                except Exception:  # noqa: BLE001 - the database may be back at the next beat
                    log.exception("Renewing worker %s's claims failed", self.id)

        self.heartbeat()  # seen at once, not a heartbeat later
        threading.Thread(target=beat, name="heartbeat", daemon=True).start()
        while not self.stopping.is_set():
            try:
                while self.claim_once():
                    pass
            except Exception:  # noqa: BLE001 - keep polling
                log.exception("Claiming a job failed")
            self.stopping.wait(settings.worker_poll_seconds)

    def stop(self) -> None:
        """Stop claiming and give the unfinished jobs back to the queue."""
        self.stopping.set()
        questions.shutting_down.set()
        with self._lock:
            jobs = list(self._jobs)
        for job_id in jobs:
            try:
                runqueue.release(job_id)
            except Exception:  # noqa: BLE001 - its claim expires instead
                log.exception("Giving job %s back failed", job_id)
        try:
            runqueue.worker_gone(self.id)
        except Exception:  # noqa: BLE001 - its row ages out instead
            log.exception("Removing worker %s's row failed", self.id)
        log.info("Agent worker %s stopped; %d unfinished job(s) given back", self.id, len(jobs))


def open_database() -> None:
    url = db_config.current_url()
    if url is None:
        raise SystemExit("No database is configured: start the API and choose one on its setup screen first")
    session.configure(url)
    if "run_jobs" not in inspect(session.get_engine()).get_table_names():
        raise SystemExit("The database has no run queue yet: start the API first (it upgrades the database)")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--slots", type=int, default=None, help=f"runs at once (default {settings.worker_slots})")
    args = parser.parse_args()
    truststore.inject_into_ssl()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not queued_runs():
        raise SystemExit("Runs aren't queued for workers: set STUDIO_RUN_MODE=db for the API and the workers")
    open_database()
    cache.TTL_SECONDS = min(cache.TTL_SECONDS, CACHE_SECONDS)
    worker = Worker(args.slots)
    use_runner(worker.runner)  # code that asks for "the runner" in this process gets the worker's

    def on_signal(*_):
        worker.stop()
        session.flush_logs()
        os._exit(0)  # agents mid-step don't finish: another worker continues their runs from the checkpoint

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)
    worker.run()


if __name__ == "__main__":
    main()
