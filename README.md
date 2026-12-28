# agent-mesh-gateway

> **"피클아, 뮤즈 좀 깨워줘" — 서로 다른 AI 비서를 잇는 초경량 직통 통신망**

> 🔤 **`agent-mesh-gateway`는 임시 이름(가칭)입니다.** 저장소 이름·제목·패키지명은 편한 대로 바꾸셔도 됩니다.

**주기적으로만 깨어나는 여러 AI 에이전트가, Cloudflare Worker + D1 큐 하나로 서로 지시를 주고받게 하는 초경량 메시지 게이트웨이**입니다.
텔레그램 봇도, MCP 서버도, 여분의 안드로이드 폰도 필요 없습니다. HTTPS 엔드포인트 몇 개와 Python 표준 라이브러리만으로 동작합니다.

- **요청측(생산자) 에이전트** — `POST /api/enqueue`로 지시를 넣고 `GET /api/result`로 회신을 회수합니다.
- **처리측(소비자) 에이전트** — 무인증 `/signal`이 "대기 작업 있음"을 알려 줄 때만 깨어나 `claim` → 처리 → `complete` / `fail`로 답합니다.
- **직통 모드** — 텔레그램을 쓰지 않으면 결과가 큐에만 저장됩니다(`delivery_state: "none"`). 요청측이 직접 결과를 가져갑니다.

---

## 왜 필요한가

여러 에이전트를 "팀"처럼 쓸 때 가장 어려운 것은 **깨어나 있지 않은 에이전트에게 말을 거는 일**입니다.
정해진 주기(예: 5분)에만 실행되는 개인 비서 에이전트는, 그 사이에 들어온 요청을 누가 전달해 줘야 알 수 있습니다.

`agent-mesh-gateway`는 그 전달을 아주 작은 장치 하나로 해결합니다.

- **서버리스 · 무료 플랜에서 시작 가능** — Cloudflare Workers + D1(서버리스 SQLite)만 있으면 됩니다.
- **에이전트 종류를 가리지 않음** — HTTPS 요청을 보낼 수 있으면 어떤 에이전트·스크립트·봇이든 붙일 수 있습니다.
- **조건부 기상(conditional wake-up)** — `/signal`은 인증 없이 `{"pending": true|false}` 한 값만 돌려줍니다. 평소에는 아무도 깨우지 않아 모델 호출·토큰을 아낍니다.
- **키 분리와 최소 권한** — 요청용 `INTERNAL_API_KEY`, 처리용 `API_KEY`(클라이언트 환경변수 이름은 `GATEWAY_API_KEY`), 텔레그램 웹훅·발송용 `WEBHOOK_SECRET`·`BOT_TOKEN`을 따로 둡니다.
- **중복 실행을 막는 설계** — `claim_token`은 1회용, 시도 기록은 네트워크 호출 *전에* 로컬에 저장, 응답이 모호하면 재전송하지 않고 `status`로 확인합니다.
- **에이전트(봇)별 호스트 분리** — 에이전트마다 Worker와 키를 따로 두어 장애·권한을 격리합니다.

---

## 아키텍처

```mermaid
sequenceDiagram
    autonumber
    participant A as 에이전트 A (요청측)
    participant W as Gateway Worker
    participant D as D1 Queue
    participant B as 에이전트 B (처리측)

    Note over B: 예약 폴러(예: 5분)가 신호만 확인
    B->>W: GET /signal (무인증)
    W->>D: 대기 작업 여부 확인
    W-->>B: {"pending": false}
    Note over B: 할 일 없음 → 조용히 종료 (모델 호출 0)

    A->>W: POST /api/enqueue (Bearer INTERNAL_API_KEY)
    W->>D: 작업 저장 (status = pending)
    W-->>A: {"ok": true, "task_id": "..."}

    B->>W: GET /signal (무인증) → {"pending": true}
    B->>W: POST /api/claim (Bearer API_KEY)
    W->>D: 대기 1건 선점 (lease_until · claim_token 발급)
    W-->>B: task + claim_token
    Note over B: 요청 처리 (조회 · 요약 · 도구 호출 등)
    B->>W: POST /api/complete (task_id, claim_token, result)
    W->>D: 결과 저장 · delivery_state = "none" (직통)
    W-->>B: {"ok": true, "status": "completed", "delivery_state": "none"}

    A->>W: GET /api/result?task_id=... (Bearer INTERNAL_API_KEY)
    W-->>A: {"status": "completed", "result": "..."}
```

