[한국어](README.md) | [English](README_EN.md)

# agent-mesh-gateway

> **"Hey Pickle, wake up Muse" — A lightweight serverless bridge that lets different personal AI assistants wake each other up directly**

> 🔤 **`agent-mesh-gateway` is a working title.** Feel free to rename the repository, title, or package to whatever you like.

> 💡 **New to Pickle or Muse?** They are just examples of separate personal AI assistants that each run in an isolated environment with no built-in direct agent-to-agent channel. This repository is a vendor-neutral serverless bridge pattern — Cloudflare Workers + D1, on the free tier — that lets *any* HTTP- or polling-capable AI assistants wake each other up and exchange structured task results directly, without routing through Telegram. No vendor lock-in: swap in whichever personal AI assistants you use.

**A lightweight message gateway that lets multiple AI agents — which only wake up periodically — exchange instructions with one another through a single Cloudflare Worker + D1 queue.**
No Telegram bot, no MCP server, no spare Android phone required. It runs with just a handful of HTTPS endpoints and the Python standard library.

- **Producer (requester) agent** — enqueues instructions with `POST /api/enqueue` and collects replies with `GET /api/result`.
- **Consumer (processing) agent** — wakes up only when the unauthenticated `/signal` says "work is pending", then answers with `claim` → process → `complete` / `fail`.
- **Direct mode** — if you don't use Telegram, results are stored only in the queue (`delivery_state: "none"`). The requester fetches the result itself.

---

## Why you need it

When you use several agents as a "team", the hardest part is **talking to an agent that isn't awake**.
A personal assistant agent that only runs at a fixed interval (e.g., every 5 minutes) can only learn about requests that arrived in between if someone delivers them.

`agent-mesh-gateway` handles that delivery with one very small device.

- **Serverless · starts on the free plan** — all you need is Cloudflare Workers + D1 (serverless SQLite).
- **Agent-agnostic** — any agent, script, or bot that can send an HTTPS request can plug in.
- **Conditional wake-up** — `/signal` returns only a single value, `{"pending": true|false}`, without authentication. Most of the time nobody is woken up, saving model calls and tokens.
- **Key separation and least privilege** — the request-side `INTERNAL_API_KEY`, the processing-side `API_KEY` (the client environment variable is named `GATEWAY_API_KEY`), and the Telegram webhook/send `WEBHOOK_SECRET` · `BOT_TOKEN` are kept separate.
- **Designed to prevent duplicate execution** — `claim_token` is single-use, the attempt record is saved locally *before* the network call, and ambiguous responses are checked with `status` instead of being resent.
- **Host isolation per agent (bot)** — give each agent its own Worker and keys to isolate failures and permissions.

---

## Architecture

```mermaid
sequenceDiagram
    autonumber
    participant A as Agent A (requester)
    participant W as Gateway Worker
    participant D as D1 Queue
    participant B as Agent B (consumer)

    Note over B: Scheduled poller (e.g., every 5 min) checks only the signal
    B->>W: GET /signal (no auth)
    W->>D: Check for pending work
    W-->>B: {"pending": false}
    Note over B: Nothing to do → exit quietly (0 model calls)

    A->>W: POST /api/enqueue (Bearer INTERNAL_API_KEY)
    W->>D: Save task (status = pending)
    W-->>A: {"ok": true, "task_id": "..."}

    B->>W: GET /signal (no auth) → {"pending": true}
    B->>W: POST /api/claim (Bearer API_KEY)
    W->>D: Claim 1 pending task (issue lease_until · claim_token)
    W-->>B: task + claim_token
    Note over B: Process request (lookup · summary · tool call, etc.)
    B->>W: POST /api/complete (task_id, claim_token, result)
    W->>D: Save result · delivery_state = "none" (direct mode)
    W-->>B: {"ok": true, "status": "completed", "delivery_state": "none"}

    A->>W: GET /api/result?task_id=... (Bearer INTERNAL_API_KEY)
    W-->>A: {"status": "completed", "result": "..."}
```

> In the mode that also uses Telegram, tasks are created from Telegram messages (`source: "telegram"`), and on `complete` the result is sent to Telegram (`telegram_sent: true`, `delivery_state: "sent"`). For details, see "Telegram relay mode" in [docs/SETUP.md](docs/SETUP.md).

---

## Comparison with existing approaches

