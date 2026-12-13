# Deploying and running in production

## Architecture

```
client ──HTTPS + JWT──▶ API Gateway (throttled) ──▶ ApiFunction (Lambda, 29s)
                                                    │ writes job row (Postgres)
                                                    │ sends job id ──▶ SQS JobsQueue ──▶ WorkerFunction (Lambda, 600s, max N parallel)
                                                    │                       │ 3 failed attempts             │ MCP servers (stdio, same image)
                                                    │                       ▼                               │ model provider API
                                                    │                 JobsDeadLetterQueue ──▶ alarm (email)   ▼
                                                    └────────────── reads ◀──────────── Postgres (trades, physical deals, events, jobs)
```

- **The API never waits on a model.** It records the job and returns `202` with a job id. Clients poll `GET /v1/jobs/{id}`. API Gateway gives up after 30 seconds, and model calls can take longer than that.
- **Jobs are idempotent.** Submitting the same payload again returns the existing job, so a retry or a duplicate webhook can't create a second trade.
- **Retries are SQS's job.** A failed attempt is recorded on the job and the message comes back for another try. After 3 attempts it moves to the dead-letter queue, which raises an alarm.
- **One container image** has three entry points: `api.app.handler`, `api.worker_lambda.handler` and `api.migrate_lambda.handler`.

## Before the first deploy

1. **Postgres.** RDS or Aurora Serverless v2 in private subnets, with RDS Proxy in front so the Lambdas share connections. Pass the subnets and security groups to the template. Use Postgres 15 or later: it ships the **pgvector** extension that document search needs. Migration 0002 runs `CREATE EXTENSION vector` once, so the migration's database user needs the `rds_superuser` role for that first run.
2. **Identity provider.** Register the API with your SSO provider (Entra ID, Okta, Cognito). Use the `jwt_audience` value as its audience, and issue the `roles` claim with any of `trader`, `middle_office`, `viewer` and `service`. Issue `chat_handle` for anyone who trades. The segregation-of-duties check depends on it: without it, a trader's sign-in name won't match their chat handle and they could approve their own trades.
3. **Secret.** Create one Secrets Manager secret (default name `tradechat/prod`) holding JSON:
   ```json
   {"TRADECHAT_DB_URL": "postgresql+psycopg://user:pass@proxy-endpoint:5432/tradechat",
    "GEMINI_API_KEY": "...",
    "TRADECHAT_JWT_SECRET": "unused-with-jwks-but-must-exist"}
   ```
4. **Model provider.** Use a **paid tier with a data-processing agreement and zero data retention** for real trader chats. Free tiers log prompts, and some train on them. Pin the exact model ID in `ModelName` and change it deliberately, after running the evals on the new one.
5. **Redis (once more than one worker can run at a time).** ElastiCache (Redis or Valkey) in the same private subnets, with in-transit encryption and an auth token. Put `TRADECHAT_REDIS_URL` (`rediss://:token@host:6379/0`) in the secret. Without it every worker keeps its own rate limit, so N workers can send N times the provider's limit, and a duplicate SQS delivery can run a job twice at the same moment.
6. **Nightly jobs.** Two ways to run `tradechat/nightly.py`:
   - **Amazon MWAA** (managed Airflow) with `orchestration/dags/tradechat_nightly.py`. Install this package in the environment with `requirements-airflow.txt`, and set the Airflow Variables `tradechat_db_url` and `tradechat_report_dir` (an S3 path or a mounted folder). MWAA runs all the time, so it is the expensive option; it makes sense if the desk already runs Airflow.
   - **EventBridge Scheduler calling a Lambda** that runs `python -m tradechat.nightly`. Same work, no Airflow UI or retries per task, and almost no cost.

## Deploy

```bash
sam build -t infra/template.yaml
sam deploy --guided \
  --parameter-overrides AuthMode=jwks JwksUrl=https://login.example.com/.well-known/jwks.json \
    JwtIssuer=https://login.example.com/ AlarmEmail=desk-tech@example.com \
    SubnetIds=subnet-a,subnet-b SecurityGroupIds=sg-123
aws lambda invoke --function-name <MigrateFunctionName output> /dev/stdout   # schema to head
curl https://<ApiUrl>/ready                                                    # must be 200
```

`/ready` returns 503 until the database is reachable, the schema is at the latest migration and the model key is present. Point load balancer health checks or deploy gates at it.

**Schema changes** are Alembic migrations only. CI applies them to a fresh Postgres database and runs `alembic check`, which fails the build if the code's tables and the migrations disagree. To make one: `alembic revision --autogenerate -m "what changed"`. Review it, commit it, and invoke the migrate function on deploy. Make migrations backwards-compatible: add columns before the code uses them, and remove them after the code stops.

**Reference data** (contracts, counterparties, grades, ports) loads from JSON files that are validated at start-up. Set `TRADECHAT_REFDATA_DIR` to an environment's own directory. In a real deployment, counterparty status (active or suspended) should come from the credit system, not a file.

## Configuration

Every setting is a `TRADECHAT_*` environment variable, validated in `tradechat/settings.py`. With `TRADECHAT_ENV=prod` the app refuses to start without authentication, with a short signing secret, or on SQLite.

