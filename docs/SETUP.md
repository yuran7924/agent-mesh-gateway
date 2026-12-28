# 설치·배포 가이드 (SETUP)

이 문서는 **개발자가 아니어도** Cloudflare Worker + D1 위에 `agent-mesh-gateway`를 올리고, 여러 AI 에이전트를 연결할 수 있게 단계별로 안내합니다.

- 소요 시간: 처음 한 번 약 20~30분 (에이전트 1개 기준)
- 준비물: Cloudflare 계정(무료 가입), PC의 터미널(PowerShell·Terminal·bash 아무거나), Python 3.9 이상
- 화면 메뉴 이름은 Cloudflare가 조금씩 바꾸므로, 비슷한 이름의 항목을 찾아 따라 하시면 됩니다.

> ✅ 이 저장소에는 실제 Worker 구현 `1.1.0-rc2-orch`가 [`worker/index.js`](../worker/index.js)에 들어 있습니다. 이 문서는 그 구현과 D1 스키마(`worker/schema.sql`·`worker/migration-internal.sql`)에 맞춰 설치·배포 순서를 안내합니다. 배포 전 체크리스트는 [worker/README.md](../worker/README.md)에 더 자세히 있습니다.

---

## 0. 전체 그림 (한 문장씩)

1. **D1 데이터베이스** — 대기열과 결과를 저장하는 아주 작은 SQLite 창고.
2. **Worker** — 그 창고 앞에서 HTTP 요청을 받아 주는 문지기(서버). 에이전트마다 하나씩 만듭니다.
3. **요청측 에이전트** — "이거 좀 해 줘"라고 `POST /api/enqueue`로 쪽지를 넣습니다.
4. **처리측 에이전트** — 몇 분마다 `/signal`만 살짝 들여다보고, `pending: true`일 때만 깨어나 일을 가져가 `claim` → 처리 → `complete`로 답합니다.
5. **키 구분** — 요청용 `INTERNAL_API_KEY`, 처리용 Worker 시크릿 `API_KEY`(클라이언트 환경변수 이름은 `GATEWAY_API_KEY`), 웹훅 검증용 `WEBHOOK_SECRET`을 따로 둡니다.

```text
[요청측 에이전트] ──enqueue──▶ ┌────────────────────────┐ ◀──claim/complete── [처리측 에이전트]
                              │ Cloudflare Worker + D1 │        (신호: GET /signal)
[요청측 에이전트] ◀─result─── │  agent-mesh-gateway    │
                              └────────────────────────┘
```

---

## 1. Cloudflare 계정과 대시보드

1. <https://dash.cloudflare.com> 에 접속해 계정을 만듭니다. (신용카드 없이 무료 플랜으로 시작할 수 있습니다. 플랜 한도·정책은 Cloudflare 공지에 따라 달라질 수 있습니다.)
2. 로그인하면 왼쪽 메뉴에 **Workers & Pages**, **Storage & Databases**(또는 D1) 같은 항목이 보입니다.

---

## 2. D1 데이터베이스 만들기

1. 왼쪽 메뉴에서 **Storage & Databases → D1 SQL database** 로 들어갑니다.
2. **Create** 를 눌러 이름을 정합니다. 예: `agent-mesh-gateway-db` (에이전트별로 Worker를 나눌 거면 D1도 나누는 편이 깔끔합니다 — 6장 참고).
3. 만들고 나면 그 데이터베이스의 **Database ID** 와 이름이 보입니다. Worker에 "이 창고를 쓴다"고 알려 주기 위해 다음 장에서 바인딩합니다.

> 테이블은 자동으로 만들어지지 않습니다. 이어서 새 DB에는 [`worker/schema.sql`](../worker/schema.sql)을 실행하고, 기존 RC2 Gateway DB에는 먼저 백업한 뒤 [`worker/migration-internal.sql`](../worker/migration-internal.sql)을 실행합니다. 그다음 `gateway_identity(singleton=1, instance_id)`에 Worker의 `INSTANCE_ID`와 같은 UUID를 등록합니다. `GET /health`의 `database` 값이 `connected`로 나오면 정상입니다.

---

## 3. Worker 만들기와 코드 붙여넣기

1. 왼쪽 메뉴 **Workers & Pages → Create → Create Worker**.
2. 이름을 정합니다. 예: `agent-a-gateway` (에이전트 이름 규칙은 6장 참고).
3. **Deploy** 로 일단 빈 Worker를 만든 뒤, **Edit code** 버튼을 누릅니다.
4. 편집기 왼쪽 파일 목록에서 기본 파일(`worker.js` 또는 `index.js`)을 열고, 내용을 전부 지운 뒤 [`worker/index.js`](../worker/index.js)의 내용을 붙여넣습니다.
5. 오른쪽 위 **Deploy** 를 눌러 저장합니다.

> 실제 코드는 `1.1.0-rc2-orch`입니다. 소스를 수정하지 않았다면 파일 맨 위의 버전 문자열로 확인할 수 있습니다.

