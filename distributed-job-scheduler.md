# Distributed Job Scheduler

A portfolio-grade distributed job scheduling and execution platform
using **Python (FastAPI)** for the control plane and **Go** for the
execution plane. This document is the project blueprint, architecture
reference, implementation roadmap, and interview-preparation guide.

## 1. Goals and scope

Build a smaller, understandable version of systems such as Celery or
Temporal. Demonstrate API design, Go concurrency, distributed messaging,
persistence, reliability, Linux, containers, Kubernetes, and
observability.

### Core features

-   User registration and login with email/password.
-   JWT access-token authentication.
-   Create, list, inspect, update, and cancel jobs.
-   Immediate, delayed, and recurring jobs.
-   Multiple Go workers executing jobs concurrently.
-   Job status, execution history, logs, retries, and failure handling.
-   Worker crash recovery and duplicate-delivery protection.
-   Metrics, dashboards, traces, Docker-based local development, and
    later Kubernetes deployment.

### Explicitly excluded from this version

-   RBAC, roles, permission matrices, and admin authorization.
-   General workflow/DAG engine.
-   Exactly-once execution guarantees.
-   Production infrastructure provisioning.

Users can access only their own jobs. This is resource ownership
enforcement, not RBAC.

## 2. Architecture

### Technology choices

  -----------------------------------------------------------------------
  Component               Technology              Responsibility
  ----------------------- ----------------------- -----------------------
  Control plane           Python, FastAPI,        Auth, JWT, job APIs
                          Pydantic                

  Durable database        PostgreSQL              Users, jobs, schedules,
                                                  executions, events,
                                                  outbox

  Scheduler               Python service          Finds due jobs and
                                                  dispatches them

  Message broker          RabbitMQ                Delivers job messages
                                                  to Go workers

  Execution plane         Go                      Consumes messages and
                                                  executes handlers

  Coordination/cache      Redis (later)           Locks, heartbeats,
                                                  leases, cache, rate
                                                  limits

  Maintenance tasks       Celery/Beat (optional)  Python cleanup and
                                                  reconciliation

  Containers              Docker, Compose         Local environment

  Orchestration           Kubernetes              Deployment and scaling

  Observability           Prometheus, Grafana,    Metrics, dashboards,
                          OpenTelemetry           traces
  -----------------------------------------------------------------------

### Architecture diagram

``` text
                         Client
                           |
                           v
                  FastAPI Control Plane
                   Auth / JWT / Job APIs
                     |             |
                     v             v
                 PostgreSQL      Redis
                 Durable data    Coordination
                     |
                     v
                  Scheduler <-----+
                     |
                 publish job
                     v
                  RabbitMQ
                     |
                 consume job
                     v
                  Go Workers
                     |
              +------+------+
              |             |
              v             v
          PostgreSQL      Redis
          Job state       Heartbeats/leases
```

**RabbitMQ and Redis are not two competing job queues.**

-   RabbitMQ is the primary job-delivery broker. Go workers consume
    executable job messages from RabbitMQ.
-   Redis is optional coordination and short-lived state. Services
    read/write Redis for locks, heartbeats, leases, cache, or rate
    limits. Workers do not consume jobs from Redis.
-   PostgreSQL is the durable source of truth.
-   The scheduler decides *when* a job should run; workers decide *how*
    to execute it.

For Milestone 1, use only FastAPI and PostgreSQL. Add RabbitMQ and Redis
later.

## 3. Service responsibilities

### FastAPI control plane

-   Register users, authenticate credentials, issue and validate JWTs.
-   Create and manage jobs.
-   Validate job payloads and scheduling options.
-   Enforce ownership using the authenticated user's ID.
-   Persist job definitions and expose execution history.
-   Do not execute long-running jobs inside HTTP requests.

### Scheduler

-   Find jobs whose scheduled time has arrived.
-   Determine recurring schedule occurrences.
-   Atomically claim an occurrence so multiple schedulers do not
    dispatch it twice.
-   Publish a message to RabbitMQ.
-   Record dispatch state and recover from publication failures.
-   Reconcile stuck or unpublished work.

### Go workers