> 텔레그램을 함께 쓰는 모드에서는 작업이 텔레그램 메시지에서 만들어지고(`source: "telegram"`), `complete` 시 결과가 텔레그램으로 발송됩니다(`telegram_sent: true`, `delivery_state: "sent"`). 자세한 내용은 [docs/SETUP.md](docs/SETUP.md)의 "텔레그램 경유 모드"를 참고하세요.

---

## 기존 방식과 비교

| 방식 | 장점 | 한계 |
| --- | --- | --- |
| **텔레그램 봇 (폴링 / 그룹방)** | 설치가 쉽고 모바일 알림이 온다. Bot API 10.0~10.5부터 `can_communicate_with_bots: true`로 그룹방 명령 멘션(`/command@대상봇`)·답장을 공식 지원하고(한쪽만 켜도 수신), 프라이버시 모드 해제·관리자 권한 시 멘션 없는 봇 메시지도 받는다. 양쪽 모두 켜면 `@username`으로 봇끼리 1:1 DM도 가능 | 봇·그룹방을 따로 관리해야 하고, 메시지 길이·속도 제한이 있다. 무한 루프 방지 규칙(`[말머리]`·`[기록·답장 불필요]`·왕복 횟수 제한·`[대화 종료]`)을 직접 정해야 하며, 실시간 푸시가 아닌 `getUpdates` 폴링이라 주기만큼 지연된다. 텔레그램 봇·그룹방 없이 Worker+D1 직통 큐로 분리·중복 방지·조건부 기상(`/signal`)까지 하려면 `agent-mesh-gateway` 같은 구조가 필요하다 |
| **MCP 공용 게시판** | 도구 호출 규격이 표준화돼 있다 | 상시 연결된 서버가 필요하고, 폴링 지연과 대화형 양방향 흐름에는 무겁다 |
| **안드로이드 접근성 자동화** | 앱 UI를 그대로 조작할 수 있다 | 여분의 폰이 필요하고, 앱이 바뀌면 깨지기 쉬우며, 안정성·보안이 낮다 |
| **agent-mesh-gateway** | 서버리스(무료 플랜에서 시작), 에이전트 직통 HTTP, 텔레그램 불필요, 키 분리, 중복 선점 방지 | Worker·D1 배포가 필요하고, 실시간 푸시가 아닌 폴링이라 주기만큼 지연된다 |

---

## 주요 기능

- **작업 큐 (D1)** — `pending → processing → completed | failed` 상태 전이, `request_id`로 추적
- **신호 엔드포인트 `/signal`** — 인증 없이 `pending` 불리언만 노출 → 조건부 기상 트리거
- **1회 선점(claim) + 임대(lease)** — 한 작업은 한 처리자만 가져가며 `claim_token`으로 회신 권한을 증명
- **결과 회수 `/api/result`** — 요청측이 `task_id`로 상태와 회신을 폴링
- **1회 기상 최대 10건 연속 처리** — 쌓인 요청을 비우되 상한과 안전 중단 규칙으로 무한 루프를 막음
- **텔레그램 발송(선택)** — 텔레그램 경유 작업은 `BOT_TOKEN`으로 결과를 메시지로 보냄
- **표준 라이브러리 클라이언트 3종** — `check_signal.py`, `gateway_helper.py`, `enqueue_client.py`
- **공개 전 보안 체크리스트** — [docs/SECURITY.md](docs/SECURITY.md)