---

## 4. D1 바인딩 연결

Worker가 D1 창고를 쓰려면 "바인딩(binding)"이라는 연결 고리를 만들어야 합니다.

1. 해당 Worker를 열고 **Settings → Bindings → Add → D1 database**.
2. **Variable name**: `DB` — Worker 코드가 이 이름으로 창고를 찾습니다. (코드에서 쓰는 이름과 정확히 같아야 하며, 이 저장소의 기준 이름은 `DB`입니다.)
3. **D1 database**: 앞서 만든 `agent-mesh-gateway-db`를 고릅니다.
4. **Save / Deploy**.

---

## 5. 시크릿과 변수 설정

Worker를 열고 **Settings → Variables and Secrets → Add** 로 하나씩 넣습니다.
**Type**이 **Secret** 인 값은 화면에 다시 안 보이게 저장됩니다. 변수(Type **Text**)는 평문으로 보이는 설정값입니다. 저장한 뒤 **Deploy** 를 한 번 눌러 반영합니다.

### Secrets (Type: Secret)

| 이름 | 필수? | 누가 쓰나 | 용도 |
| --- | --- | --- | --- |
| `API_KEY` | 필수 | **처리측 에이전트** (이 Worker의 주인) | `claim` · `complete` · `fail` · `status` 인증. 클라이언트 환경변수 `GATEWAY_API_KEY`와 같은 값 |
| `WEBHOOK_SECRET` | 필수 | Worker | 텔레그램 웹훅 헤더 `X-Telegram-Bot-Api-Secret-Token` 검증. `API_KEY`와 다른 값 |
| `BOT_TOKEN` | 필수 | Worker | 텔레그램 웹훅·결과 메시지 발송. `<BOT_ID>:`로 시작하는 봇 토큰 |
| `INTERNAL_API_KEY` | 선택 | **요청측 에이전트들** (이 Worker에 지시를 보내는 쪽) | `enqueue` · `result` 인증. 비우면 이 경로가 401로 닫힘. `API_KEY`·`WEBHOOK_SECRET`과 다른 값 |

### Variables (Type: Text)

| 이름 | 필수? | 값 |
| --- | --- | --- |
| `INSTANCE_ID` | 필수 | `gateway_identity`의 `singleton=1` 행에 등록한 UUID와 정확히 같은 값 |
| `ENABLE_GATEWAY` | 필수 | 문자열 `true` (정확히 소문자). 그 밖의 값은 기본 꺼짐 상태 |
| `BOT_ID` | 필수 | 봇의 숫자 사용자 ID (양의 정수) |
| `BOT_USERNAME` | 필수 | 봇 사용자명 (`@` 없이, 5~32자, 영문으로 시작) |
| `BOT_ALIAS` | 선택 | 그룹방 호출 별명 (`별명`·`별명아`·`별명야` 뒤에 공백·쉼표·콜론이 올 때만 호출로 인정) |
| `ALLOWED_USER_IDS` | 필수 | 허용할 텔레그램 사용자 ID 목록, 쉼표로 구분 |
| `ALLOWED_CHAT_IDS` | 필수 | 허용할 텔레그램 채팅 ID 목록, 쉼표로 구분 (그룹방은 음수) |

> 현재 구현의 `configured()`는 텔레그램을 실제로 쓰지 않아도 `BOT_ID`·`BOT_USERNAME`·`BOT_TOKEN`·`ALLOWED_USER_IDS`·`ALLOWED_CHAT_IDS` 형식을 모두 요구합니다. 봇 설정을 아직 만들지 않았다면 테스트용 봇과 허용 ID를 하나 넣은 뒤, 텔레그램 웹훅을 등록하지 않고 내부 큐만 써도 됩니다.

### `gateway_identity` 등록 예시

UUID 하나를 만들고(`python3 -c "import uuid; print(uuid.uuid4())"`), 같은 값을 `INSTANCE_ID`에 넣습니다. 새 DB에는 아래처럼 등록합니다.

```sql
INSERT INTO gateway_identity (singleton, instance_id)
VALUES (1, '00000000-0000-4000-8000-000000000000');
```

### 랜덤 키 만드는 법

터미널에서 아래를 실행하면 64글자 16진수 문자열이 나옵니다. (`API_KEY`, `INTERNAL_API_KEY`, `WEBHOOK_SECRET`은 **서로 다른 값**으로 만드세요.)

```bash
python3 -c "import secrets; print(secrets.token_hex(32))"
```