-   Consume job messages from RabbitMQ.
-   Validate message structure and supported job type.
-   Execute the appropriate handler with timeout/cancellation.
-   Persist execution results.
-   ACK messages only after the outcome is durably recorded.
-   Apply retry/permanent-failure handling.
-   Emit logs, metrics, and traces.
-   Shut down gracefully.

### PostgreSQL

Stores users/password hashes, jobs, schedule configuration, executions,
attempts, lifecycle events, and outbox events.

### RabbitMQ

Provides durable queues, persistent messages, manual acknowledgements,
publisher confirms, prefetch/backpressure, retry routing, and a
dead-letter queue (DLQ).

### Redis

Redis is **not** the job queue in this design. Possible later uses:

-   Distributed scheduler lock.
-   Short-lived worker heartbeat with TTL.
-   Temporary execution lease.
-   Rate limiting and cache.

Durable job state remains in PostgreSQL. Redis data can expire or be
lost and must not be the only record that a job exists or completed.

### Celery (optional)

Do not make Celery and Go compete to execute the same job. If included,
use Celery/Beat only for Python maintenance, cleanup, retention, or
reconciliation. The main user-submitted execution path remains RabbitMQ
→ Go workers. Celery is optional; start with a simple Python scheduler
loop.

## 4. Job lifecycle

Suggested job states:

``` text
scheduled -> queued -> running -> succeeded
                ^         |
                |         +----> retry_wait -> queued
                |         |
                |         +----> failed
                |
scheduled / queued ----------------> cancelled
```

  State          Meaning
  -------------- -----------------------------------
  `scheduled`    Waiting for its scheduled time
  `queued`       Dispatch accepted for delivery
  `running`      Worker started an execution
  `retry_wait`   Failed attempt waiting for retry
  `succeeded`    Execution completed
  `failed`       No more retries will be attempted
  `cancelled`    Cancelled before completion

Keep job definitions and individual execution attempts conceptually
separate. A recurring job can have many executions.

### End-to-end execution flow

1.  User submits a job through FastAPI.
2.  API validates and stores it in PostgreSQL.
3.  Scheduler finds a due occurrence.
4.  Scheduler safely claims that occurrence.
5.  Scheduler publishes a message to RabbitMQ.
6.  Go worker consumes the message.
7.  Worker marks the execution as running.
8.  Worker invokes the matching executor.
9.  Worker persists success or failure.
10. Worker ACKs after the outcome is safely recorded.
11. Retry policy decides whether a failed execution should be retried or
    marked failed.

### Example broker message

``` json
{
  "event_id": "evt-123",
  "job_id": "job-456",
  "execution_id": "exec-789",
  "type": "report_generation",
  "attempt": 1,
  "payload": {"user_id": 123},
  "timeout_seconds": 60,
  "created_at": "2026-12-14T10:00:00Z"
}
```

Treat this as a versioned message contract. Add a schema/message version
as the system evolves.

## 5. Reliability and distributed-systems design

### Delivery guarantee: at least once

Do not claim exactly-once execution. A worker can finish work and crash
before ACK, causing redelivery. Therefore:

-   Use a stable `execution_id`.
-   Make handlers idempotent where possible.
-   Enforce appropriate database uniqueness constraints.
-   Check existing execution state before starting.
-   Persist state transitions transactionally.
-   Do not assume broker ACK alone proves business completion.

### Idempotency

An idempotent handler produces the same effective result when the same
execution is processed again. For external side effects, use idempotency
keys or provider-supported deduplication. For generated output, use
deterministic storage keys or completion records.

### Manual ACK

-   ACK after successful processing and durable state update.
-   Route retryable failures through the retry mechanism.
-   Route invalid/permanent failures to DLQ or permanent-failure
    handling.
-   Do not ACK before recording the result; a crash could otherwise lose
    the outcome.

### Retry and DLQ

A retry policy defines maximum attempts, initial delay, backoff, maximum
delay, retryable errors, and optional jitter.

``` text
delay = min(initial_delay * 2^(attempt - 1), max_delay)
```

