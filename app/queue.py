"""RQ queue + Redis connection.

main.py imports `task_queue` to enqueue the processing job on upload.
The worker process consumes the same queue (see worker entry / docker-compose).
"""
from __future__ import annotations

from redis import Redis
from rq import Queue

from app.config import settings

redis_conn = Redis.from_url(settings.redis_url)
task_queue = Queue(settings.queue_name, connection=redis_conn)
