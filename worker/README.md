# worker/ — Cloudflare Worker 구현과 배포

이 폴더에는 `1.1.0-rc2-orch` Worker와 D1 SQL이 들어 있습니다.

- `index.js` — Cloudflare Worker 본체 (텔레그램 웹훅 + 내부 오케스트레이션 큐)
- `schema.sql` — 새 전용 D1 데이터베이스용 스키마
- `migration-internal.sql` — 기존 RC2 `gateway_tasks` DB에 `source`·`request_id`·`parent_task_id`를 추가하는 마이그레이션

> ⚠️ 코드 안에 실제 도메인·토큰·채팅 ID·개인 이름은 없습니다. 비밀값은 모두 Worker의 **Variables and Secrets**에만 둡니다.

---

## 1. 배포 순서

1. **D1 데이터베이스 만들기**
   - Cloudflare 대시보드 → **Storage & Databases → D1 SQL database → Create**
   - 예: 이름 `agent-mesh-gateway-db` (에이전트·봇마다 D1과 Worker를 따로 두는 것을 권장)

2. **스키마 적용**
   - **새 DB**: [`schema.sql`](schema.sql)을 그대로 실행합니다. `gateway_identity`와 `gateway_tasks`가 만들어집니다.
   - **기존 RC2 Gateway DB**: 먼저 백업한 뒤 [`migration-internal.sql`](migration-internal.sql)을 한 번 실행합니다. 기존 행은 `source='telegram'`으로 보존됩니다. `gateway_identity`는 기존 것을 그대로 씁니다.
   - Cloudflare 대시보드의 D1 **Console/Query**에 SQL을 붙여 넣거나, Wrangler를 쓴다면 `wrangler d1 execute <DB 이름> --file=worker/schema.sql`처럼 실행합니다.
   - 이 Worker는 첫 요청 때 테이블을 자동 생성하지 않습니다. 스키마를 먼저 적용해야 합니다.

3. **`gateway_identity`에 인스턴스 UUID 등록**
   - UUID 하나를 만듭니다.
     ```bash
     python3 -c "import uuid; print(uuid.uuid4())"
     ```
   - 새 DB라면 아래 `00000000-…` 자리에 그 UUID를 넣어 한 번 실행합니다.
     ```sql
     INSERT INTO gateway_identity (singleton, instance_id)
     VALUES (1, '00000000-0000-4000-8000-000000000000');
     ```
   - 이미 행이 있으면 그 `instance_id`를 그대로 Worker의 `INSTANCE_ID`에 넣거나, 새 UUID로 바꿀 때만 `UPDATE gateway_identity SET instance_id='…' WHERE singleton=1;`을 실행합니다.
   - Worker는 매 설정 확인 때 `singleton=1` 행의 `instance_id`와 환경변수 `INSTANCE_ID`가 **정확히 같은지** 검사합니다. 다르면 `503 unconfigured`가 됩니다.

4. **Worker 만들기와 D1 바인딩**
   - **Workers & Pages → Create → Create Worker** → 이름 예: `agent-a-gateway`
   - **Settings → Bindings → Add → D1 database**
     - Variable name: `DB`
     - D1 database: 1번에서 만든 DB
   - `worker/index.js` 내용을 편집기 기본 파일에 붙여 넣습니다. (또는 Wrangler로 배포)

5. **시크릿과 변수 설정**

   **Secrets** (`Settings → Variables and Secrets → Add`, Type **Secret**)

   | 이름 | 필수 | 용도 |
   | --- | --- | --- |
   | `API_KEY` | 필수 | 처리측 인증 (`claim`·`complete`·`fail`·`status`). 클라이언트 환경변수 `GATEWAY_API_KEY`와 같은 값 |
   | `WEBHOOK_SECRET` | 필수 | 텔레그램 웹훅 헤더 `X-Telegram-Bot-Api-Secret-Token` 검증. `API_KEY`와 다른 값 |
   | `BOT_TOKEN` | 필수 | 텔레그램 봇 토큰. `<BOT_ID>:`로 시작해야 함. 결과 메시지 발송에도 사용 |
   | `INTERNAL_API_KEY` | 선택 | 요청측 인증 (`enqueue`·`result`). `API_KEY`·`WEBHOOK_SECRET`과 다른 값. 비우면 내부 큐 경로가 401로 닫힘 |

   **Variables** (`Settings → Variables and Secrets → Add`, Type **Text**)

   | 이름 | 필수 | 값 |
   | --- | --- | --- |
   | `INSTANCE_ID` | 필수 | 3번에서 등록한 UUID |
   | `ENABLE_GATEWAY` | 필수 | `true` (문자열, 소문자 정확히). 다른 값이면 기본 꺼짐 상태 |
   | `BOT_ID` | 필수 | 봇의 숫자 사용자 ID (양의 정수) |
   | `BOT_USERNAME` | 필수 | 봇 사용자명(`@` 없이, 5~32자, 영문으로 시작) |
   | `BOT_ALIAS` | 선택 | 그룹방 호출 별명. `별명`, `별명아`, `별명야` 뒤에 공백·쉼표·콜론이 올 때만 호출로 인정 |
   | `ALLOWED_USER_IDS` | 필수 | 허용할 텔레그램 사용자 ID 목록, 쉼표로 구분 (예: `100000001,100000002`) |
   | `ALLOWED_CHAT_IDS` | 필수 | 허용할 채팅 ID 목록, 쉼표로 구분 (예: `100000001,-1000000000001`) |

   - 키 형식은 `A-Za-z0-9_-` 32~128자입니다. 64자 랜덤 16진수 예: `python3 -c "import secrets; print(secrets.token_hex(32))"`.
   - `API_KEY`·`INTERNAL_API_KEY`·`WEBHOOK_SECRET`은 서로 다른 값이어야 합니다.
   - 현재 구현의 `configured()`는 텔레그램을 실제로 쓰지 않아도 위 `BOT_ID`·`BOT_USERNAME`·`BOT_TOKEN`·`ALLOWED_USER_IDS`·`ALLOWED_CHAT_IDS`가 모두 유효해야 설정 완료로 봅니다. 봇을 아직 만들지 않았다면 테스트용 봇을 하나 만들거나 이 검사를 용도에 맞게 조정해야 합니다.