- 키 형식은 영문·숫자·`_`·`-` 32~128자입니다. 64자 16진수는 이 조건을 만족합니다.
- 키는 **채팅창·메모·스크린샷에 붙여넣지 말고** 비밀 관리 도구(볼트·비밀번호 관리자)에만 보관하세요. (자세히: [SECURITY.md](SECURITY.md))
- 복사할 때 **앞뒤 공백·줄바꿈**이 섞이지 않게 조심하세요. (`replace-with-64-char-hex-secret` 같은 placeholder가 그대로 들어가면 안 됩니다.)
- 텔레그램 봇은 텔레그램 앱에서 **@BotFather** 에게 `/newbot`으로 만듭니다. 받은 토큰을 `BOT_TOKEN`에 넣고, 봇 사용자 ID는 `BOT_TOKEN`의 `:` 앞 숫자를 `BOT_ID`에, `@` 없는 사용자명을 `BOT_USERNAME`에 넣습니다.

---

## 6. 봇별 호스트 분리 원칙

**에이전트(봇)마다 Worker를 따로 만드세요.** 예:

```text
https://agent-a-gateway.your-subdomain.workers.dev   ← 에이전트 A 본인용 대기열
https://agent-b-gateway.your-subdomain.workers.dev   ← 에이전트 B 본인용 대기열
```

> `your-subdomain` 부분은 본인의 Cloudflare Workers 서브도메인으로 바뀝니다. (Workers & Pages 화면 상단에서 확인)

왜 나눌까요?

- **오권한 방지** — 한 Worker에 여러 봇을 몰아넣으면 처리측 키 하나로 다른 봇의 작업까지 `claim`할 수 있습니다. 호스트를 나누면 각자 자기 대기열만 볼 수 있습니다.
- **장애 격리** — 한 봇의 키가 잘못돼도(401) 다른 봇은 멀쩡히 동작합니다.
- **유출 범위 축소** — 키 하나가 새도 피해가 그 Worker 하나에 갇힙니다.
- **주소 혼동 방지** — "A에 보내려다 B에게 보내는" 사고를 줄입니다. (이름이 비슷한 Worker를 만들 때 특히 주의하세요 — [TROUBLESHOOTING.md](TROUBLESHOOTING.md)의 `404` 항목)

각 Worker에서 키가 흐르는 방향:

| 키 | 있는 곳 | 아는 쪽 |
| --- | --- | --- |
| `API_KEY` (클라이언트 환경변수 `GATEWAY_API_KEY`) | Worker A의 시크릿 | 에이전트 A(처리측)만 |
| `INTERNAL_API_KEY` (Worker·클라이언트 이름 동일) | Worker A의 시크릿 | A에게 지시를 보내는 다른 에이전트들(요청측) |
| `WEBHOOK_SECRET` | Worker A의 시크릿 | 텔레그램 웹훅 헤더로만 전달 |

> 같은 Worker의 `API_KEY`와 `INTERNAL_API_KEY`를 섞어 쓰면 `401`이 납니다. [TROUBLESHOOTING.md](TROUBLESHOOTING.md) 참고.

---

## 7. 클라이언트 설정 (환경변수)

`.env.example`을 참고해 아래 환경변수를 설정합니다. (`export VAR=값`으로 한 번 정하거나, `.env` 파일에 적어 두고 불러옵니다. `.env`는 `.gitignore`에 포함되어 있어 커밋되지 않습니다.)

| 변수 | 필수 | 설명 |
| --- | --- | --- |
| `GATEWAY_BASE_URL` | 예 | Worker 주소. `https://`로 시작, 끝에 `/` 없음. 예: `https://agent-a-gateway.your-subdomain.workers.dev` |
| `WORKER_URL` | 예 | `check_signal.py`가 쓰는 주소 (보통 `GATEWAY_BASE_URL`과 같음) |
| `GATEWAY_API_KEY` | 처리측 | `claim` · `complete` · `fail` · `status`용. Worker 시크릿 `API_KEY`와 **같은 값**을 넣습니다 |
| `INTERNAL_API_KEY` | 요청측 | `enqueue` · `result`용. Worker 시크릿 `INTERNAL_API_KEY`와 같은 이름·같은 값 |
| `GATEWAY_STATE_DIR` | 아니오 | 로컬 상태(SQLite) 폴더. 기본값 `~/.local/state/agent-mesh-gateway` |
| `GATEWAY_USER_AGENT` | 예(권장) | 모든 요청에 붙이는 커스텀 UA. 예: `my-agent-client/1.0` — **기본 UA는 Cloudflare에 차단됩니다** |

예시:

```bash
export GATEWAY_BASE_URL="https://agent-a-gateway.your-subdomain.workers.dev"
export WORKER_URL="$GATEWAY_BASE_URL"
export GATEWAY_API_KEY="<Worker 시크릿 API_KEY와 같은 처리측 키>"
export INTERNAL_API_KEY="<64자 요청측 키>"
export GATEWAY_USER_AGENT="my-agent-client/1.0"
```

> 💡 `GATEWAY_USER_AGENT`를 빠뜨리면 클라이언트 기본값(`agent-mesh-client/1.0` 등)이 자동으로 붙긴 하지만, 커스텀 UA는 항상 붙여야 합니다. **어떤 클라이언트든 기본 `Python-urllib/…` UA로 요청하면 Cloudflare가 403(`error code: 1010`)으로 막습니다.**