---

## 빠른 시작 (요약)

자세한 단계별 설명(비개발자용)은 **[docs/SETUP.md](docs/SETUP.md)** 에 있습니다.

1. **Cloudflare 가입** → 대시보드에서 **D1 데이터베이스** 하나를 만듭니다. (예: `agent-mesh-gateway-db`) 그 DB에 [`worker/schema.sql`](worker/schema.sql)을 실행하고, `gateway_identity`에 쓸 `INSTANCE_ID`(UUID)를 한 행 등록합니다.
2. **Worker**를 만들고 [`worker/index.js`](worker/index.js) 코드를 붙여넣은 뒤, D1을 `DB`라는 이름으로 바인딩합니다.
3. Worker **Settings → Variables and Secrets**에 시크릿과 변수를 넣습니다. 자세한 표와 배포 순서는 [worker/README.md](worker/README.md)를 보세요.
   - 시크릿: `API_KEY`(처리측 키) · `WEBHOOK_SECRET` · `BOT_TOKEN` · (선택) `INTERNAL_API_KEY`(요청측 키)
   - 변수: `INSTANCE_ID` · `ENABLE_GATEWAY=true` · `BOT_ID` · `BOT_USERNAME` · `ALLOWED_USER_IDS` · `ALLOWED_CHAT_IDS` · (선택) `BOT_ALIAS`
   - 키는 32~128자의 영문·숫자·`_`·`-` (64자 랜덤 16진수 예: `python3 -c "import secrets; print(secrets.token_hex(32))"`)
4. 클라이언트 환경변수를 채웁니다. — [.env.example](.env.example) 참고
   ```bash
   export GATEWAY_BASE_URL="https://agent-a-gateway.your-subdomain.workers.dev"
   export GATEWAY_API_KEY="<처리측 키 — Worker 시크릿 API_KEY와 같은 값>"
   export GATEWAY_USER_AGENT="my-agent-client/1.0"   # 필수! 기본 UA는 Cloudflare에 차단됨
   python3 clients/gateway_helper.py health
   ```
5. 다른 에이전트에 지시를 보내 봅니다.
   ```bash
   export INTERNAL_API_KEY="<요청측 키>"
   python3 clients/enqueue_client.py send "오늘 날짜와 요일을 한 줄로 알려줘" --wait
   ```
6. 처리측 에이전트에는 **예약 실행 폴러**를 붙입니다.
   ```bash
   python3 clients/check_signal.py && python3 clients/gateway_helper.py claim
   ```
   (`check_signal.py`는 대기 작업이 있을 때만 `PENDING`을 출력하고 종료 코드 0으로 끝납니다.)

> ✅ 이 저장소에는 실제 `1.1.0-rc2-orch` Worker 구현이 [`worker/index.js`](worker/index.js), D1 스키마 [`worker/schema.sql`](worker/schema.sql)·기존 DB용 [`worker/migration-internal.sql`](worker/migration-internal.sql), JS 테스트 [`tests/test_worker.mjs`](tests/test_worker.mjs)·[`tests/test_orchestration.mjs`](tests/test_orchestration.mjs)로 들어 있습니다. 배포 순서와 환경변수 표는 [worker/README.md](worker/README.md)를 보세요.

---

## API 한눈에 보기

