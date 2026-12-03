# ZebraAlert

Alert intake, correlation and paging for ZebraOps: many sources → one alert model → recent changes and blast radius → the person on call. Nothing beyond that.

English | [中文](./README.md)

**Part of [ZebraOps](https://github.com/ZebraOps/zebraops)** — an AI-native operations platform. *Distinctive Clarity, Masterful Operations.*

<!-- zebra-platform-map: identical in all 10 repos; change one, change them all -->
> **One service of the ZebraOps platform.** Website <https://web.zops.org.cn> · Docs <https://web.zops.org.cn/docs.html> · One-command full demo: [ZebraDemo](https://gitlab.com/zebra-ops/zebraops)

| Service | Responsibility | Port |
| --- | --- | --- |
| [ZebraGateway](https://gitlab.com/zebra-ops/zebra-gateway) | Single entry: JWT auth, dynamic routes, allowlist, access log | 4121 |
| [ZebraRBAC](https://gitlab.com/zebra-ops/zebra-rbac) | Users, departments, roles, permission points, menu tree | 4122 |
| [ZebraCICD](https://gitlab.com/zebra-ops/zebra-cicd) | Applications, builds, releases, K8s clusters and hosts | 4123 |
| [ZebraRAG](https://gitlab.com/zebra-ops/zebra-rag) | Knowledge base, chunking, retrieval, evaluation | 4124 |
| [ZebraAgent](https://gitlab.com/zebra-ops/zebra-agent) | Agent, MCP tool surface, XiaoMa assistant | 4125 |
| [**ZebraAlert**](https://gitlab.com/zebra-ops/zebraalert) | Alert ingest, normalize, noise control, on-call, incidents | 4127 |
| [ZebraJob](https://gitlab.com/zebra-ops/zebrajob) | Scheduler kernel, multi-step orchestration, approvals, retries | 4128 |
| [ZebraAdmin](https://gitlab.com/zebra-ops/zebra-admin) | Web console (React, the only frontend) | 4120 |
| [ZebraWeb](https://gitlab.com/zebra-ops/zebraweb) | Website (static single page, bilingual) | 5173 |
| [ZebraDemo](https://gitlab.com/zebra-ops/zebraops) | Demo stack orchestration + project overview | 8080 |

## 🚧 Scope boundary

ZebraAlert does not store metrics, logs or traces, does not decide root cause and does not execute remediation. Original payloads stay in their source systems — the alert carries only a `source_ref` link back. Automated response belongs to ZebraAgent (playbooks, approvals, rollback).

## 📋 What it does

| Capability | Implementation |
|---|---|
| Multi-source intake | Alertmanager webhook v4, CloudEvents 1.0, Zabbix (severity 0–5 → P0/P1/P2), generic JSON, and config-only **field mapping templates** (`/alert/api/ingest/map/{name}`) — a new source needs no code |
| Normalize + dedupe | One signal model (`signal_kind` + `entity`). The fingerprint is persisted (`UNIQUE(source_id, dedupe_key)`) and includes the entity, so re-sends bump `repeat_count` while two hosts firing the same rule stay two alerts |
| Noise control | Label-matcher silences, **flapping suppression** (≥3 resolve/fire flips in 30 min stops instant pushes, resolve notices still go out), **parent-over-child suppression** (host/node/cluster). All decisions land in `alert_events` |
| Change correlation | Read-only query into `zebra_cicd` for releases of the same service in a window (default 6 h, max 5 rows), attached as `related_changes` |
| Blast radius | Platform topology (`agent_api /api/topology`) queried once per **new** trigger; snapshot stored in `alerts.related_topology` with direct dependents, transitive reach and outbound dependencies |
| Routing | **Channels** (`feishu` / `webhook` / `log`), **routes** (severity, service, environment, name-contains; ascending `priority`, first match wins), **on-call rotations** |
| On-call | hour/day/week/month rotations with `handoff_time`, overrides and swaps, calendar views, direct reassignment with notifications, 409 on overlapping overrides, Feishu `@`-mentions, workdays-only plus holidays and make-up workdays |
| Batch actions | Ack or silence up to 200 alerts per call; response returns `updated` and `missing` |
| Incidents (L4) | Grouped by `service\|environment` in a 30-minute window; severity is the worst member; auto-close when all members resolve |
| Metrics | MTTA / MTTR / noise ranking / short-lived / suppressed, hourly series, per-channel health |
| Probes | Active `http` / `tcp` / `promql` checks with consecutive-failure / consecutive-success state machine |
| Playbooks | Match rules with cooldown; ZebraAlert only **triggers** a ZebraJob runbook |
| Daily digest | P2 and flapping alerts folded into one message |

## 🧭 Architecture

```
 Alertmanager / Zabbix / CloudEvents / scripts / probes
          |  webhook, X-Alert-Token (no JWT at the edge)
          v
  ZebraGateway -- /alert --> ZebraAlert :4127
                              |
   normalize -> fingerprint -> correlate -> suppress -> route -> channel
                    |             |                        |
                    |             |                        +--> Feishu / webhook / log
                    |             +--> zebra_cicd (read-only SQL)
                    +--> agent_api /api/topology (snapshot only)
                              |
                              v
                    PostgreSQL  zebra_alert   ^  ZebraJob: tick, escalate, digest
```

Schema migrations are managed with **alembic** (`migrations/`, boot runs `alembic upgrade head` with a raw-SQL fallback); the original `sql/` files are kept as the source of truth. The service is stateless; all state lives in `zebra_alert`.

## 🚀 Quick start

```bash
# 1) database (once)
docker exec zebra-pg psql -U zebra -d postgres -c "CREATE DATABASE zebra_alert;"

# 2) service on 127.0.0.1:4127
export ZEBRA_ALERT_DSN="postgresql://zebra:***@127.0.0.1:15432/zebra_alert"
export ZEBRA_ALERT_CICD_DSN="postgresql://zebra:***@127.0.0.1:15432/zebra_cicd"
export ZEBRA_ALERT_AUTOINIT=1
python -m uvicorn app.main:app --host 127.0.0.1 --port 4127

# 3) acceptance (16 assertions, PASS/FAIL per line)
python scripts/acceptance.py http://127.0.0.1:4127

# unit tests, no database needed
python -m pytest tests -q
```

| Variable | Default | Purpose |
|---|---|---|
| `ZEBRA_ALERT_DSN` | local `zebra_alert` on :15432 | main database |
| `ZEBRA_ALERT_INGEST_TOKEN` | empty | when set, ingest requires `X-Alert-Token` |
| `ZEBRA_ALERT_INTERNAL_SCHED` | 1 | built-in probe/escalation thread; set **0** when ZebraJob drives `probes/tick` and `escalate/run` |

Other variables are documented in `app/config.py`.

Point an Alertmanager receiver at `/alert/api/ingest/alertmanager` with `send_resolved: true` and the `X-Alert-Token` header.

`scripts/am_smoke.py` drives a real Alertmanager through firing → repeat → resolved: a repeat is `repeated`, not a new alert, and a resolve closes the existing row (`docs/evidence/cleanup-am-incidents-2026-11-24.txt`).

## 🔌 HTTP API summary

| Endpoint | Notes |
|---|---|
| `GET /health`, `/alert/health`, `/stats` | health with DB probe; counts |
| `POST /ingest/{alertmanager\|generic\|zabbix\|cloudevents}` | four formats; CloudEvents idempotent on CE `id` |
| `POST /ingest/map/{name}`, `/mappings/{name}/test` | ingest through a template; dry-run test |
| `GET/PUT /mappings`; `DELETE /mappings/{name}` | mapping templates |
| `GET /alerts`, `/alerts/{id}` | list (firing first); detail + timeline + pushes |
| `POST /alerts/{id}/ack`, `/alerts/{id}/silence`, `/alerts/ack-batch`, `/alerts/silence-batch`, `/silences` | single, bulk (≤200), global silence |
| `GET /metrics`, `/metrics/series`, `/channels/health` | metrics, hourly buckets, per-channel health |
| `GET/POST /probes`; `PATCH/DELETE /probes/{id}`; `GET /probes/{id}/runs` | probe CRUD and run history |
| `POST /probes/tick`, `/probes/{id}/run` | scheduled and manual execution |
| `GET/PUT/DELETE /channels`, `/routes`, `/contacts` | channel, route and contact config; DELETE on `/{name}` |
| `POST /routes/preview` | matched route, channels, on-call; no send |
| `GET /oncall`, `/oncall/calendar` | who is on call; shifts laid out per day |
| `PUT /oncall`, `/oncall/assign`, `/oncall/holidays` | rotation config, reassignment, holidays |
| `GET/POST/DELETE /oncall/overrides` | temporary swaps |
| `POST /escalate/run`, `/digest/send`, `/maintenance/prune`, `/maintenance/stale` | escalation sweep, digest (`dry=1`), TTL, stale cleanup |
| `GET/POST /playbooks`; `DELETE /playbooks/{id}` | binding rules |
| `GET /playbook-runs` | trigger records |
| `GET /incidents`; `POST /incidents/{id}/close`, `/incidents/backfill` | incidents, manual close, backfill |

## 🧠 Design decisions

1. **First match wins, no stacking.** Three channels means three groups each re-decide whether to act; broadcast by listing several channels on one route.
2. **Skipped is not failed.** Silence, cooldown and flapping are policy working. Channel health divides by `sent + failed`, and an all-skipped channel reports `null`, not 0 % — otherwise good noise reduction looks like a broken channel.
3. **Suppressed is not dropped.** Child alerts stay stored, queryable and correlated; only the push is withheld, and they are re-pushed when the parent resolves.
4. **Dedupe lives in Postgres and includes the entity.** Upstream re-sends every 30 s and the process restarts; and `name + service + environment` once merged two hosts' `NodeDown` into one row, corrupting suppression.
5. **Blast radius is a snapshot.** A postmortem needs the graph as it was, and the alert path must not block on topology during a storm.
6. **Mapping templates are not a query language.** `a.b.c` plus `|` candidates covers "the field names differ"; JSONPath would turn a template into a program nobody reviews.
7. **Unknown status strings mean firing.** A missed alert costs more than a false one; only `resolved/ok/recovered/closed` count as recovery.
8. **Rotations first, overrides second.** Leave is an exception the rotation must not overwrite, and a failed change notification does not roll back the assignment — the edit is the fact, the message is the courtesy.
9. **Overlapping overrides get 409.** Two records for one slot make "who is on call" depend on query order; touching intervals do not conflict.
10. **Business-day rules apply to day rotations only.** Removing weekends from a weekly rotation makes "one week" five days.
11. **Bulk actions cap at 200.** "Select all, ack" on 3,000 rows switches the alert system off; that calls for better grouping rules.
12. **Playbooks fire on `ingested`/`reopened` with a cooldown.** An incident re-sends every 30 s; without both guards the runbook becomes the storm.

## 📌 Known limitations

1. **Holidays are maintained by hand.** No holiday-feed sync; about 20 days a year are entered manually, and a missed national holiday becomes an ordinary working day with a normal rotation.
2. **@-mentions need a manually entered `open_id`.** No Feishu directory sync (needs contact permissions). And **a stale binding fails silently**: after an `open_id` changes, pushes fall back to plain text while channel health still reports success.
3. **@ syntax is Feishu-only.** WeCom `@userid` and DingTalk `@phone` are not implemented; the `channel` column is already there.
4. **Override conflicts are checked one record at a time** (left-closed, right-open). No bulk validation when importing a roster.
5. **Change correlation matches service names exactly** (case-insensitive) against `deploy_tasks`, max 5 rows; non-standard naming lowers the hit rate.
6. **Correlation reads `zebra_cicd` with raw SQL**, not the CICD API, so schema changes require editing `correlate.py`.
7. **Probe executors are http/tcp/promql only.** No SNMP, JMX, SQL assertions or Kafka lag.
8. **Incidents aggregate on `service|environment` only.** One failure split across naming variants becomes several incidents. Grouping by topology is deliberately not used: topology changes, incidents should be stable.
9. **Expired approvals have no TTL here.** `job_approvals` belongs to ZebraJob, so reaping has to be implemented there.

## 📄 License

Apache-2.0. See [LICENSE](./LICENSE) and [NOTICE](./NOTICE).