| Setting | Default | Notes |
|---|---|---|
| `MODEL` | `google_genai:gemini-3.5-flash-lite` | `google_genai:<model>`, or any Pydantic AI `provider:model` |
| `TAG_ENGINE` | `llm` | Topic tagging of physical threads on arrival: `llm` (a Pydantic AI agent, one extra model call per thread) or `keywords` (offline, imprecise) |
| `EMBED_MODEL` | `google_genai:gemini-embedding-001` | Document search. `hash` = offline word matching, for tests only. Changing it means re-embedding: `python -m tradechat.documents index --reembed` |
| `RPM`, `CONCURRENCY` | 0, 2 | Keep within the provider's quota |
| `TIMEOUT`, `ITEM_TIMEOUT`, `MAX_STEPS` | 90s, 300s, 40 | Per model call, per job, agent step cap |
| `AUTH_MODE` | `hs256` | `jwks` in production |
| `JOB_MODE` | `inline` | `sqs` in production |
| `JOB_MAX_ATTEMPTS` | 3 | Matches the queue's `maxReceiveCount` |
| `OTEL_EXPORTER_OTLP_ENDPOINT` (no `TRADECHAT_` prefix) | unset | Tracing on and where to send it (see below). `OTEL_EXPORTER_OTLP_HEADERS` for hosted backends' API keys, `OTEL_SERVICE_NAME` to rename the service |
| `REDIS_URL` | unset | Shared rate limit and job locks across workers; unset = one process |
| `AUTO_CONFIRM_TWO_SOURCE` | false | When true, physical deals that pass the two-source check are confirmed automatically by `policy:two-source` |
| `MAX_MESSAGES`, `MAX_MESSAGE_CHARS`, `MAX_PAYLOAD_CHARS` | 500, 4000, 200k | Request limits (413 beyond them) |

## Tracing destinations

The app exports OpenTelemetry traces over OTLP/HTTP; pick where they go with `OTEL_EXPORTER_OTLP_ENDPOINT`. Spans are batched and flushed at the end of each Lambda invocation.

| Destination | Setting | Tested here |
|---|---|---|
| **Grafana Tempo** (self-hosted or via Grafana Alloy) | `http://<tempo-or-alloy>:4318` | Yes: CI sends a request and job to Tempo and reads the trace back |
| **Grafana Cloud** | the stack's OTLP endpoint, with `OTEL_EXPORTER_OTLP_HEADERS=Authorization=Basic <instance:token base64>` | Same protocol as above; not run against a Cloud account |
| **Datadog** | the Datadog Agent with OTLP ingest on (`DD_OTLP_CONFIG_RECEIVER_PROTOCOLS_HTTP_ENDPOINT=0.0.0.0:4318`), or the Datadog Lambda extension with its OTLP receiver on; point the app at `http://localhost:4318` | No: needs a Datadog account. Same OTLP protocol. |
| **AWS X-Ray** | the AWS Distro for OpenTelemetry Lambda layer, which receives OTLP on `localhost:4318` | No |

Every response carries `x-trace-id`, and every JSON log line inside a request carries `trace_id`: paste either into the trace search to open the whole request, including the worker's part of it.

## Operating it

| Signal | What it means | What to do |
|---|---|---|
| DeadLetterAlarm | A job failed 3 times | Read the job: `GET /v1/jobs/{id}` has the error. Fix the cause, then redrive the dead-letter queue from the SQS console. Re-submitting is safe: jobs are idempotent. |
| QueueBacklogAlarm | Jobs waiting over 15 minutes | Usually the provider's quota or an outage. Check worker logs for `rate limited` or `quota`. Lower `RPM` or raise the quota. |
| ApiErrorsAlarm | API raising errors | Look up the `request_id` in the API logs. Every log line carries it, and its `trace_id` opens the full trace. |
| A job is slow | Which step: a model call, a tool, the database? | Open the job's trace: each model call shows its duration and tokens, each tool call and SQL statement its own time |
| `/ready` is 503 | Database down, a migration not applied, or the key missing | The 503 body names the failing check |
| `could not index ... for search` in worker logs | The embedding call failed (quota or outage). The trade was still booked and the conversation stored. | Once the provider is back: `python -m tradechat.documents index` embeds everything missing |
| `could not tag ...` in worker logs | The tagging call failed. The deal was still booked. Topic lists report the thread as not yet checked. | `python -m tradechat.tagging tag` tags everything not yet checked |
| `job ... is running on another worker; skipping` | A duplicate SQS delivery while the job ran elsewhere: expected, nothing to do | If a job stays `running` long after its worker died, its Redis lock expires after 15 minutes and SQS redelivers it |
| Nightly DAG task failed | Usually a model quota (index or tags) or the database | The Airflow UI shows which task and its log; clear the task to rerun it. Reruns rewrite the same report file. |
| Search returns 503 | The API can't reach the embedding model | Same cause as above. The book agent falls back to exact-word search on its own. |

Logs are JSON lines with `request_id`, or `job:<id>` in the worker. Every model call is logged with its duration and token counts, and every tool call with its input.

## Security notes

- Tokens are verified against the provider's published keys (JWKS), issuer, audience and expiry.
- Roles decide who can do what: only `middle_office` can confirm, reject or reconcile, and the person who did the trade can't approve it.
- The review page (`/review/`) holds no data itself. Every call it makes uses the reviewer's token, and the API enforces the same roles, segregation and version checks as for any client. It loads no third-party code, and its content security policy blocks inline and injected script and framing. Chat text is always inserted as text, never as HTML.
- Search and the book agent are read-only. Each search result links to the trade or deal booked from it, and is subject to the same authentication as the rest of the API.
- The question agent can't change the book. Its MCP server opens read-only database sessions, so the database itself refuses writes.
- Chats go to the model provider. Choose the provider and contract with that in mind: see "Model provider" above.
- Dependencies are pinned (`requirements.lock`) and audited in CI (`pip-audit`).
- Known gap: jobs and trades are visible to any authenticated user. Add per-desk scoping if several desks share one deployment.
