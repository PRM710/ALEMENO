"""RQ worker entrypoint.

Run as its own process/container: `python worker.py`. Listens on the same
Redis queue the API enqueues to, and ensures DB tables exist on boot.
"""
from __future__ import annotations

from rq import SimpleWorker

from app.config import settings
from app.database import init_db
from app.queue import redis_conn, task_queue


def main() -> None:
    init_db()
    # SimpleWorker (no os.fork) is portable across platforms and fine for this load.
    worker = SimpleWorker([task_queue], connection=redis_conn)
    worker.work(with_scheduler=False)


if __name__ == "__main__":
    main()