Add jitter to reduce synchronized retry spikes. When attempts are
exhausted, mark the execution failed and preserve diagnostics in the
DLQ.

### Transactional outbox

Failure case: scheduler commits a database update saying a job was
dispatched, then crashes before publishing to RabbitMQ.

Use an outbox:

1.  In one PostgreSQL transaction, update the job/occurrence and insert
    an outbox row.
2.  A publisher reads unpublished outbox rows.
3.  Publish to RabbitMQ using publisher confirms.
4.  Mark the row published after confirmation.
5.  If the publisher crashes, it can publish again; consumers must
    tolerate duplicates.

This avoids trying to atomically commit PostgreSQL and RabbitMQ as one
distributed transaction.

### Scheduler coordination

With multiple scheduler replicas:

-   Claim due work atomically in PostgreSQL, e.g. row locking with
    `FOR UPDATE SKIP LOCKED`, or use a carefully designed Redis lock.
-   Locks need TTL, renewal, and safe release.
-   Do not rely on a lock alone for correctness.
-   Add a unique constraint for each recurring schedule occurrence.
-   Make dispatch idempotent.

A PostgreSQL atomic-claim design is a good starting point; add Redis
only when justified.

### Worker heartbeats and leases

If Redis is used:

-   Each worker periodically writes a heartbeat with a TTL.
-   Monitoring detects expired heartbeats.
-   A lease can represent temporary ownership of an execution.
-   Lease expiry does not prove the old worker stopped; it may be paused
    or partitioned.
-   Use fencing tokens or conditional database updates if stale workers
    could overwrite newer results.

Keep authoritative execution state in PostgreSQL.

### Cancellation

Cancellation is cooperative:

-   API marks cancellation requested.
-   Worker checks cancellation state or receives a cancellation signal.
-   Go uses `context.Context` to cancel supported work.
-   Some external operations cannot be cancelled once committed.
-   Record whether cancellation was requested, acknowledged, or too
    late.

## 6. Authentication and API design --- Milestone 1

### Authentication scope

-   Registration with email/password.
-   Password hashing using Argon2id or bcrypt.
-   Login with email/password.
-   JWT access token.
-   JWT validation on protected endpoints.
-   JWT `sub` identifies the user.
-   Every job query checks that the job belongs to the authenticated
    user.

No roles, permission tables, RBAC middleware, or admin roles.

### Endpoints

  --------------------------------------------------------------------------------
  Method                  Endpoint                         Purpose
  ----------------------- -------------------------------- -----------------------
  POST                    `/api/v1/auth/register`          Register user

  POST                    `/api/v1/auth/login`             Login and return token

  GET                     `/api/v1/auth/me`                Current user's profile

  POST                    `/api/v1/jobs`                   Create job

  GET                     `/api/v1/jobs`                   List current user's
                                                           jobs

  GET                     `/api/v1/jobs/{id}`              Get an owned job

  PATCH                   `/api/v1/jobs/{id}`              Update an owned job

  POST                    `/api/v1/jobs/{id}/cancel`       Request cancellation

  GET                     `/api/v1/jobs/{id}/executions`   List executions for an
                                                           owned job
  --------------------------------------------------------------------------------

Registration request:

``` json
{
  "email": "user@example.com",
  "password": "use-a-strong-password"
}
```

Registration response:

``` json
{
  "id": "user-uuid",
  "email": "user@example.com",
  "created_at": "2026-12-14T10:00:00Z"
}
```

Login response:

``` json
{
  "access_token": "jwt-token",
  "token_type": "bearer",
  "expires_in": 1800
}
```

Illustrative job request:

``` json
{
  "name": "Generate daily report",
  "type": "report_generation",
  "payload": {"report_date": "2026-12-14"},
  "schedule": {
    "kind": "once",
    "run_at": "2026-12-15T08:00:00Z"
  },
  "timeout_seconds": 120,
  "retry_policy": {
    "max_attempts": 3,
    "initial_delay_seconds": 10,
    "max_delay_seconds": 300
  }
}
```

### Security checklist

-   Never store plaintext passwords or return password hashes.
-   Use a maintained password-hashing library.
-   Keep JWT signing secrets outside source control.
-   Validate signature, expiry, and allowed algorithm; configure
    issuer/audience as appropriate.