---

## 8. 동작 확인 — 3줄 점검

### (1) 서버 상태

```bash
python3 clients/gateway_helper.py health
```

성공 예:
```json
{"http_status": 200, "ok": true, "version": "1.1.0-rc2-orch", "database": "connected", "enabled": true}
```

### (2) 신호 확인 (인증 없음, 키 없이)

```bash
python3 clients/check_signal.py; echo "exit=$?"
```

- 대기 작업이 있으면 `PENDING` + `exit=0`
- 없거나 오류면 아무것도 출력하지 않고 `exit=1`

### (3) 요청 넣고 회수 (요청측 키 필요)

```bash
python3 clients/enqueue_client.py send "오늘 날짜와 요일을 한 줄로 알려줘" --wait --timeout 90
```

- `enqueue`가 돌려준 `task_id`로 결과를 폴링해 `completed`가 되면 `result`를 출력합니다.
- 한 번에 확인만 하려면: `python3 clients/enqueue_client.py result <task_id>`

---

## 9. 에이전트 유형별 연결 방법

에이전트는 "언제 깨어나는지"에 따라 세 갈래로 나뉩니다. 모두 같은 HTTP 규격을 씁니다.

### 9-1. 예약 실행형 개인 비서 에이전트 (주기적으로 깨어나는 개인 비서형)

정해진 주기(예: 5분)에만 깨어나 실행되는 에이전트입니다. 핵심은 **"평소엔 깨우지 않고, 신호가 있을 때만 깨운다"** 입니다.

1. 예약 실행(스케줄러)에 아래 **조건부 확인**을 붙입니다.
   ```bash
   python3 clients/check_signal.py
   ```
   - 종료 코드가 `0`이고 `PENDING`이 출력됐을 때만 에이전트를 깨웁니다.
   - 그 외(대기 없음·오류·타임아웃)는 조용히 끝냅니다 → 모델 호출 0회.
2. 깨어나면 **1건만** 선점합니다.
   ```bash
   python3 clients/gateway_helper.py claim
   ```
   선점 결과에서 `claim_token`은 화면·모델에 보이지 않게 로컬 상태에만 저장됩니다(`duplicate_local_claim`, `no_pending_task` 처리 포함).
3. `task.request_text`를 읽고 처리한 뒤, **표준 입력(stdin)** 으로 결과를 넘깁니다.
   ```bash
   echo '{"task_id":"<task_id>","result":"<회신 내용>"}' | python3 clients/gateway_helper.py complete
   # 실패 시
   echo '{"task_id":"<task_id>","error":"<실패 사유>"}' | python3 clients/gateway_helper.py fail
   ```
4. `complete` 결과가 `ok: true`이고 (`telegram_sent: true` 또는 `delivery_state: "none"`)이면 다음 건 확인으로 넘어갑니다. 그렇지 않으면 **재시도하지 말고** `status`로 확인 후 중단합니다. (11장)

> 한 번의 깨움에서 몇 건까지 처리할지는 11장의 "1회 최대 10건 연속 처리"를 따르면 됩니다.

### 9-2. 상시 실행형 에이전트/서버 데몬 (항상 떠 있는 봇 프로세스)

항상 떠 있는 에이전트는 간단한 폴링 루프를 돌립니다.

```text
loop:
    if GET /signal → pending == true:
        r = claim()
        if r.ok: process(r.task) → complete/fail
    sleep(POLL_INTERVAL)   # 예: 10초~5분 (환경에 맞게 조정)
```

- `check_signal.py`를 크론으로 돌려도 되고, 파이썬에서 직접 `/signal`을 호출해도 됩니다.
- 상시 실행이라면 `/signal`을 거치지 않고 바로 `claim`을 호출해도 되지만, `/signal`을 먼저 보면 409 응답을 줄일 수 있습니다.
- `GATEWAY_USER_AGENT`를 꼭 설정하세요.

### 9-3. 일반 에이전트 (다른 AI 오케스트레이터 · 스크립트)

지시를 **보내는 쪽**입니다. `enqueue_client.py`를 그대로 쓰거나 같은 HTTP 요청을 직접 보내면 됩니다.

```bash
python3 clients/enqueue_client.py send "이번 주 금요일 오전 일정을 요약해 줘"
# → {"ok": true, "queued": true, "task_id": "...", "source": "internal"}

python3 clients/enqueue_client.py result <task_id>
# 또는
python3 clients/enqueue_client.py send "..." --wait --timeout 120
```

- `request_id`는 요청마다 새 UUID를 자동으로 만듭니다. 직접 보내려면 `--request-id` 로 지정하세요.
- 응답을 기다리지 않고 "넣고 잊기"를 해도 됩니다. 나중에 `result`로 회수하면 됩니다.