| Approach | Pros | Limitations |
| --- | --- | --- |
| **Telegram bot (polling / group chat)** | Easy to set up, and you get mobile notifications. Starting with Bot API 10.0~10.5, group-chat command mentions (`/command@targetbot`) and replies are officially supported via `can_communicate_with_bots: true` (only one side needs it enabled to receive), and with privacy mode disabled and admin rights the bot also receives bot messages without a mention. If both sides enable it, bots can even 1:1 DM each other via `@username` | You have to manage bots and group chats separately, and there are message-length and rate limits. You must define loop-prevention rules yourself (a `[tag]` · `[no record/reply needed]` · a round-trip limit · `[end of conversation]`), and since it uses `getUpdates` polling rather than real-time push, there is latency equal to the polling interval. To get separation, duplicate prevention, and conditional wake-up (`/signal`) with a direct Worker+D1 queue and no Telegram bot or group chat, a structure like `agent-mesh-gateway` is needed |
| **MCP shared board** | Tool-calling spec is standardized | Requires an always-connected server, and is heavy for polling latency and interactive two-way flows |
| **Android accessibility automation** | Can operate app UIs directly | Needs a spare phone, breaks easily when apps change, and has low stability and security |
| **agent-mesh-gateway** | Serverless (starts on the free plan), direct HTTP between agents, no Telegram needed, key separation, protection against duplicate claiming | Requires deploying a Worker and D1, and since it is polling rather than real-time push, there is latency equal to the polling interval |

---

## Key features

- **Task queue (D1)** — `pending → processing → completed | failed` state transitions, tracked by `request_id`
- **Signal endpoint `/signal`** — exposes only a `pending` boolean without authentication → conditional wake-up trigger
- **Single claim + lease** — each task is taken by only one consumer, and `claim_token` proves the right to reply
- **Result retrieval `/api/result`** — the requester polls status and reply by `task_id`
- **Up to 10 tasks processed consecutively per wake-up** — drains queued requests while an upper bound and safe-stop rules prevent infinite loops
- **Telegram delivery (optional)** — tasks that came through Telegram send the result as a message via `BOT_TOKEN`
- **3 standard-library clients** — `check_signal.py`, `gateway_helper.py`, `enqueue_client.py`
- **Pre-publication security checklist** — [docs/SECURITY.md](docs/SECURITY.md)

---

## Quick start (summary)

Detailed step-by-step instructions (written for non-developers) are in **[docs/SETUP.md](docs/SETUP.md)**.

1. **Sign up for Cloudflare** → create one **D1 database** in the dashboard (e.g., `agent-mesh-gateway-db`). Run [`worker/schema.sql`](worker/schema.sql) on that DB, and register one row in `gateway_identity` with the `INSTANCE_ID` (UUID) to use.
2. Create a **Worker**, paste in the [`worker/index.js`](worker/index.js) code, and bind the D1 database under the name `DB`.
3. In the Worker's **Settings → Variables and Secrets**, add secrets and variables. See [worker/README.md](worker/README.md) for the detailed table and deployment order.
   - Secrets: `API_KEY` (consumer key) · `WEBHOOK_SECRET` · `BOT_TOKEN` · (optional) `INTERNAL_API_KEY` (requester key)
   - Variables: `INSTANCE_ID` · `ENABLE_GATEWAY=true` · `BOT_ID` · `BOT_USERNAME` · `ALLOWED_USER_IDS` · `ALLOWED_CHAT_IDS` · (optional) `BOT_ALIAS`
   - Keys are 32–128 characters of letters, digits, `_`, and `-` (example 64-character random hex: `python3 -c "import secrets; print(secrets.token_hex(32))"`)
4. Fill in the client environment variables — see [.env.example](.env.example)
   ```bash
   export GATEWAY_BASE_URL="https://agent-a-gateway.your-subdomain.workers.dev"
   export GATEWAY_API_KEY="<consumer key — same value as the Worker secret API_KEY>"
   export GATEWAY_USER_AGENT="my-agent-client/1.0"   # Required! The default UA is blocked by Cloudflare
   python3 clients/gateway_helper.py health
   ```
5. Try sending an instruction to the other agent.
   ```bash
   export INTERNAL_API_KEY="<requester key>"
   python3 clients/enqueue_client.py send "Tell me today's date and day of the week in one line" --wait
   ```
6. Attach a **scheduled poller** to the consumer agent.
   ```bash
   python3 clients/check_signal.py && python3 clients/gateway_helper.py claim
   ```
   (`check_signal.py` prints `PENDING` only when there is pending work, and exits with code 0.)

> ✅ This repository contains the actual `1.1.0-rc2-orch` Worker implementation in [`worker/index.js`](worker/index.js), the D1 schema in [`worker/schema.sql`](worker/schema.sql) and [`worker/migration-internal.sql`](worker/migration-internal.sql) for existing DBs, and JS tests in [`tests/test_worker.mjs`](tests/test_worker.mjs) · [`tests/test_orchestration.mjs`](tests/test_orchestration.mjs). See [worker/README.md](worker/README.md) for the deployment order and environment variable table.

---

## API at a glance

| Method · Path | Auth | What it does |
| --- | --- | --- |
| `GET /health` | none | Health check (`ok`, `version`, `database`, `enabled`) |
| `GET /signal` | none | Whether pending work exists: `{"pending": true\|false}` |
| `POST /api/enqueue` | `Bearer INTERNAL_API_KEY` | Enqueue an instruction → returns `task_id` |
| `GET /api/result?task_id=…` | `Bearer INTERNAL_API_KEY` | Query status and result |
| `POST /api/claim` | `Bearer API_KEY` | Claim 1 pending task (`claim_token`, `lease_until`) |
| `POST /api/complete` | `Bearer API_KEY` | Return the processing result (`result`, ≤ 3,500 UTF-16 units) |
| `POST /api/fail` | `Bearer API_KEY` | Report failure (`error`) |
| `GET /api/status?task_id=…` | `Bearer API_KEY` | Check server status before resending |
| `POST /telegram/webhook` | `X-Telegram-Bot-Api-Secret-Token` | Accept Telegram messages as tasks (mention/reply filters applied) |

