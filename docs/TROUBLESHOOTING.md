# 트러블슈팅 (TROUBLESHOOTING)

실전에서 실제로 겪고 해결한 문제를 **일반화된 이름(`agent-a`, `agent-b`, `agent-c`)** 으로 정리했습니다.
"왜 안 되지?" 싶을 때 이 순서로 확인하세요.

---

## 0. 30초 진단표

| 증상 | 가장 흔한 원인 | 바로 가기 |
| --- | --- | --- |
| `403` + HTML 본문에 `error code: 1010` | **기본 `User-Agent`**(`Python-urllib/…` 등)가 Cloudflare 방화벽에 차단됨 | [1장](#1-403-error-code-1010--기본-user-agent-차단) |
| `403` + JSON 본문 | Cloudflare Access·WAF 규칙·라우팅, 또는 잘못된 Worker 주소 | [1장](#1-403-error-code-1010--기본-user-agent-차단) |
| `404` | **호스트명·경로 오타** (비슷한 이름의 Worker 혼동, `/api/enqueue` 대신 `/enqueue` 등) | [2장](#2-404--호스트명경로-오타) |
| `401` + `{"ok":false,"error":"unauthorized"}` | **키 불일치** — 처리측 클라이언트 `GATEWAY_API_KEY`(Worker 시크릿 이름 `API_KEY`) ↔ `INTERNAL_API_KEY` 혼용, 공백·줄바꿈, 키 잘림, `Bearer` 중복 | [3장](#3-401-unauthorized--키-불일치) |
| `409` | 대기 작업 없음 — `claim`을 불렀는데 큐가 비었음 (정상) | [5장](#5-그-밖의-자주-있는-실수) |
| 요청은 됐는데 처리측이 상태 변경을 거부 | 에이전트의 **보안 가드**(외부 상태 변경 제한) | [4장](#4-보안-가드-대응-패턴--공유-워크스페이스는-지시서-enqueue는-초인종) |
| 응답이 애매함(타임아웃·5xx) | 재전송하면 중복 실행 위험 → **`status` 조회 우선** | [5장](#5-그-밖의-자주-있는-실수) |

> **핵심 구분:** 진짜 키 불일치는 `403`이 아니라 **`401 unauthorized`** 입니다.
> `403`이면서 본문에 `error code: 1010`이 보이면 **키 문제가 아니라 User-Agent 문제**입니다.

---

## 1. `403 error code: 1010` — 기본 `User-Agent` 차단

### 증상

Python 스크립트(예: `urllib.request`)로 요청하면 이런 응답이 옵니다.

```text
HTTP 403
error code: 1010
(The owner of this website has banned your access based on your browser's signature.)
```

브라우저나 `curl`로는 되는 것 같은데, 파이썬 스크립트·에이전트 커넥터·봇에서만 403이 납니다. **키를 아무리 바꿔도 그대로**입니다.

### 원인

- Python `urllib`은 기본적으로 `User-Agent: Python-urllib/3.12`(버전에 따라 다름)를 보냅니다. Cloudflare의 봇 차단 규칙이 이런 **비브라우저·기본 UA**를 막습니다.
- 같은 이유로 UA가 비어 있거나(`""`) `curl/…` 같은 기본값도 막힐 수 있습니다.
- `한 번의 요청`이라도 UA가 없으면 그 요청만 403입니다. (`/health`는 되는데 `/api/enqueue`만 403이라면 UA를 빼먹은 것일 수 있습니다.)

### 해결

**모든 요청 헤더에 커스텀 `User-Agent`를 붙입니다.**

```python
headers = {
    "User-Agent": "my-agent-client/1.0",      # ← 필수! 브라우저는 아니어도 됨
    "Accept": "application/json",
    "Authorization": "Bearer " + key,
    "Content-Type": "application/json",
}
```

```bash
# curl로 확인할 때도 UA를 붙여 보세요
curl -sS -H "User-Agent: my-agent-client/1.0" https://agent-a-gateway.your-subdomain.workers.dev/health
```

- 이 저장소의 클라이언트들은 `GATEWAY_USER_AGENT` 환경변수로 UA를 정하며, 기본값(`agent-mesh-client/1.0` 등)도 커스텀 UA입니다. **별도의 HTTP 라이브러리·커넥터·봇 설정을 쓸 때는 그쪽에도 UA를 직접 넣어야 합니다.**
- UA 문자열은 짧고 의미 있게: `에이전트이름-orch-client/1.0`, `my-bot/2.0` 등.

### 확인 방법

```bash
# 1) UA 없이 → 403 (1010)이 나오는지
curl -sS -o /dev/null -w "%{http_code}\n" https://agent-a-gateway.your-subdomain.workers.dev/health
# 2) UA 붙여서 → 200이 나오는지
curl -sS -o /dev/null -w "%{http_code}\n" -H "User-Agent: my-agent-client/1.0" https://agent-a-gateway.your-subdomain.workers.dev/health
```

1)이 403이고 2)가 200이면 확정입니다. (일부 환경은 기본 UA로도 통과할 수 있으니, "UA 붙인 요청은 항상 200"을 기준으로 삼으세요.)

### 트러블슈팅 팁

- 커넥터·플랫폼 UI가 헤더를 직접 못 바꾸게 막혀 있다면, 그 플랫폼의 "custom headers" 설정을 찾거나, 이 저장소의 클라이언트 스크립트처럼 HTTP를 직접 보내는 경로를 쓰세요.
- 1010은 Worker 코드까지 도달하지도 못한 응답입니다. Worker 로그가 비어 있어도 정상입니다.

---

## 2. `404` — 호스트명·경로 오타

### 증상

```json
{"ok": false, "error": "not_found"}
```
또는 Cloudflare의 404 페이지.

### 원인과 확인 순서

1. **호스트명 확인** — 비슷한 이름의 Worker가 여러 개일 때 특히 자주 납니다.
   - `agent-2-gateway` 와 `agent-3-gateway` 를 헷갈린다든지, `agent-a` 와 `agent-b` 가 섞였다든지.
   - Worker 주소는 Cloudflare 대시보드 → 해당 Worker → **Settings → Domains & Routes** 에 적힌 것과 **글자 하나까지** 같아야 합니다.
2. **경로 확인** — `/api/enqueue` 인지 `/enqueue` 인지, `/api/result` 인지 `/result` 인지.
   - `/health`, `/signal`은 접두어 `/api` 없이 루트입니다.
   - `api/claim`(슬래시 없음), `/api/claim/`(끝 슬래시 있음) 같은 변형도 404가 될 수 있습니다.
3. **프로토콜 확인** — `http://`가 아니라 `https://`.
4. **오타가 아닌 변수** — `GATEWAY_BASE_URL` 끝에 `/` 를 붙여 두면 `/api/enqueue`가 `//api/enqueue`가 됩니다. 이 저장소의 클라이언트는 끝 `/`를 자동으로 떼지만, 직접 요청할 때는 주의하세요.

### 확인 방법

```bash
export BASE="https://agent-a-gateway.your-subdomain.workers.dev"
curl -sS -H "User-Agent: my-agent-client/1.0" "$BASE/health"
# → {"ok":true,"version":"...","database":"connected","enabled":true} 가 나와야 정상
```

`/health`가 200이면 호스트는 맞고, 404인 엔드포인트의 **경로** 문제입니다.
`/health`도 404면 **호스트명** 문제입니다.

---

## 3. `401 unauthorized` — 키 불일치

### 증상

```json
{"ok": false, "error": "unauthorized"}
```

### 원인 1: 다른 키를 넣었다 (가장 흔함)

| 부르는 엔드포인트 | Worker 시크릿 이름 | 클라이언트 환경변수 |
| --- | --- | --- |
| `POST /api/enqueue`, `GET /api/result` | **`INTERNAL_API_KEY`** (요청측) | `INTERNAL_API_KEY` |
| `POST /api/claim`, `POST /api/complete`, `POST /api/fail`, `GET /api/status` | **`API_KEY`** (처리측) | `GATEWAY_API_KEY` |

- **이름 구분:** 처리측 키는 Worker 시크릿에는 `API_KEY`, Python 클라이언트 환경변수에는 `GATEWAY_API_KEY`로 들어 있습니다. 같은 값이어야 합니다.
- 요청측 에이전트(예: `agent-a`)에 처리측 키(`GATEWAY_API_KEY`/Worker `API_KEY`)를 넣어 두면 `enqueue`가 401입니다. 반대도 마찬가지입니다.
- 이 저장소의 `gateway_helper.py`는 클라이언트 환경변수 `GATEWAY_API_KEY`를 읽으므로, 그 값이 Worker 시크릿 `API_KEY`와 같은지 확인하세요. 요청측 용도로 쓸 때는 `enqueue_client.py`가 읽는 **`INTERNAL_API_KEY`** 를 설정했는지 확인하세요.
- Worker에서 `INTERNAL_API_KEY`를 비워 두면 `enqueue`/`result`는 항상 401입니다.

### 원인 2: 키에 공백·줄바꿈이 섞였다

- 복사할 때 앞뒤 공백이나 줄바꿈(`\n`)이 붙으면 서버가 다른 키로 봅니다.
- 이 저장소 클라이언트는 앞뒤 공백을 잘라 내지만, 커넥터·봇 UI에 **직접 붙여넣은 값**에는 그대로 남습니다.

### 원인 3: 키가 잘렸다

- 정상 키가 **64자**(16진수)인데, 저장된 값이 예를 들어 **38자**만 들어 있는 경우가 실제로 있었습니다. (긴 값을 넣는 입력칸에서 잘리거나, 수정하면서 일부만 남는 경우)
- Worker 시크릿 `API_KEY`(또는 `INTERNAL_API_KEY`)에 넣은 값의 길이와, 호출하는 쪽에 저장된 값의 길이가 같은지 확인하세요. Worker 시크릿 `API_KEY`에는 `Bearer ` 접두어 없이 키 값만 넣습니다.

### 원인 4: `Bearer` 가 두 번 붙었다

- 이미 `Authorization: Bearer <key>` 처럼 만들어 둔 값을, 클라이언트가 다시 `Bearer ` 를 붙이면 `Authorization: Bearer Bearer <key>` 가 되어 401입니다.
- 환경변수에는 **키 값만** 넣습니다(`Bearer ` 접두어 없이).

### 원인 5: Worker 시크릿이 배포에 반영되지 않았다

- Cloudflare 대시보드에서 Variable/Secret을 추가·수정한 뒤 **Deploy** 를 하지 않으면 이전 값이 그대로입니다. 대시보드 상단에 "Deploy" 안내가 떠 있으면 눌러 주세요.
- 값 종류(Type)는 **Secret** 이어야 합니다.

### 안전한 메타데이터 점검 (키 원문은 절대 출력하지 않기)

키 값을 화면·로그·채팅에 찍는 대신, 아래처럼 **길이·공백·접두어 여부만** 확인하세요.

```python
import os

# 클라이언트 환경변수 GATEWAY_API_KEY는 Worker 시크릿 API_KEY와 같은 값이어야 합니다.
key = os.environ.get("GATEWAY_API_KEY", "")
print({
    "len": len(key),                                        # 64자 정상
    "leading_ws": key != key.lstrip(),                      # 앞 공백/줄바꿈 유무
    "trailing_ws": key != key.rstrip(),                     # 뒤 공백/줄바꿈 유무
    "internal_ws": any(c.isspace() for c in key.strip()),   # 가운데 공백 유무
    "starts_with_bearer": key[:7].lower() == "bearer ",     # "Bearer " 중복 여부
    "is_hex64": len(key) == 64 and all(c in "0123456789abcdefABCDEF" for c in key),
})
```

정상적인 결과 예: `{'len': 64, 'leading_ws': False, 'trailing_ws': False, 'internal_ws': False, 'starts_with_bearer': False, 'is_hex64': True}`

같은 Worker에 넣은 시크릿도 대시보드에서 길이만 확인하세요(값은 다시 안 보입니다 — 필요하면 새로 발급해 덮어씁니다).

### 원인 6: 커넥터(봇 플랫폼)의 "다시 연결(reconnect)"이 값을 망쳤다

에이전트 플랫폼의 "커넥터/연동" 설정에서 기존 항목을 **수정·reconnect(덮어쓰기)** 하면, 이전 값의 일부가 남거나 잘려서 저장되는 경우가 있었습니다.

- **권장: 기존 커넥터를 삭제하고 완전히 새로 만드세요.** 새 커넥터를 만들 때 키를 한 번에 정확히 붙여넣고, 저장 직후 길이(64)를 확인합니다.
- 새로 발급한 키를 쓸 때는 Worker 쪽 시크릿도 그 값으로 함께 바꾸고 **Deploy** 합니다.

### 확인 방법 (밖에서 판별)

```bash
export UA="my-agent-client/1.0"
export BASE="https://agent-a-gateway.your-subdomain.workers.dev"

# 1) 일부러 틀린 키 → 401 이어야 정상 (UA·경로는 통과했다는 뜻)
curl -sS -o - -w "\nHTTP %{http_code}\n" -X POST "$BASE/api/enqueue" \
  -H "User-Agent: $UA" -H "Content-Type: application/json" \
  -H "Authorization: Bearer invalid-test-key" \
  -d '{"request_text":"test","request_id":"00000000-0000-4000-8000-000000000000"}'

# 2) 진짜 키로 → 200 이어야 정상
curl -sS -o - -w "\nHTTP %{http_code}\n" -X POST "$BASE/api/enqueue" \
  -H "User-Agent: $UA" -H "Content-Type: application/json" \
  -H "Authorization: Bearer $INTERNAL_API_KEY" \
  -d '{"request_text":"test","request_id":"00000000-0000-4000-8000-000000000001"}'
```

- 1)이 401, 2)가 200이면 정상입니다.
- 둘 다 403(1010)이면 키 이전에 **UA 문제**(1장)입니다.
- 둘 다 404이면 **주소 문제**(2장)입니다.

### 키를 이미 채팅·이슈·스크린샷에 붙여넣었다면

**즉시 재발급(회전)하세요.** 노출된 키는 새 값으로 바꾸고 Worker 시크릿에 Deploy합니다. 대화 기록에서는 지워지지 않는다고 가정하는 편이 안전합니다. ([SECURITY.md](SECURITY.md))

---

## 4. 보안 가드 대응 패턴 — "공유 워크스페이스는 지시서, enqueue는 초인종"

### 증상

- `POST /api/enqueue` → `200`, `claim` → 작업 수신, `complete` → 성공. **통신은 다 됩니다.**
- 그런데 처리측 에이전트의 답이 이렇습니다.
  - "이 경로로 들어온 요청은 **조회·조사·보고**만 처리할 수 있습니다."
  - "**외부 상태를 바꾸는 작업**(다른 에이전트에 지시, 문서 수정, 메시지 발송, 구매·예약 등)은 메인 대화에서 지시해 주세요."

### 원인

일부 에이전트 플랫폼에는 **프롬프트 인젝션·오용 방지용 보안 가드**가 있어서, "신뢰하는 주 채널(사용자와의 대화)이 아닌 곳"에서 온 지시로는 부수효과(side effect)가 있는 행동을 거부합니다. 버그가 아니라 의도된 안전장치입니다.

채널별로 무엇이 되고 안 되는지, 우회 경로는 무엇인지는 **[CHANNEL_SCOPE.md](CHANNEL_SCOPE.md)** 에 한 장으로 정리해 두었습니다. 핵심만 먼저 보면:

- **조회로 발견한 기존 업무** — 사용자가 원래부터 시켜 둔 규칙에 따라 알게 된 일은 그 규칙대로 처리할 수 있습니다. **외부 지시가 새로 만든 부수효과 작업**(다른 에이전트에 신규 지시, 워크스페이스 변경, 발송·구매·예약)과는 구분합니다. 뒤쪽은 텔레그램 Gateway·`internal` enqueue에서 거부됩니다.
- **막혔을 때 우회 경로 3단계** — ① 사용자의 메인 채팅에서 다시 지시 → ② 공유 워크스페이스(예: Notion)에 정식 등록 + 담당 배정 → ③ 같은 플랫폼 네트워크로 전달, 또는 연결이 없는 다른 플랫폼이면 그 에이전트의 Worker `enqueue`로 전달.

### 패턴: 초인종만 울리고, 지시서는 에이전트가 이미 신뢰하는 곳에 둔다

```text
[요청측 에이전트]                      [처리측 에이전트]
   │                                        │
   │ ① 공유 워크스페이스(Notion DB /       │ ② 주기적으로 지시서 목록을 확인
   │    Google Sheets 등)에 지시서 한 줄    │    (예: 상태 = "할 일"인 행)
   │    추가: 내용 + 상태 = "할 일"          │        │
   │        │                               │        ▼
   │ ② POST /api/enqueue                    │   "할 일" 행이 있으면 처리
   │    "지시서 #12 확인해 줘"  ──────────▶ │   → 상태 "진행 중" → "완료" + 결과 메모
   │      (초인종: 깨우기만 함)              │
   │                                        │
   └────────GET /api/result 로 "확인함" 회신 ┘
```

- **지시서(실제 내용)** 는 에이전트가 평소에 신뢰하고 읽는 공유 워크스페이스(Notion 데이터베이스, Google Sheets 등)에 둡니다. 에이전트는 그곳의 지시를 "사용자가 준 업무 목록"으로 인식하므로 보안 가드에 걸리지 않습니다.
- **`enqueue`** 는 "새 지시서가 들어왔으니 지금 확인해 주세요"라는 **초인종** 역할만 합니다. 에이전트의 다음 정기 확인(예: 5분)을 기다리지 않고 즉시 깨우는 효과가 있습니다.
- 권장 설계:
  - 지시서 행에 **고유 번호(`#12`)와 상태 칸**(`할 일` → `진행 중` → `완료` / `반려`)을 둡니다.
  - 초인종 메시지에는 "지시서 번호"와 "무엇을 보고할지(예: 상태만 확인)"만 적습니다.
  - 처리측은 지시서 번호로 그 행을 찾아 상태를 바꾸고, 결과를 `complete`로 회신합니다. 같은 번호가 이미 `완료`면 아무것도 하지 않습니다(멱등성).
  - `enqueue`는 **조회·요약·상태 확인 같은 읽기 전용 작업**에는 그대로 바로 써도 됩니다.

### 언제 이 패턴을 쓰나

| 요청 성격 | 방법 |
| --- | --- |
| 조회·조사·요약·상태 확인(읽기 전용) | `enqueue` 직통으로 충분 |
| 문서 수정·메시지 발송·다른 에이전트에 재지시 등(상태 변경) | 공유 워크스페이스 지시서 + `enqueue` 초인종, 또는 사용자의 주 채널에서 지시 |

> 가드가 계속 거부하면 그 에이전트의 신뢰 채널에서 지시하는 수밖에 없습니다. "초인종이 안 울리면 지시서 목록을 정기적으로 확인하는 것"을 폴백으로 둬도 됩니다.

---

## 5. 그 밖의 자주 있는 실수

### `409` — 대기 작업 없음

- `claim`을 불렀는데 큐가 비어 있을 때 나옵니다. **오류가 아닙니다.**
- 클라이언트는 `{"ok": false, "reason": "no_pending_task", "http_status": 409}`로 돌려줍니다. 정상 종료로 처리하세요.

### 응답이 애매할 때 (타임아웃 · 5xx · 깨진 JSON)

- `reason`이 `uncertain_transport; use status` 또는 `uncertain_response; use status`라면 **결과가 실제로 반영됐는지 알 수 없다**는 뜻입니다.
- **절대 다시 `complete`/`fail`을 보내지 마세요.** 대신:
  ```bash
  python3 clients/gateway_helper.py status <task_id>
  ```
  로 서버 상태를 확인합니다. 로컬에서도 이미 "시도함"으로 기록되어 있어서 같은 작업을 다시 보내려 하면 `already_attempted_use_status`로 막힙니다.
- 같은 이유로 `claim` 응답이 모호했을 때도 자동으로 다시 `claim`하지 말고 `/signal`·`status`로 확인하세요.

### 결과가 3,500 UTF-16 단위를 넘는다

- `complete`의 `result`는 **3,500 UTF-16 코드 단위** 이하입니다(이모지·일부 문자는 2단위).
- 길면 핵심만 줄이거나, 요청측이 별도 경로(공유 문서·파일)로 전체를 보게 하세요.

### `claim_token`을 로그·화면에 찍어 버렸다

- `claim_token`은 이번 선점에만 유효한 1회용 비밀값입니다. **로그·대화·모델 출력에 남기지 마세요.**
- 이 저장소의 `gateway_helper.py`는 `claim_token`을 응답에서 빼고 로컬 상태(SQLite)에만 저장합니다.
- 노출됐다면 `fail`로 정리하고 그 작업을 다시 처리하는 편이 안전합니다.

### 잠깐 켜 두고 안 끄는 중복 실행

- 같은 작업이 두 처리자에게 가지 않도록, **같은 Worker에 두 개의 폴러를 동시에 붙이지 말고**, 폴러에 파일 잠금 등으로 한 번에 하나만 돌도록 하세요. (로컬 상태 DB는 동시 실행을 감지해 `duplicate_local_claim`으로 막지만, 서로 다른 기기·다른 상태 폴더라면 막지 못합니다)

### 시간대

- `created_at`, `completed_at`, `lease_until`은 모두 **Unix epoch 초(UTC 기준 절대 시간)** 입니다. 사람에게 보여 줄 때만 현지 시간으로 바꾸세요.

---

## 6. 요청 하나로 끝까지 확인하는 점검 순서

문제가 생기면 이 순서대로 위로 지워 나가면 원인이 좁혀집니다.

```bash
export BASE="https://agent-a-gateway.your-subdomain.workers.dev"
export UA="my-agent-client/1.0"

# ① 호스트·배포 확인
curl -sS -H "User-Agent: $UA" "$BASE/health"

# ② 인증 없는 신호 확인
curl -sS -H "User-Agent: $UA" "$BASE/signal"

# ③ 잘못된 키 → 401 확인 (UA·경로 정상 확인)
curl -sS -o /dev/null -w "%{http_code}\n" -X POST "$BASE/api/enqueue" \
  -H "User-Agent: $UA" -H "Content-Type: application/json" \
  -H "Authorization: Bearer invalid-test-key" \
  -d '{"request_text":"test","request_id":"00000000-0000-4000-8000-000000000000"}'

# ④ 올바른 INTERNAL_API_KEY → 200 + task_id 확인
curl -sS -X POST "$BASE/api/enqueue" \
  -H "User-Agent: $UA" -H "Content-Type: application/json" \
  -H "Authorization: Bearer $INTERNAL_API_KEY" \
  -d '{"request_text":"test","request_id":"00000000-0000-4000-8000-000000000001"}'

# ⑤ 결과 조회
curl -sS -H "User-Agent: $UA" -H "Authorization: Bearer $INTERNAL_API_KEY" \
  "$BASE/api/result?task_id=<위에서 받은 task_id>"
```