-   Return 401 for missing/invalid authentication.
-   Consider 404 for resources not owned by the caller to avoid
    revealing their existence.
-   Enforce unique email at database level.
-   Use HTTPS outside local development.
-   Add refresh tokens only if the product needs longer-lived sessions.

## 7. Database design

Start with the first two tables, then add execution/reliability tables
as features arrive.

### `users`

  Column            Type          Notes
  ----------------- ------------- ------------------
  `id`              UUID          Primary key
  `email`           VARCHAR       Unique, not null
  `password_hash`   TEXT          Hashed password
  `created_at`      TIMESTAMPTZ   Creation time
  `updated_at`      TIMESTAMPTZ   Last update

### `jobs`

  Column              Type          Notes
  ------------------- ------------- --------------------------
  `id`                UUID          Primary key
  `user_id`           UUID          FK to users
  `name`              VARCHAR       Human-readable name
  `type`              VARCHAR       Executor type
  `payload`           JSONB         Handler input
  `status`            VARCHAR       Lifecycle state
  `schedule_kind`     VARCHAR       once, interval, cron
  `run_at`            TIMESTAMPTZ   One-time/next run
  `cron_expression`   TEXT          Optional cron expression
  `timezone`          VARCHAR       IANA timezone
  `timeout_seconds`   INTEGER       Execution timeout
  `retry_policy`      JSONB         Retry configuration
  `created_at`        TIMESTAMPTZ   Creation time
  `updated_at`        TIMESTAMPTZ   Last update

### `executions`

  Column            Type          Notes
  ----------------- ------------- ---------------------------------
  `id`              UUID          Logical execution ID
  `job_id`          UUID          FK to jobs
  `status`          VARCHAR       queued/running/succeeded/failed
  `attempt_count`   INTEGER       Number of attempts
  `scheduled_for`   TIMESTAMPTZ   Intended occurrence
  `started_at`      TIMESTAMPTZ   Actual start
  `finished_at`     TIMESTAMPTZ   Completion
  `result`          JSONB         Optional result
  `error_message`   TEXT          Last error
  `created_at`      TIMESTAMPTZ   Creation time

### `execution_attempts` (recommended)

Store every attempt separately with `id`, `execution_id`,
`attempt_number`, `worker_id`, `status`, `started_at`, `finished_at`,
and `error_message`. Add unique constraint
`(execution_id, attempt_number)`.

### `job_events`

Append-only lifecycle events such as `job.created`, `job.scheduled`,
`execution.queued`, `execution.started`, `execution.succeeded`,
`execution.failed`, `execution.retry_scheduled`, and
`job.cancel_requested`.

### `outbox_events`

Suggested columns: `id`, `aggregate_id`, `event_type`, `payload`,
`created_at`, `published_at`, `publish_attempts`.

Add indexes based on query patterns: due jobs, user's job listing,
execution lookup, and unpublished outbox rows.

## 8. Go execution worker

### Worker pool

``` text
RabbitMQ consumer
      |
      v
message validation
      |
      v
bounded jobs channel
      |
      +--> worker goroutine 1
      +--> worker goroutine 2
      +--> worker goroutine 3
      +--> worker goroutine N
                  |
                  v
             executor
                  |
                  v
          PostgreSQL update
                  |
                  v
               ACK/retry
```

Use a bounded worker pool and broker prefetch to control concurrency and
memory. Do not spawn an unbounded goroutine for every message.

### Go concepts to demonstrate

-   Goroutines, channels, `select`.
-   `context.Context` for cancellation/deadlines.
-   `sync.WaitGroup`, mutexes, and race-free shared state.
-   Graceful shutdown on OS signals.
-   Error wrapping and structured logging.
-   Bounded worker pools and backpressure.
-   `go test -race`.

### Executor abstraction

``` go
type Executor interface {
    Execute(ctx context.Context, payload []byte) ([]byte, error)
}
```

A registry maps job type to handler:

``` text
report_generation -> ReportExecutor
email_delivery    -> EmailExecutor
webhook_delivery  -> WebhookExecutor
```