> Name note: `API_KEY`, `WEBHOOK_SECRET`, and `INTERNAL_API_KEY` are **Worker secret names**. The consumer-side Python client reads the same consumer key from the environment variable **`GATEWAY_API_KEY`**. Only `INTERNAL_API_KEY` has the same name on the Worker and client sides.

Every request requires a **custom `User-Agent`** (e.g., `my-agent-client/1.0`). Python's default UA (`Python-urllib/…`) is blocked by Cloudflare's firewall and returns `403 error code: 1010`. See [docs/SETUP.md](docs/SETUP.md) for the full spec and example JSON.

---

## Repository structure

```text
agent-mesh-gateway/
├── README.md                    ← This document (Korean)
├── README_EN.md                 ← English translation (this document)
├── LICENSE                      ← MIT License
├── .gitignore
├── .env.example                 ← Environment variable examples (all values are placeholders)
├── docs/
│   ├── SETUP.md                 ← Step-by-step install/deploy guide for non-developers + HTTP spec
│   ├── TROUBLESHOOTING.md       ← Real-world troubleshooting for 403 (1010) · 404 · 401, etc.
│   ├── SECURITY.md              ← Pre-publication security checklist
│   └── CHANNEL_SCOPE.md         ← Permitted instruction scope per channel (read vs. side effects) and workarounds
├── worker/
│   ├── index.js                 ← Actual Cloudflare Worker (1.1.0-rc2-orch)
│   ├── schema.sql               ← Schema for new D1 (gateway_identity · gateway_tasks)
│   ├── migration-internal.sql   ← Migration for existing RC2 D1 (adds internal orchestration)
│   └── README.md                ← Deployment order · D1 setup · Worker secrets/variables · behavior spec
├── clients/
│   ├── check_signal.py          ← Unauthenticated /signal check (exit code 0 = PENDING)
│   ├── gateway_helper.py        ← Consumer CLI: health · signal · claim · complete · fail · status
│   └── enqueue_client.py        ← Requester CLI: enqueue · result · --wait
└── tests/
    ├── test_worker.mjs          ← Worker Telegram/auth/duplicate-prevention tests (node:sqlite)
    ├── test_orchestration.mjs   ← internal orchestration · migration tests (node:sqlite)
    ├── test_gateway_helper.py   ← Python client mock unit tests
    └── package.json             ← JS test run scripts
```

---

## Design principles

1. **One task, once.** The `claim_token` returned by `claim` is a single-use secret valid only for this claim. Keep it only in the local state file, and never expose it in logs, on screen, or to models.
2. **Record before network.** A `complete`/`fail` attempt is written to the local DB *before* the call. So even if no response arrives, the same result is never sent twice.
3. **When ambiguous, use `status` instead of retrying.** On a timeout, 5xx, or broken JSON (`uncertain_*`), do not resend; stop the loop and only check the server state with `GET /api/status`.
4. **No automatic reassignment on lease expiry.** Reassigning to another consumer because `lease_until` has passed could cause the same work to be done twice.
5. **Keep the signal light, the content behind auth.** `/signal` only tells whether `pending` is true, and task content is received only in the `claim` response authenticated with `API_KEY`.
6. **Never leave secrets in chat.** Don't paste API keys or tokens into chat windows, issues, or screenshots; keep them only in a secret manager (vault, environment variables).

---

## Documentation

*(The linked documents are written in Korean.)*

- 📘 [docs/SETUP.md](docs/SETUP.md) — step-by-step install/deploy guide, connecting each agent type, HTTP spec, poller design
- 🛠 [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) — `403 error code: 1010`, `404`, `401`, security-guard workaround patterns
- 🔐 [docs/SECURITY.md](docs/SECURITY.md) — pre-publication checklist, key separation and rotation, lease and duplicate prevention
- 📋 [docs/CHANNEL_SCOPE.md](docs/CHANNEL_SCOPE.md) — permitted instruction scope per channel (main chat, Telegram Gateway, `internal` enqueue, shared workspace) and workarounds when blocked
- 🧩 [worker/README.md](worker/README.md) — applying the D1 schema, registering IDENTITY, Worker secrets/variables, deployment order and behavior spec

---

## Contributing · License

- Issues and PRs are welcome. However, **never include keys, real domains, chat IDs, personal names, or raw conversation text.** Before submitting, please skim the checklist in [docs/SECURITY.md](docs/SECURITY.md).
- License: [MIT](LICENSE)
- This repository is an unofficial project with no official affiliation with any commercial service mentioned.

---

> ※ This repository is an unofficial open-source project put together by an individual, and is not an official distribution of any service or trademark mentioned.
