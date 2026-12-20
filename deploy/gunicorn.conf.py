"""gunicorn hooks that make Prometheus metrics correct with several workers.

Each worker writes its counters to files in PROMETHEUS_MULTIPROC_DIR, and /metrics adds them up.
The directory must be empty when the server starts (old files would count again), and a worker
that exits must be marked dead so its numbers stay in the totals but stop counting as a live process.
Without PROMETHEUS_MULTIPROC_DIR these hooks do nothing.
"""

import glob
import os

DIRECTORY = os.environ.get("PROMETHEUS_MULTIPROC_DIR")


def on_starting(server):
    if not DIRECTORY:
        return
    os.makedirs(DIRECTORY, exist_ok=True)
    for path in glob.glob(os.path.join(DIRECTORY, "*.db")):
        os.remove(path)


def child_exit(server, worker):
    if DIRECTORY:
        from prometheus_client import multiprocess

        multiprocess.mark_process_dead(worker.pid)