Validate job type and payload. Do not execute arbitrary user-supplied
code.

### Graceful shutdown

1.  Receive SIGTERM/SIGINT.
2.  Stop accepting new messages.
3.  Close/cancel the consumer safely.
4.  Allow in-flight jobs a bounded grace period.
5.  Persist final state where possible.
6.  ACK completed messages; do not ACK unfinished work.
7.  Close database and broker connections.

## 9. Suggested repository layout

``` text
distributed-job-scheduler/
├── services/
│   ├── control-plane/
│   │   ├── app/
│   │   │   ├── api/{auth.py,jobs.py}
│   │   │   ├── core/{config.py,security.py,dependencies.py}
│   │   │   ├── models/{user.py,job.py}
│   │   │   ├── schemas/{auth.py,user.py,job.py}
│   │   │   ├── repositories/{user_repository.py,job_repository.py}
│   │   │   ├── services/{auth_service.py,job_service.py}
│   │   │   ├── db/session.py
│   │   │   └── main.py
│   │   ├── tests/
│   │   ├── alembic/
│   │   ├── .env.example
│   │   └── pyproject.toml
│   ├── scheduler/
│   │   ├── app/{scheduler,dispatcher,reconciliation}
│   │   └── pyproject.toml
│   └── execution-worker/
│       ├── cmd/worker/main.go
│       ├── internal/{config,domain,executor,worker,queue,repository,observability}
│       ├── tests/
│       └── go.mod
├── infrastructure/{docker,postgres,rabbitmq,redis,prometheus,grafana}/
├── deployments/{docker-compose.yml,k8s/}
├── docs/{hld.md,lld.md,database-schema.md,api-contracts.md,message-contracts.md,failure-scenarios.md,architecture-decisions/}
├── scripts/
├── Makefile
└── README.md
```

A monorepo keeps service code and shared contracts together while
preserving independent service boundaries. Each service should own its
dependencies, tests, configuration, and build process. Share versioned
contracts where appropriate; avoid casually sharing internal
implementation packages.

## 10. Design patterns and SOLID

  Pattern                Example
  ---------------------- --------------------------------------------------
  Strategy               Retry/backoff policies
  Factory/Registry       Resolve job type to executor
  Repository             Encapsulate PostgreSQL access
  Adapter                RabbitMQ, Redis, notification providers
  State                  Job/execution lifecycle transitions
  Observer/events        Lifecycle events for logs/metrics
  Dependency Injection   Inject repositories, broker, clock, executors
  Builder                Complex test fixtures/configuration where useful

Apply SOLID:

-   **Single Responsibility:** routers handle HTTP, services business
    rules, repositories persistence.
-   **Open/Closed:** add executors through registration rather than
    rewriting orchestration.
-   **Liskov Substitution:** executor implementations honor the same
    contract.
-   **Interface Segregation:** keep interfaces small.
-   **Dependency Inversion:** orchestration depends on abstractions, not
    infrastructure details.

Use patterns to solve real problems, not just to increase the pattern
count.

## 11. Linux and networking

Practise these while operating the project:

  Area          Commands
  ------------- -------------------------------------------
  Processes     `ps`, `top`, `htop`, `pgrep`, `kill`
  Memory        `free`, `vmstat`
  Disk          `df`, `du`, `iostat`
  Sockets       `ss`, `lsof`
  Networking    `ip`, `ping`, `curl`, `dig`, `traceroute`
  Logs          `journalctl`, `tail`, `grep`
  Services      `systemctl`
  Permissions   `chmod`, `chown`, `umask`

Understand process vs thread vs goroutine, file descriptors, signals,
TCP lifecycle, DNS, TLS, ports/sockets, CPU/memory/disk/network
bottlenecks, systemd services, and graceful shutdown.

Failure exercises: kill a worker mid-job, stop RabbitMQ, stop
PostgreSQL, inspect open sockets/file descriptors, send SIGTERM, and
verify recovery.

## 12. Docker and Kubernetes

### Docker