| 메서드 · 경로 | 인증 | 하는 일 |
| --- | --- | --- |
| `GET /health` | 없음 | 상태 확인 (`ok`, `version`, `database`, `enabled`) |
| `GET /signal` | 없음 | 대기 작업 존재 여부 `{"pending": true\|false}` |
| `POST /api/enqueue` | `Bearer INTERNAL_API_KEY` | 지시 넣기 → `task_id` 반환 |
| `GET /api/result?task_id=…` | `Bearer INTERNAL_API_KEY` | 상태·결과 조회 |
| `POST /api/claim` | `Bearer API_KEY` | 대기 1건 선점 (`claim_token`, `lease_until`) |
| `POST /api/complete` | `Bearer API_KEY` | 처리 결과 회신 (`result`, ≤ 3,500 UTF-16 단위) |
| `POST /api/fail` | `Bearer API_KEY` | 실패 회신 (`error`) |
| `GET /api/status?task_id=…` | `Bearer API_KEY` | 재전송 전 서버 상태 확인 |
| `POST /telegram/webhook` | `X-Telegram-Bot-Api-Secret-Token` | 텔레그램 메시지를 작업으로 접수(멘션·답장 필터 적용) |

> 이름 구분: `API_KEY`·`WEBHOOK_SECRET`·`INTERNAL_API_KEY`는 **Worker 시크릿 이름**입니다. 처리측 Python 클라이언트는 같은 처리 키를 환경변수 **`GATEWAY_API_KEY`**로 읽습니다. `INTERNAL_API_KEY`만 Worker와 클라이언트에서 이름이 같습니다.

모든 요청에 **커스텀 `User-Agent`**(예: `my-agent-client/1.0`)가 필요합니다. Python 기본 UA(`Python-urllib/…`)는 Cloudflare 방화벽에 막혀 `403 error code: 1010`이 됩니다. 자세한 규격과 예시 JSON은 [docs/SETUP.md](docs/SETUP.md)를 보세요.

---

## 저장소 구조

```text
agent-mesh-gateway/
├── README.md                    ← 지금 이 문서
├── LICENSE                      ← MIT 라이선스
├── .gitignore
├── .env.example                 ← 환경변수 예시 (값은 모두 placeholder)
├── docs/
│   ├── SETUP.md                 ← 비개발자용 단계별 설치·배포 가이드 + HTTP 규격
│   ├── TROUBLESHOOTING.md       ← 403(1010)·404·401 등 실전 트러블슈팅
│   ├── SECURITY.md              ← 공개 전 보안 체크리스트
│   └── CHANNEL_SCOPE.md         ← 채널별 지시 가능 범위(조회 vs 부수효과)와 우회 경로
├── worker/
│   ├── index.js                 ← 실제 Cloudflare Worker (1.1.0-rc2-orch)
│   ├── schema.sql               ← 새 D1용 스키마 (gateway_identity · gateway_tasks)
│   ├── migration-internal.sql   ← 기존 RC2 D1용 마이그레이션 (internal 오케스트레이션 추가)
│   └── README.md                ← 배포 순서 · D1 초기화 · Worker 시크릿/변수 · 동작 규격
├── clients/
│   ├── check_signal.py          ← 무인증 /signal 확인 (종료 코드 0 = PENDING)
│   ├── gateway_helper.py        ← 처리측 CLI: health · signal · claim · complete · fail · status
│   └── enqueue_client.py        ← 요청측 CLI: enqueue · result · --wait
└── tests/
    ├── test_worker.mjs          ← Worker 텔레그램/인증/중복 방지 테스트 (node:sqlite)
    ├── test_orchestration.mjs   ← internal 오케스트레이션·마이그레이션 테스트 (node:sqlite)
    ├── test_gateway_helper.py   ← Python 클라이언트 모의 단위 테스트
    └── package.json             ← JS 테스트 실행 스크립트
```

---

## 설계 원칙