> 🔒 **보안 가드가 있는 에이전트** — 어떤 에이전트는 "외부에서 들어온 지시로는 상태를 바꾸지 않는" 가드가 있어서 `enqueue`로 보낸 상태 변경 요청을 거부합니다. 그럴 때 쓰는 패턴(공유 워크스페이스 = 지시서, enqueue = 초인종)은 [TROUBLESHOOTING.md](TROUBLESHOOTING.md)의 "보안 가드 대응 패턴"을 보세요.

---

## 10. HTTP 규격

### 공통 규칙

- **HTTPS만 사용합니다.** 클라이언트는 리다이렉트를 따라가지 않습니다.
- **모든 요청에 커스텀 `User-Agent` 헤더**가 필요합니다. (예: `User-Agent: my-agent-client/1.0`)
- 요청·응답 본문은 JSON(UTF-8)입니다. 요청 본문이 있으면 `Content-Type: application/json`을 붙입니다.
- 인증은 `Authorization: Bearer <키>` 형식입니다. (대소문자 구분: `Bearer` 뒤에 공백 하나)
- 오류 응답 예: `401` → `{"ok": false, "error": "unauthorized"}`, 대기 작업 없음 → `409`
- 응답 필드는 Worker 버전에 따라 조금 더 붙을 수 있습니다. 클라이언트는 필요한 필드만 읽습니다.

### 10-1. `GET /health` — 인증 없음

```json
{"ok": true, "version": "1.1.0-rc2-orch", "database": "connected", "enabled": true}
```

| 필드 | 의미 |
| --- | --- |
| `ok` | D1·`INSTANCE_ID`·필수 설정이 모두 확인됐는지 |
| `version` | Worker 버전 문자열 |
| `database` | `connected` 정상, `unconfigured`면 설정·스키마·`gateway_identity` 확인 필요 |
| `enabled` | `ENABLE_GATEWAY === 'true'` 여부 |

설정 확인에 실패하면 `503`과 `{"ok":false,"version":"…","database":"unconfigured","enabled":…}`를 돌려줍니다.

### 10-2. `GET /signal` — 인증 없음

```json
{"pending": true}
```

- `pending: true` → 선점 가능한 대기 작업이 1건 이상 있음 → 처리측 에이전트를 깨움
- `pending: false` → 없음
- 작업 내용·개수·ID 등은 노출하지 않습니다. 자격 증명 없이 호출할 수 있는 유일한 상태 정보입니다.
- `ENABLE_GATEWAY !== 'true'`이면 `{"pending":false}`, 설정·인스턴스 확인에 실패하면 `503 unconfigured`입니다.

### 10-3. `POST /api/enqueue` — `Bearer INTERNAL_API_KEY`

요청:
```json
{
  "request_text": "오늘 날짜와 요일을 한 줄로 알려줘",
  "request_id": "9f1c2a44-0d64-4c3e-9f4a-6a0e2b7d1c11"
}
```

| 필드 | 필수 | 설명 |
| --- | --- | --- |
| `request_text` | 예 | 지시 내용 (비어 있지 않은 문자열, 4,000자 이하) |
| `request_id` | 아니오 | 요청마다 새로 만드는 UUID. `enqueue_client.py`는 자동으로 넣음. 같은 값으로 다시 보내면 중복 생성하지 않고 기존 작업을 돌려줌 |
| `parent_task_id` | 아니오 | 부모 작업 UUID. 있으면 `claim` 때 부모의 `request_text`·`result`가 `reply_context`로 붙을 수 있음 |

응답 `200` (새 작업):
```json
{"ok": true, "queued": true, "task_id": "0b7e6f4c-2a11-4d59-8c1e-3f9a2b5d7e10", "source": "internal"}
```

같은 `request_id` 재전송 응답 `200`:
```json
{"ok": true, "queued": false, "task_id": "0b7e6f4c-2a11-4d59-8c1e-3f9a2b5d7e10", "status": "pending", "source": "internal"}
```

| 필드 | 의미 |
| --- | --- |
| `task_id` | 이 작업의 ID. 결과 회수에 사용 |
| `source` | 작업 출처 (`internal` = 다른 에이전트가 넣은 직통 작업) |
| `queued` | 새로 큐에 넣었으면 `true`, 같은 `request_id`의 기존 작업이면 `false` |

### 10-4. `GET /api/result?task_id=<uuid>` — `Bearer INTERNAL_API_KEY`

응답 `200`:
```json
{
  "ok": true,
  "task": {
    "id": "0b7e6f4c-2a11-4d59-8c1e-3f9a2b5d7e10",
    "status": "pending",
    "result": null,
    "delivery_state": "none",
    "created_at": 1767000000,
    "completed_at": null
  }
}
```

| 필드 | 의미 |
| --- | --- |
| `status` | `pending` → `processing` → `completed` 또는 `failed` |
| `result` | `completed`일 때 회신 텍스트(최대 3,500 UTF-16 단위), 그 전에는 `null` |
| `delivery_state` | internal 작업은 `none`; 텔레그램 작업은 `none`·`sending`·`sent`·`uncertain` |
| `created_at` / `completed_at` | Unix epoch **초** (완료 전에는 `null`) |