Create separate images for FastAPI, scheduler, and Go worker. Use
Compose for PostgreSQL, RabbitMQ, and later Redis/Prometheus/Grafana.
Use health checks, non-root users, minimal runtime images, pinned
dependencies, and environment-based configuration. Never bake secrets
into images.

### Kubernetes

Deploy separate workloads for API, scheduler, and Go workers. Learn:

-   Pods, Deployments, Services.
-   ConfigMaps and Secrets.
-   Readiness/liveness probes.
-   CPU/memory requests and limits.
-   Horizontal Pod Autoscaler.
-   Rolling updates and rollbacks.
-   Persistent volumes and StatefulSets where appropriate.
-   Graceful termination and termination grace periods.
-   `kubectl` logs, events, and debugging.

Scale workers using queue depth, processing latency, and resource
utilization---not CPU alone.

## 13. Observability

### Prometheus metrics

``` text
jobs_submitted_total
jobs_completed_total
jobs_failed_total
jobs_retried_total
job_execution_duration_seconds
queue_depth
worker_active_count
worker_heartbeat_age_seconds
scheduler_lag_seconds
outbox_pending_count
```

Use counters for totals, gauges for current values, and histograms for
durations. Avoid high-cardinality labels such as raw user IDs, job IDs,
or execution IDs.

### Structured logs

Useful fields: `job_id`, `execution_id`, `attempt`, `worker_id`,
`job_type`, `duration_ms`, `status`, `error`. Never log passwords, JWT
secrets, or sensitive payload contents.

### Distributed tracing

``` text
HTTP request
 -> FastAPI
 -> PostgreSQL
 -> Scheduler
 -> RabbitMQ publish
 -> RabbitMQ consume
 -> Go worker
 -> Executor
 -> PostgreSQL update
```

Use OpenTelemetry and propagate trace context through RabbitMQ headers.

### Dashboards

-   Jobs submitted/completed/failed.
-   Queue depth and oldest-message age.
-   Execution duration percentiles.
-   Active workers and heartbeat age.
-   Retry and DLQ rates.
-   Scheduler lag and outbox backlog.
-   API latency and error rate.

## 14. Failure scenarios

  -----------------------------------------------------------------------
  Failure                             Expected behavior
  ----------------------------------- -----------------------------------
  API crashes                         Restart; persisted jobs remain in
                                      PostgreSQL

  Scheduler crashes before publish    Outbox publisher retries pending
                                      record

  RabbitMQ unavailable                Publisher retries; outbox remains
                                      pending

  Worker crashes before ACK           Message may redeliver; idempotency
                                      protects effects

  Worker hangs                        Timeout/cancellation and recovery
                                      policy apply

  PostgreSQL unavailable              Do not ACK work whose outcome
                                      cannot be persisted

  Redis unavailable                   Durable records remain safe;
                                      coordination-dependent operations
                                      fail safely or use DB strategy

  Duplicate message                   Check execution identity/state

  Invalid job type                    Permanent failure/DLQ

  Retry limit reached                 Mark failed and preserve
                                      diagnostics

  Two schedulers see same job         Atomic claim/unique occurrence
                                      constraint

  User accesses another user's job    Ownership check denies access
  -----------------------------------------------------------------------

For every scenario document: reproduction steps, expected logs/metrics,
PostgreSQL state, recovery behavior, and whether manual intervention is
needed.

## 15. Eight-milestone implementation roadmap

### Milestone 1 --- API, authentication, PostgreSQL

-   [ ] Create monorepo and FastAPI app/config.
-   [ ] Set up PostgreSQL, SQLAlchemy, Alembic.
-   [ ] Create users table.
-   [ ] Implement registration and password hashing.
-   [ ] Implement login and JWT access tokens.
-   [ ] Implement JWT authentication dependency and `/auth/me`.
-   [ ] Create jobs table.
-   [ ] Implement job create/list/get/update/cancel.
-   [ ] Enforce user ownership on every job operation.
-   [ ] Add validation, error handling, tests, `.env.example`, README.

**Do not add RBAC, Redis, RabbitMQ, Celery, or Go workers yet.**

Definition of done: users can register/login; protected routes reject
invalid tokens; users can manage only their own jobs; migrations and
tests pass.