6. **배포 후 확인**
   - Worker **Deploy**를 누릅니다.
   - `GET /health`가 `200`이고 `{"ok":true,"version":"1.1.0-rc2-orch","database":"connected","enabled":true}`인지 확인합니다.
   - 텔레그램을 쓴다면 웹훅을 등록합니다. (아래 명령의 값은 예시 placeholder입니다.)
     ```bash
     curl -sS "https://api.telegram.org/bot<BOT_TOKEN>/setWebhook" \
       -H "Content-Type: application/json" \
       -d '{"url":"https://agent-a-gateway.your-subdomain.workers.dev/telegram/webhook","secret_token":"<WEBHOOK_SECRET>"}'
     ```
   - 텔레그램이 웹훅을 보낼 때 `X-Telegram-Bot-Api-Secret-Token` 헤더가 자동으로 붙습니다.

---

## 2. 실제 동작 규칙

### 공통 설정 검사

- `configured()`는 `DB`, `INSTANCE_ID`, `BOT_ID`, `BOT_USERNAME`, `BOT_TOKEN`(접두어 `BOT_ID:`), `API_KEY`, `WEBHOOK_SECRET`, 허용 목록, 선택 `INTERNAL_API_KEY`의 형식과 서로 다른 키 조건을 검사합니다.
- 모든 주요 요청은 `gateway_identity.singleton=1`의 `instance_id`와 `INSTANCE_ID`가 같아야 진행됩니다. 아니면 `503 unconfigured`.
- `ENABLE_GATEWAY !== 'true'`이면 `/signal`은 `{"pending":false}`, 웹훅·`enqueue`·`claim`·`complete`·`fail`은 `503 disabled`입니다. `/health`는 `enabled:false`를 보여 줍니다.

### 텔레그램 웹훅 `POST /telegram/webhook`

1. 헤더 `X-Telegram-Bot-Api-Secret-Token`이 `WEBHOOK_SECRET`과 같지 않으면 `401 unauthorized`.
2. `ENABLE_GATEWAY`와 `INSTANCE_ID` 검사를 통과해야 합니다.
3. 아래 메시지는 큐에 넣지 않고 `{"ok":true,"ignored":true}`로 끝냅니다.
   - `m.from.is_bot`이 **`false`가 아닌** 메시지 (봇·시스템 계정 차단; `m.from.is_bot!==false`)
   - `sender_chat`·전달 메시지(`forward_origin`·`forward_date`)·자동 전달(`is_automatic_forward`)·`via_bot` 메시지
   - 허용 사용자·채팅 목록 밖, 또는 비공개방에서 `chat.id !== from.id`
4. `unwrap()` 규칙을 통과한 텍스트만 작업으로 접수합니다.
   - `/ask@본인봇 ...`: 그룹·슈퍼그룹에서는 반드시 `@본인봇`을 붙여야 함. 비공개방에서는 `/ask ...`도 가능.
   - `@본인봇 ...`으로 시작하는 글
   - `BOT_ALIAS`가 있으면 `별명`·`별명아`·`별명야` 뒤에 공백·쉼표·콜론이 오는 글
   - 비공개방에서는 일반 텍스트 전체
   - 그룹·슈퍼그룹에서는 **본인 봇이 보낸 메시지에 대한 답장**만 그 밖의 텍스트를 허용
   - 다른 봇 멘션·다른 명령(`/...`)·일반 그룹 글은 `ignored:true`로 무시되어 큐에 쌓이지 않습니다.