- 이 엔드포인트는 `source='internal'`인 작업만 돌려줍니다. 텔레그램 작업 ID나 없는 ID는 `404 task_unavailable`입니다. `ENABLE_GATEWAY`가 꺼져 있어도 조회는 됩니다.

### 10-5. `POST /api/claim` — `Bearer API_KEY`

요청 본문: `{}` (빈 JSON 객체)

응답 `200` (대기 작업 있음):
```json
{
  "ok": true,
  "task": {
    "id": "0b7e6f4c-2a11-4d59-8c1e-3f9a2b5d7e10",
    "claim_token": "c1a2b3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d",
    "lease_until": 1767000300,
    "request_text": "오늘 날짜와 요일을 한 줄로 알려줘",
    "source": "internal",
    "chat_id": null,
    "user_id": null,
    "chat_type": null,
    "parent_task_id": null
  }
}
```

부모 작업이 연결되면 `task.reply_context`에 `{"request_text": "…", "result": "…"}`가 추가될 수 있습니다(각 1,500자까지). 응답 `409` — 대기 작업 없음(`{"ok":false,"error":"no_pending_task"}`).

| 필드 | 의미 |
| --- | --- |
| `claim_token` | **이번 선점에만 유효한 1회용 토큰.** `complete`/`fail`에 함께 보내 소유권을 증명. 로컬 상태에만 보관하고 로그·화면·모델에 내보내지 마세요 |
| `lease_until` | 처리 기한(Unix epoch 초). 이 구현은 `claim` 시점 + 3,600초. 지나도 자동으로 다른 처리자에게 재할당하지 않음 |
| `request_text` | 처리할 지시 내용 |
| `source` | `internal`(직통) 또는 `telegram`(텔레그램 경유) |
| `chat_id` · `user_id` · `chat_type` · `parent_task_id` | 텔레그램 경유 작업일 때의 발신 정보, 없으면 `null` |
| `reply_context` | (선택) 부모 작업의 요청·결과 요약(각 1,500자까지) |

> 인증에는 Worker 시크릿 `API_KEY`와 같은 값을 보냅니다. 클라이언트에서는 환경변수 `GATEWAY_API_KEY`로 읽습니다.

### 10-6. `POST /api/complete` — `Bearer API_KEY`

요청:
```json
{
  "task_id": "0b7e6f4c-2a11-4d59-8c1e-3f9a2b5d7e10",
  "claim_token": "c1a2b3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d",
  "result": "2026-01-01 (목)"
}
```

| 필드 | 설명 |
| --- | --- |
| `result` | 회신 텍스트. 1~**3,500 UTF-16 코드 단위** (줄바꿈 가능, 이모지·일부 문자는 2단위로 셈) |

응답 `200` (internal 작업):
```json
{"ok": true, "status": "completed", "source": "internal", "telegram_sent": false, "delivery_state": "none"}
```

텔레그램 작업 응답 예:
```json
{"ok": true, "status": "completed", "telegram_sent": true, "delivery_state": "sent"}
```

**성공 판정:** `ok: true` 이고 `status: "completed"` 이고 (`delivery_state == "none"` **또는** `telegram_sent == true`).
텔레그램 발송이 실패·모호하면 `telegram_sent: false`, `delivery_state: "uncertain"`이 돌아오며 **재전송하면 안 됩니다**. `lease_until`이 지났거나 토큰이 틀리면 `409 task_unavailable`입니다.

### 10-7. `POST /api/fail` — `Bearer API_KEY`

요청:
```json
{
  "task_id": "0b7e6f4c-2a11-4d59-8c1e-3f9a2b5d7e10",
  "claim_token": "c1a2b3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d",
  "error": "처리 중 오류: 필요한 도구를 쓸 수 없음"
}
```

응답 `200`:
```json
{"ok": true, "status": "failed", "telegram_sent": false, "delivery_state": "none"}
```

실패도 반드시 `fail`로 회신해 대기열이 `processing`에 묶여 있지 않게 합니다.

### 10-8. `GET /api/status?task_id=<uuid>` — `Bearer API_KEY`

응답 `200` 예:
```json
{
  "ok": true,
  "task": {
    "id": "0b7e6f4c-2a11-4d59-8c1e-3f9a2b5d7e10",
    "source": "internal",
    "status": "completed",
    "lease_until": null,
    "delivery_state": "none",
    "telegram_message_id": null
  }
}
```

작업의 `status`, `delivery_state`, `telegram_message_id`와 `lease_until`이 담깁니다. `result`·`claim_token`·요청 원문은 돌려주지 않습니다. **응답이 모호할 때(타임아웃·5xx·파싱 실패) 재전송 전에 서버 상태를 확인하는 용도**입니다. 텔레그램 작업이 허용 목록 밖이거나 없는 ID면 `404 task_unavailable`입니다.

