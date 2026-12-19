---
name: job-queues
description: "Designs and reviews background jobs in Python services (Celery, arq, RQ on Redis or RabbitMQ): idempotent tasks, acks_late and visibility timeouts, retries with backoff, dead letters, enqueue-after-commit, scheduling, shutdown and queue monitoring."
disable-model-invocation: true
---

# Background jobs and task queues

## When to use

Adding or changing a background task, a worker deployment, retry policy, periodic schedule or broker configuration, or debugging duplicate, lost or stuck jobs. For small in-process work that needs the app's own objects (send one email), FastAPI `BackgroundTasks` is enough; a queue earns its cost when work must survive the request process, run in other processes or servers, or be retried.

## Procedure

1. **Write down the delivery contract per failure mode:** child process killed, whole worker lost, broker redelivery timeout. Celery with `acks_late` redelivers when the worker or its broker connection is lost, but by default still acknowledges a task whose child process was killed (OOM, signal), so it is not rerun; arq re-queues jobs cancelled at shutdown ("pessimistic execution"); RQ requeues a killed worker's job only while it has `Retry` attempts left, otherwise moves it to `FailedJobRegistry` (`AbandonedJobError`) without rerunning it. For each mode state whether the job reruns, is lost or is parked, and what a duplicate run does.
2. **Make the task idempotent.** Pass identifiers, re-read state inside the task, and guard each external effect:
   - a unique constraint or status transition (`UPDATE ... WHERE status = 'pending'`) in the same transaction as the local write;
   - a stable idempotency key sent to the external API, derived from the job's own record;
   - for multi-step work, record the last completed step (Brandur Leach's "recovery point") and commit each local phase before the next external call.
3. **Enqueue only committed work.** A task enqueued inside an open transaction can start before the commit and miss the row. Enqueue after `commit()` returns. When losing the job between commit and enqueue is unacceptable, insert a row into a `staged_jobs`/outbox table in the same transaction and let a separate process move committed rows to the broker.
4. **Keep payloads small.** Send IDs, not ORM objects or documents: objects go stale and large messages are expensive to move. Use JSON (`task_serializer` and `accept_content` default to json in Celery). arq defaults to pickle; keep it only when all producers are trusted.
5. **Bound every attempt.** Give each task a time limit below the broker's redelivery window (step 6). Retry only failures that are transient, with exponential backoff, jitter and a finite attempt count. Route permanent failures to a dead-letter destination and alert on it.
6. **Align acknowledgement with timeouts.**
   - Celery default acks before execution: a crash loses the task. `acks_late=True` acks after execution, so it requires idempotent tasks; it does not cover child-process loss (see `task_reject_on_worker_lost`).
   - Celery on Redis: an unacknowledged message is redelivered after `visibility_timeout` (default 1 hour). A task or ETA/countdown longer than that runs again on another worker. Set it in `broker_transport_options`, `result_backend_transport_options` and top-level `visibility_timeout` to the same value; apps sharing a broker get the shortest value.
   - RabbitMQ: unacked deliveries time out after `consumer_timeout` (default 30 minutes; quorum queues only from 4.3); the message is requeued and the consumer cancelled or its channel closed.
7. **Plan shutdown.** Send TERM and wait; size the stop timeout (systemd `TimeoutStopSec=`, Kubernetes grace period) above the longest task or the task's checkpoint interval.
8. **Instrument the queue** (step "Verify"), then test duplicate delivery and a worker kill.

## Library specifics

**Celery**
```python
@app.task(bind=True, acks_late=True, autoretry_for=(httpx.TransportError,),
          retry_backoff=True, retry_backoff_max=600, retry_jitter=True,
          max_retries=5, soft_time_limit=240, time_limit=300)
def sync_document(self, document_id: int) -> None: ...
```
- `max_retries` defaults to 3; `None` retries forever. `retry_backoff` defaults to off; `retry_jitter` defaults on.
- `self.retry(exc=e, countdown=...)` re-sends the same task id and raises, so code after it does not run.
- Soft limit raises `SoftTimeLimitExceeded` for cleanup; the hard limit kills the child. Prefer explicit I/O timeouts.
- `task_reject_on_worker_lost=True` (default off) requeues when the child process dies, which can loop; RabbitMQ 4.0+ quorum queues drop or dead-letter after 20 redeliveries by default.
- Long tasks: `task_acks_late=True` with `worker_prefetch_multiplier=1` (default 4) so a worker reserves only what it runs. Split short and long tasks onto separate queues and workers.
- `worker_max_tasks_per_child` / `worker_max_memory_per_child` recycle leaky prefork children.
- Warm shutdown is TERM; QUIT is cold. `worker_soft_shutdown_timeout` (5.5+, off by default) lets tasks finish and requeue before cold shutdown.
- Beat: run exactly one scheduler per schedule; `-B` embedded beat is not recommended for production. Schedules are UTC unless `timezone` is set.

**arq** (asyncio-native; fits async FastAPI code)
- `await create_pool(RedisSettings(...))`, then `await pool.enqueue_job("fn", doc_id, _job_id=f"sync:{doc_id}")`. A duplicate `_job_id` returns `None` while that job is queued or running, and while its result is kept (`keep_result`, default 3600 s).
- Raise `Retry(defer=seconds)` for retry with a delay you compute (add jitter yourself). `max_tries` defaults to 5; cron jobs default to 1.
- `job_timeout` defaults to 300 s; `max_jobs` (default 10) bounds concurrent asyncio tasks. Blocking or CPU-bound code in a job delays every job on that worker; move it to `loop.run_in_executor()` or a process-based queue.
- On shutdown running jobs are cancelled and re-run later; `job_completion_wait` gives them time to finish.
- `cron(..., unique=True)` (default) runs once across workers. Health: `arq --check module.WorkerSettings`.

**RQ** (sync; forks a work horse per job on POSIX; Windows needs `SimpleWorker`)
- `q.enqueue(fn, doc_id, job_id=..., job_timeout="5m", retry=Retry(max=3, interval=[10, 30, 60]))`. Retry intervals and `enqueue_in`/`enqueue_at` need workers started with `--with-scheduler`.
- `result_ttl` defaults to 500 s, `failure_ttl` to one year; `ttl` (queued lifetime) defaults to unlimited.
- Failed and abandoned jobs land in `FailedJobRegistry` only once their `Retry` attempts are exhausted (or none were configured); until then they are requeued. Failed entries carry a traceback, abandoned ones `AbandonedJobError`. Stopped jobs are not retried.
- First SIGTERM/SIGINT waits for the current job; a second kills it.

## Choosing for a FastAPI app

| Need | Pick |
| --- | --- |
| Async code, Redis already present, modest feature needs | arq (upstream is maintenance-only; weigh that for a new service) |
| Sync code, simple queues, minimal configuration | RQ |
| RabbitMQ, routing, priorities, rate limits, mature beat scheduling | Celery |

## Broker durability (Redis)

- Default RDB snapshots can lose minutes of queued jobs on a crash. For a queue, enable AOF (`appendonly yes`, `appendfsync everysec`, about one second of loss); keep RDB for backups.
- Set `maxmemory-policy noeviction` on a broker instance; eviction deletes queue and binding keys. Keep cache and broker on separate instances: `maxmemory` and its eviction policy apply to the whole instance, and a key prefix (`global_keyprefix`) only separates names.

## Pitfalls

- Retrying non-idempotent effects (charge, email) without a key: duplicates.
- `acks_late` without idempotency, or long tasks over the visibility timeout: concurrent double execution.
- Infinite retries (`max_retries=None`) hiding a poison message; cap attempts and dead-letter.
- RabbitMQ dead-lettering: configure `dead-letter-exchange` by policy rather than hard-coded `x-` arguments; a missing DLX silently drops messages.
- Two beat processes, or cron in every replica without a unique lock: duplicate schedules.
- Storing results nobody reads; set `ignore_result=True` (Celery) or a short result TTL (`result_expires` defaults to 1 day, arq `keep_result` 3600 s, RQ `result_ttl` 500 s).

## Verify

- Run the task twice with the same input; the second run makes no new external effect.
- In a test environment, test each failure mode separately: kill the child process or work horse mid-task, kill the whole worker, and exceed the broker's redelivery timeout. Each outcome (rerun, lost or failed registry) matches the stated contract.
- Monitor queue depth, age of the oldest message, failure and retry rate, dead-letter count, and worker liveness (`celery inspect active|reserved|scheduled|stats`, arq health key `j_failed`/`j_retried`/`queued`, RQ registries). Alert on age, not only depth.

## Sources

- https://docs.celeryq.dev/en/stable/userguide/tasks.html
- https://docs.celeryq.dev/en/stable/userguide/configuration.html
- https://docs.celeryq.dev/en/stable/userguide/optimizing.html
- https://docs.celeryq.dev/en/stable/userguide/workers.html
- https://docs.celeryq.dev/en/stable/userguide/periodic-tasks.html
- https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html
- https://arq-docs.helpmanual.io/
- https://github.com/python-arq/arq (README status notice)
- https://python-rq.org/docs/ , /docs/jobs/ , /docs/exceptions/ , /docs/workers/ , /docs/scheduling/
- https://brandur.org/idempotency-keys
- https://redis.io/docs/latest/operate/oss_and_stack/management/persistence/
- https://redis.io/docs/latest/develop/reference/eviction/
- https://www.rabbitmq.com/docs/consumers
- https://www.rabbitmq.com/docs/dlx
- https://fastapi.tiangolo.com/tutorial/background-tasks/
- https://docs.python.org/3/library/asyncio-dev.html