### Milestone 2 --- Go worker pool without RabbitMQ

-   [ ] Create Go worker service.
-   [ ] Define job/executor domain types.
-   [ ] Implement executor interface and registry.
-   [ ] Build bounded worker pool with goroutines/channels.
-   [ ] Add context cancellation/timeouts.
-   [ ] Add graceful shutdown.
-   [ ] Add tests and `go test -race`.
-   [ ] Run sample jobs from an in-memory source.

Definition of done: bounded concurrent execution, cancellation, and
shutdown work without goroutine leaks.

### Milestone 3 --- RabbitMQ

-   [ ] Run RabbitMQ locally.
-   [ ] Define message contract.
-   [ ] Publish messages from dispatch component.
-   [ ] Consume messages in Go workers.
-   [ ] Configure durable queues and persistent messages.
-   [ ] Enable manual ACK and publisher confirms.
-   [ ] Configure prefetch/backpressure.
-   [ ] Add retry routing and DLQ.
-   [ ] Add idempotency checks.
-   [ ] Test crashes and duplicate delivery.

Definition of done: job travels from API/database through RabbitMQ to Go
worker and produces a durable execution result.

### Milestone 4 --- Scheduler and recurring jobs

-   [ ] Add scheduler service.
-   [ ] Find due jobs efficiently.
-   [ ] Implement one-time jobs.
-   [ ] Add recurring schedules.
-   [ ] Add timezone-aware cron support.
-   [ ] Define missed-run behavior.
-   [ ] Claim due occurrences atomically.
-   [ ] Test multiple scheduler instances.
-   [ ] Publish due executions to RabbitMQ.

### Milestone 5 --- Reliability and Redis

-   [ ] Add transactional outbox and publisher.
-   [ ] Handle publisher confirms and retries.
-   [ ] Add reconciliation for stuck executions.
-   [ ] Add worker heartbeats.
-   [ ] Add leases only where needed.
-   [ ] Introduce Redis for locks/heartbeats if justified.
-   [ ] Add retry backoff and jitter.
-   [ ] Add cancellation behavior.
-   [ ] Test broker/database/scheduler/worker failures.

### Milestone 6 --- Docker, Linux, CI

-   [ ] Dockerfile for each service.
-   [ ] Docker Compose for local dependencies.
-   [ ] Health checks and non-root containers.
-   [ ] Environment/secrets handling.
-   [ ] CI for Python tests/lint.
-   [ ] CI for Go tests, formatting, vet, race tests.
-   [ ] Practise Linux process/network/log troubleshooting.

### Milestone 7 --- Kubernetes and observability

-   [ ] Deploy API, scheduler, and workers.
-   [ ] Add readiness/liveness probes.
-   [ ] Set resource requests and limits.
-   [ ] Add rolling updates.
-   [ ] Add Prometheus metrics and Grafana dashboards.
-   [ ] Add OpenTelemetry tracing.
-   [ ] Propagate trace context across RabbitMQ.
-   [ ] Test worker scaling and graceful termination.

### Milestone 8 --- Load testing and interview readiness

-   [ ] Generate representative workloads.
-   [ ] Load-test API and queue throughput.
-   [ ] Measure queue wait time and execution latency.
-   [ ] Profile Go CPU and memory.
-   [ ] Inspect PostgreSQL slow queries and indexes.
-   [ ] Test scaling and broker backpressure.
-   [ ] Document architecture decisions and failure scenarios.
-   [ ] Prepare HLD/LLD walkthrough.
-   [ ] Demo job creation, execution, retries, and monitoring.

## 16. Optional infrastructure-oriented extension

After the scheduler is stable, add an infrastructure executor to connect
the project to infrastructure/backend roles.

Possible job types: `vm_provision`, `vm_shutdown`, `vm_status_check`,
`storage_health_check`.

Start with a mock provider. Later explore a safe local Libvirt/KVM lab.
Topics include KVM/QEMU, Libvirt APIs, Open vSwitch, Ceph, IPMI/Redfish,
and infrastructure automation. Keep providers behind an
executor/provider interface; they are not core scheduler dependencies.