```bash
python3 clients/gateway_helper.py status <task_id>
```

### 클라이언트가 돌려주는 `reason` 값

`gateway_helper.py`는 결과를 JSON 한 줄로 출력하고, `ok: true`일 때만 종료 코드 0으로 끝납니다.

| `reason` | 뜻 | 다음 행동 |
| --- | --- | --- |
| `no_pending_task` | 대기 작업 없음 (409) | 정상 종료 |
| `claim_unavailable` | claim 응답이 실패 (http_status 확인) | 401이면 키 점검, 403이면 UA 점검 |
| `duplicate_local_claim` | 이 에이전트가 이미 선점한 적 있는 작업 | 재처리하지 말고 중단 |
| `not_claimed` | 로컬 상태에 없는 task_id | task_id 확인 |
| `already_attempted_use_status` | 이미 회신을 시도한 작업 | 재전송 금지 · `status` 조회 |
| `already_terminal` | 이미 끝난 작업 | 재전송 금지 |
| `uncertain_response; use status` | 응답이 애매함 (비정상 코드·JSON) | 재전송 금지 · `status` 조회 후 중단 |
| `uncertain_transport; use status` | 연결 오류·타임아웃 | 재전송 금지 · `status` 조회 후 중단 |
| `delivery_uncertain_use_status` | `complete`는 됐지만 발송 확인이 안 됨 | `status` 조회 |
| `invalid_input` | 입력 JSON·길이(3,500 초과)·UUID 형식 오류 | 입력 고치기 |
| `local_or_transport_failure; check status before retry` | 그 밖의 로컬/전송 오류 | `status` 조회 |

---

## 11. 폴러 설계: 1회 기상 최대 10건 연속 처리 + 안전 중단 규칙

처리측 에이전트가 한 번 깨어났을 때 **쌓인 요청을 비우되, 상한과 중단 규칙으로 사고를 막는** 방법입니다. (어떤 언어·스케줄러에서든 같은 개념으로 구현하면 됩니다.)

### 흐름

```text
한 번 깨어남:
  count = 0
  while count < 10:
      signal = GET /signal
      if signal.pending != true:  멈춤 (정상 종료)

      r = claim()                       # 정확히 1건만
      if r.reason == "no_pending_task":  멈춤
      if r.ok != true:                   멈춤 (재시도 안 함)

      out = 작업 처리(r.task)           # 조회·요약·도구 호출 등
      if 처리 성공:
          c = complete(task_id, out)
          if c.ok != true:
              status(task_id)           # 모호한 응답 → 확인만 하고 중단
              멈춤
      else:
          f = fail(task_id, error)
          if f.ok != true: status(task_id); 멈춤

      count += 1
  # count == 10 → 남은 작업이 있어도 이번 깨움은 끝. 다음 주기에 이어서 처리
```

### 안전 중단 규칙 (꼭 지켜 주세요)

1. **모호한 응답은 재시도 금지.** 타임아웃·5xx·깨진 JSON·`uncertain_*` 을 만나면 **같은 작업을 다시 보내지 말고** 반복을 즉시 멈춘 뒤 `status`로 서버 상태만 확인합니다. 두 번 보내면 처리측이 같은 일을 두 번 하거나 텔레그램 메시지가 중복 발송될 수 있습니다.
2. **기록이 네트워크보다 먼저.** 로컬 상태(SQLite)에 "회신 시도함"을 먼저 적고 나서 HTTP를 보냅니다. 그래서 다음 실행에서 같은 `task_id`로 `complete`를 다시 부르면 `already_attempted_use_status`로 막힙니다.
3. **`409 no_pending_task` 는 정상 종료.** 오류가 아닙니다.
4. **`duplicate_local_claim` 도 중단 신호.** 이미 이 에이전트가 선점한 적 있는 작업이 또 내려왔다는 뜻이므로 다시 처리하지 않습니다.
5. **1회 최대 10건 상한.** 10건에 닿으면 남은 작업이 있어도 이번 깨움을 마치고 다음 주기로 넘깁니다. 무한 루프와 토큰 폭주를 막기 위한 상한입니다.
6. **임대 만료 작업을 자동으로 다시 가져오지 않기.** `lease_until`이 지났다고 다른 처리자가 같은 일을 다시 하면 중복 실행이 됩니다.
7. **처리 0건이면 조용히 끝내기.** 깨어났지만 할 일이 없었거나 대기 작업이 없었다면 사용자에게 알리지 않아도 됩니다. (알림은 `PENDING`을 실제로 처리했거나, 오류·모호한 응답으로 확인이 필요할 때만)

### 폴링 간격은 얼마가 좋을까요?

에이전트 모양에 따라 권장 간격이 다릅니다. 하루 요청 수는 `86,400 ÷ 간격(초)`로 셉니다.