5. 요청 텍스트는 비어 있지 않고 4,000자를 넘지 않아야 합니다.
6. `update_id` 또는 `(chat_id, message_id)`가 이미 있으면 중복으로 보고 `{"ok":true,"queued":false}`를 돌려줍니다. 새로 넣으면 `{"ok":true,"queued":true}`.
7. 본인 봇의 이전 발송 메시지에 답장한 경우, 같은 채팅·사용자의 완료(`delivery_state='sent'`) 작업을 찾아 `parent_task_id`로 연결합니다.

### 내부 오케스트레이션

| 메서드 · 경로 | 인증 | 요청 | 성공 응답 |
| --- | --- | --- | --- |
| `GET /health` | 없음 | — | `{"ok":true,"version":"1.1.0-rc2-orch","database":"connected","enabled":true}` (설정 실패 시 `503`, `database:"unconfigured"`) |
| `GET /signal` | 없음 | — | `{"pending":true\|false}`. 꺼져 있으면 `{"pending":false}`, 설정 실패면 `503 unconfigured` |
| `POST /api/enqueue` | `Bearer INTERNAL_API_KEY` | `{"request_text":"…","request_id":"<uuid(선택)>","parent_task_id":"<uuid(선택)>"}` | `{"ok":true,"queued":true,"task_id":"<uuid>","source":"internal"}`. 같은 `request_id` 재전송은 `queued:false`와 기존 `task_id`·`status` |
| `GET /api/result?task_id=<uuid>` | `Bearer INTERNAL_API_KEY` | — | `{"ok":true,"task":{"id","status","result","delivery_state","created_at","completed_at"}}`. `source='internal'` 작업만 조회 가능 |
| `POST /api/claim` | `Bearer API_KEY` | `{}` | `{"ok":true,"task":{"id","claim_token","lease_until","request_text","source","chat_id","user_id","chat_type","parent_task_id","reply_context?"}}`. 대기 없으면 `409 no_pending_task` |
| `POST /api/complete` | `Bearer API_KEY` | `{"task_id","claim_token","result"}` | `{"ok":true,"status":"completed","source":"internal","telegram_sent":false,"delivery_state":"none"}` (internal) 또는 `telegram_sent`·`delivery_state:"sent"\|"uncertain"` (telegram) |
| `POST /api/fail` | `Bearer API_KEY` | `{"task_id","claim_token","error"}` | 위와 같은 형태, `status:"failed"` |
| `GET /api/status?task_id=<uuid>` | `Bearer API_KEY` | — | `{"ok":true,"task":{"id","source","status","lease_until","delivery_state","telegram_message_id"}}` |

- `POST /api/enqueue`의 `request_id`는 대문자로 보내도 소문자로 정규화해 멱등 처리합니다. `request_text`는 4,000자 이하, `result`·`error`는 1~3,500 UTF-16 코드 단위입니다.
- `claim_token`은 1회용 UUID입니다. `claim`은 `lease_until = now + 3600`을 발급합니다.
- 만료된 `processing` 작업은 자동으로 다시 대기열에 넣지 않습니다. `complete`/`fail`은 토큰이 맞고, 상태가 `processing`이고, `lease_until > now`일 때만 받습니다. 아니면 `409 task_unavailable`.
- 텔레그램 작업은 `finish()`가 상태 전이와 발송 시도를 원자적으로 잡습니다. 발송이 실패·모호하면 `delivery_state='uncertain'`이 되고 재전송하지 않습니다. 발송 중 크래시로 `sending`이 남아도 자동 재시도하지 않고 수동 확인 대상으로 둡니다.
- `parent_task_id`가 있으면 `claim` 응답에 부모의 `request_text`·`result`(각 1,500자까지)를 담은 `reply_context`가 붙을 수 있습니다. internal 부모는 `source='internal'`이고 완료된 행만, 텔레그램 부모는 같은 채팅·사용자의 발송 완료 행만 연결됩니다.
- `GET /api/result`와 `GET /api/status`는 인증·인스턴스 검사만 하고 `ENABLE_GATEWAY`와 무관하게 조회됩니다. `claim`·`complete`·`fail`·`enqueue`는 꺼져 있으면 `503 disabled`입니다.

---

## 3. JS 테스트

`tests/test_worker.mjs`와 `tests/test_orchestration.mjs`는 Node의 `node:sqlite`와 `node:test` 없이 `node:assert`로 동작합니다.

```bash
node tests/test_worker.mjs
node tests/test_orchestration.mjs
# 또는
cd tests && npm test
```

- Node 22.5 이상(`node:sqlite` 포함)이 필요합니다. Node가 없거나 버전이 낮으면 실행할 수 없습니다.
- 테스트는 `tests/`에서 `../worker/index.js`, `../worker/schema.sql`, `../worker/migration-internal.sql`을 읽습니다.