## 17. HLD and LLD interview questions

### HLD

1.  How would you support 100,000 users and a large number of scheduled
    jobs?
2.  How would you scale to thousands of concurrent executions?
3.  What if a worker crashes during execution?
4.  What if RabbitMQ is unavailable?
5.  How do multiple schedulers avoid duplicate dispatch?
6.  How do recurring jobs work across timezones?
7.  How do you handle missed schedule occurrences?
8.  How do you stop slow jobs exhausting worker capacity?
9.  How do you avoid retry storms?
10. How do you propagate traces across asynchronous messages?
11. How do you scale workers based on queue backlog?
12. What consistency guarantees does the system provide?

### LLD

1.  Design Job, Execution, and ExecutionAttempt entities.
2.  Design executor interface and registry.
3.  Implement a bounded Go worker pool.
4.  Implement retry strategies.
5.  Design repository interfaces.
6.  Model lifecycle transitions.
7.  Implement cancellation with `context.Context`.
8.  Design message validation/versioning.
9.  Design idempotency.
10. Design graceful shutdown.

### Trade-offs to explain

-   PostgreSQL vs Redis for durable state.
-   RabbitMQ vs Redis Streams or Kafka for task delivery.
-   At-least-once vs exactly-once claims.
-   Polling vs database notifications.
-   Redis locks vs PostgreSQL atomic claims.
-   One service vs separate scheduler and workers.
-   Celery vs custom Go execution plane.
-   Fixed worker pool vs dynamic concurrency.
-   Cron timezone, daylight-saving, and misfire semantics.

## 18. Learning resources

### Go

-   https://go.dev/doc/
-   https://go.dev/tour/
-   https://go.dev/doc/effective_go
-   https://go.dev/doc/articles/race_detector
-   https://pkg.go.dev/context
-   https://pkg.go.dev/sync

### Python and API

-   https://docs.python.org/3/
-   https://fastapi.tiangolo.com/
-   https://docs.pydantic.dev/
-   https://docs.sqlalchemy.org/
-   https://alembic.sqlalchemy.org/

### Messaging and data

-   https://www.rabbitmq.com/tutorials
-   https://redis.io/docs/
-   https://www.postgresql.org/docs/
-   https://microservices.io/patterns/data/transactional-outbox.html

### Containers and operations

-   https://docs.docker.com/
-   https://kubernetes.io/docs/
-   https://prometheus.io/docs/
-   https://grafana.com/docs/
-   https://opentelemetry.io/docs/
-   https://www.freedesktop.org/software/systemd/man/

### Optional infrastructure extension

-   https://libvirt.org/docs.html
-   https://www.openvswitch.org/
-   https://docs.ceph.com/
-   https://www.dmtf.org/standards/redfish

## 19. Architecture decisions to preserve

1.  PostgreSQL is the durable source of truth.
2.  RabbitMQ is the primary job-delivery broker.
3.  Go workers consume executable messages from RabbitMQ, not Redis.
4.  Redis is optional coordination/cache infrastructure, not a second
    job queue.
5.  Scheduler decides when; workers decide how.
6.  Use at-least-once delivery and idempotent processing; do not promise
    exactly-once execution.
7.  Use manual ACK and publisher confirms.
8.  Introduce transactional outbox when reliable DB-to-broker
    publication is implemented.
9.  Milestone 1 is only FastAPI, PostgreSQL, registration, login, JWT,
    and user-owned job CRUD.
10. Do not implement RBAC in this version.
11. Add infrastructure only after the current milestone works and is
    tested.
12. Document failure behavior and trade-offs, not only the happy path.

## 20. First task: finish Milestone 1

Start with this end-to-end flow:

``` text
Register user
  -> Hash password
  -> Save user in PostgreSQL
  -> Login
  -> Verify password
  -> Issue JWT
  -> Call protected endpoint
  -> Validate JWT
  -> Create job for authenticated user
  -> Read job from PostgreSQL
```

Once this works with tests, move to the Go worker pool. Do not start
with RabbitMQ, Redis, Kubernetes, or Celery before the basic request and
persistence lifecycle is solid.
