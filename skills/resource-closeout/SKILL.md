---
name: resource-closeout
description: Track and close task-owned processes, services, temporary data and worktrees while preserving shared resources, unfinished work and recovery evidence.
disable-model-invocation: true
---

# Close the resources this task owns

## Inputs

Use the existing task record, resources created or borrowed during the work, current host/session, and the required retained outputs. Run a closeout when substantial work ends or ownership transfers; a trivial edit with no allocated resources needs no separate inventory.

## Procedure

1. Record a resource when creating it: exact identity, host, owner/task, purpose, lifecycle controller, data location and intended retention. For a process, retain the start identity or native handle as well as PID; for a container, use its exact ID/project; for a worktree, use its path and Git registration.
2. Distinguish task-owned resources from borrowed/shared ones. A matching process name or listening port is not ownership evidence. Reuse an appropriate existing service without assuming permission to stop it later. Update the record if another task becomes a consumer.
3. Preserve useful outputs before teardown: changed files, relevant failure evidence and required data. Determine whether a cache is reproducible, a volume contains durable state, or a temporary directory is the only copy. Keep retained items under an identified owner with a concrete retirement condition.
4. Stop task-owned work through its native lifecycle control. Request cancellation/shutdown, allow bounded cleanup and observe the result. Re-check identity before acting on an old PID. Escalate only for a confirmed owned, stuck resource. Do not kill a whole provider or shared server to close one child task.
5. Remove confirmed temporary resources through their supported operations. Inspect Git worktrees for dirty/untracked files and needed commits before removal. Scope container teardown to the owned project; volume/image removal requires a separate determination of what data and consumers it affects.
6. Reconcile the record against the actual remaining resources. A stopped parent process does not prove every child stopped. An unsuccessful cleanup remains an explicit item; do not report reclaimed space or memory without an observation.

## Output and boundary

Return a short closeout in the existing task record: removed/stopped resources, retained resources with owner/reason, and any unresolved item with its next action. Retain useful warm caches when their ownership and continuing purpose are clear.

Use docker-patterns for container details and delivery-pipeline or database-migrations for service/data recovery. This guide manages task resource ownership; it does not set global concurrency, create a scheduler or change system startup policy.

## Primary references

- [Git worktree removal and locks](https://git-scm.com/docs/git-worktree).
- [Docker Compose teardown and volume behavior](https://docs.docker.com/reference/cli/docker/compose/down/).
- [systemd unit process lifecycle](https://www.freedesktop.org/software/systemd/man/latest/systemd.kill.html).

Use the host's actual service manager; systemd guidance is Linux-specific.