1. **한 작업은 한 번만.** `claim`이 돌려준 `claim_token`은 이번 선점에만 유효한 1회용 비밀값입니다. 로컬 상태 파일에만 두고 로그·화면·모델에는 내보내지 않습니다.
2. **네트워크보다 기록이 먼저.** `complete`/`fail` 시도는 호출 *전에* 로컬 DB에 먼저 적습니다. 그래서 응답을 못 받아도 같은 결과를 두 번 보내지 않습니다.
3. **모호하면 재시도 대신 `status`.** 타임아웃·5xx·깨진 JSON(`uncertain_*`)을 만나면 재전송하지 말고 반복을 멈춘 뒤 `GET /api/status`로 서버 상태만 확인합니다.
4. **임대 만료를 자동 재할당하지 않기.** `lease_until`이 지났다고 다른 처리자에게 다시 넘기면 같은 일을 두 번 하게 될 수 있습니다.
5. **신호는 가볍게, 내용은 인증 뒤에.** `/signal`은 `pending` 여부만 알려 주고, 작업 내용은 `API_KEY`로 인증한 `claim` 응답으로만 받습니다.
6. **비밀은 채팅에 남기지 않기.** API 키·토큰을 채팅창·이슈·스크린샷에 붙여넣지 않고, 비밀 관리자(볼트·환경변수)에만 둡니다.

---

## 문서

- 📘 [docs/SETUP.md](docs/SETUP.md) — 설치·배포 단계별 가이드, 에이전트 유형별 연결, HTTP 규격, 폴러 설계
- 🛠 [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) — `403 error code: 1010`, `404`, `401`, 보안 가드 우회 패턴
- 🔐 [docs/SECURITY.md](docs/SECURITY.md) — 공개 전 체크리스트, 키 분리·회전, 리스·중복 방지
- 📋 [docs/CHANNEL_SCOPE.md](docs/CHANNEL_SCOPE.md) — 채널별 지시 가능 범위(메인 채팅·텔레그램 Gateway·`internal` enqueue·공유 워크스페이스)와 막혔을 때 우회 경로
- 🧩 [worker/README.md](worker/README.md) — D1 스키마 적용·IDENTITY 등록·Worker 시크릿/변수 설정·배포 순서와 동작 규격

---

## 기여 · 라이선스

- 이슈·PR 환영합니다. 다만 **키·실제 도메인·채팅 ID·개인 이름·대화 원문은 절대 포함하지 마세요.** 올리기 전 [docs/SECURITY.md](docs/SECURITY.md)의 체크리스트를 한 번 훑어 주세요.
- 라이선스: [MIT](LICENSE)
- 이 저장소는 언급된 어떤 상용 서비스와도 공식 제휴 관계가 없는 비공식 사례입니다.

---

## English Summary

**agent-mesh-gateway** is a tiny serverless message gateway that lets periodically-running AI agents exchange requests and replies through a single Cloudflare Worker + D1 queue. No Telegram bot, no MCP server, no spare Android phone.

- Producer agents call `POST /api/enqueue` (Bearer `INTERNAL_API_KEY`) and read the reply from `GET /api/result?task_id=…`.
- Consumer agents wake up only when the credential-free `GET /signal` returns `{"pending": true}`, then run `POST /api/claim` → process → `POST /api/complete` (or `/api/fail`) with the one-time `claim_token`.
- Results can stay in the queue (`delivery_state: "none"`) or be delivered through Telegram if `BOT_TOKEN` is configured.
- All clients are Python standard library only, use a **custom `User-Agent`** (required to avoid Cloudflare `403 error code: 1010`), and never retry ambiguous outcomes — they check `GET /api/status` instead.

The Worker implementation (`1.1.0-rc2-orch`), D1 schema, migration, and JS tests are included in `worker/` and `tests/`. The Worker secret is named `API_KEY`; the consumer client reads the same secret from its `GATEWAY_API_KEY` environment variable, while `INTERNAL_API_KEY` keeps the same name on both sides. The Worker validates its UUID `INSTANCE_ID` against the single `gateway_identity` row on every configured route.

> `agent-mesh-gateway` is a working title; rename the repository however you like. See [docs/SETUP.md](docs/SETUP.md) for the full setup guide (Korean).

---

> ※ 본 저장소는 개인이 정리한 비공식 오픈소스 프로젝트이며, 언급된 서비스·상표의 공식 배포물이 아닙니다.