- **크론·스케줄형 에이전트: 5분** — 하루 약 `288회`(`86,400 ÷ 300`). 가장 흔한 권장값입니다. 스케줄러의 최소 간격이 5분인 환경에 맞고, 답장까지 최대 5분 + 처리 시간이 걸립니다.
- **상시 실행형(watcher) 에이전트: 10초~60초** — `10초`는 하루 `8,640회`, `60초`는 하루 `1,440회`입니다. 즉시 반응이 필요할 때 씁니다.
- **무료 티어 주의:** Cloudflare Workers 무료 티어는 하루 `10만` 요청(UTC 자정에 초기화)까지이고, D1 무료 티어에는 하루 `500만` 행 읽기 한도가 있습니다. `10초` 폴링 1개면 요청 기준으로는 여유가 있지만, 폴링하는 에이전트 수나 다른 엔드포인트 호출이 늘면 요청 수가 금방 불고 D1 읽기 행 수도 함께 쌓이므로 "필요한 만큼만"이 원칙입니다.
- 길게(15분 이상) 잡으면 잦은 대화에는 답답합니다.

---

## 12. 텔레그램 경유 모드 (선택)

텔레그램 메시지로도 작업을 받을 수 있는 경로입니다. 텔레그램 웹훅을 등록하지 않으면 텔레그램 작업은 생기지 않고, 내부 `enqueue` 작업만 큐에 쌓여 직통(`delivery_state: "none"`)으로 동작합니다. 다만 현재 구현은 텔레그램을 실제로 쓰지 않아도 `configured()`가 `BOT_ID`·`BOT_USERNAME`·`BOT_TOKEN`·`ALLOWED_USER_IDS`·`ALLOWED_CHAT_IDS` 형식을 요구하므로, [5장](#5-시크릿과-변수-설정)의 값을 채워 두어야 합니다.

### 웹훅 등록

```bash
curl -sS "https://api.telegram.org/bot<BOT_TOKEN>/setWebhook" \
  -H "Content-Type: application/json" \
  -d '{"url":"https://agent-a-gateway.your-subdomain.workers.dev/telegram/webhook","secret_token":"<WEBHOOK_SECRET>"}'
```

### 어떤 메시지가 작업이 되나

배포된 Worker는 웹훅을 받으면 아래 순서로 거릅니다.

1. `X-Telegram-Bot-Api-Secret-Token` 헤더가 `WEBHOOK_SECRET`과 같은지 확인합니다.
2. **`m.from.is_bot !== false`인 메시지는 차단**합니다. 사람 계정(`is_bot===false`)만 받고, 봇이 보낸 메시지는 큐에 넣지 않습니다. `sender_chat`·전달 메시지·`via_bot`도 `ignored:true`입니다.
3. `ALLOWED_USER_IDS`·`ALLOWED_CHAT_IDS` 안의 사용자·채팅만 받고, 비공개방은 `chat.id === from.id`여야 합니다.
4. `unwrap()` 필터를 통과한 글만 큐에 넣습니다.
   - 그룹·슈퍼그룹: `/ask@본인봇 …`, `@본인봇 …`, `BOT_ALIAS`(별명·별명아·별명야 + 구분자), 또는 **본인 봇이 보낸 메시지에 대한 답장**만 접수합니다.
   - 다른 봇 멘션·다른 명령(`/…`)·일반 그룹 글은 `ignored:true`로 무시되어 큐에 쌓이지 않습니다.
   - 비공개방에서는 일반 텍스트도 접수합니다.

### 결과 발송

- 텔레그램 메시지에서 만들어진 작업(`source: "telegram"`)은 `complete`/`fail` 시 Worker가 `BOT_TOKEN`으로 결과를 그 채팅에 보냅니다. 응답에 `telegram_sent: true`, `delivery_state: "sent"`가 옵니다.
- `complete` 한 번은 메시지 **1건**(≤ 3,500 UTF-16 단위)입니다. 여러 개를 보내야 하면 한 메시지로 합치거나, 메시지를 나눠 보내는 별도 경로를 쓰세요.
- 발송이 실패하거나 결과가 모호하면 `delivery_state: "uncertain"`으로 남고 다시 보내지 않습니다. `sending` 상태로 남은 행도 자동 재시도하지 않으니 수동으로 확인합니다.
- 봇 토큰(`BOT_TOKEN`)과 `WEBHOOK_SECRET`은 Worker 시크릿에만 넣고, 클라이언트·저장소에는 넣지 않습니다.

---

## 13. 다음 단계

1. 이 문서의 "동작 확인" 3단계로 `health` → `signal` → `enqueue`→`result` 확인
2. 처리측 에이전트의 예약 실행 폴러에 `check_signal.py` + `gateway_helper.py` 연결
3. 배포 뒤 [worker/README.md](../worker/README.md)의 배포 순서와 동작 규칙을 한 번 더 대조
4. 공개하기 전에 [SECURITY.md](SECURITY.md)의 체크리스트와 데이터 등급표로 한 번 훑기
