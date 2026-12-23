# OB Note

Obsidian형 **Local-first Plain Text** vault 웹 앱입니다.  
노트는 `.md`가 Source of Truth이고, 설정은 `.vault/`에 격리되며, 그래프·검색·백링크는 파생 캐시입니다.

`python installer.py`로 CloudFront / ALB / ECS / S3를 만들고 사이트 루트에 배포합니다 (다른 프로젝트와 인프라를 공유하지 않음).

| 항목 | 값 |
|---|---|
| 접속 경로 | `https://vault.my-agentic-ai.click` |
| React 앱 | [`web/`](web/) (`base: /`) |
| Vault (markdown) | **DynamoDB** `ob-note` (기준, `USER#{email}`) → S3 `{email}/vault/` (원본 미러) · 로컬 `data/{email}/vault/` (캐시) |
| App-data (DB) | S3 Files `/` → ECS `/mnt/app-data` |
| 로컬 working copy | `data/{userId}/vault/` |
| 설정 폴더 | `{user}/.vault/` (`.obsidian` 대체) |
| 공개 공유 인덱스 | `vault/_public/shares_index.json` |

<img width="604" height="774" alt="skills_over_mcp" src="https://github.com/user-attachments/assets/1b40f140-fabf-4967-b4a1-10f8dbf0dcfa" />

## 아키텍처

노트는 **DynamoDB가 기준(source of truth)** 이고, S3는 그 원본 사본, 로컬 working copy는 읽기용 캐시입니다.
자세한 설계는 [docs/DYNAMODB_NOTES.md](docs/DYNAMODB_NOTES.md).



```text
CloudFront-for-ob-note
  └─ ALB (alb-for-ob-note)
       └─ /*       → ECS service-for-ob-note
            ├─ DynamoDB  ob-note      ← 모든 노트 read/write/list/rename/delete의 기준
            │     └─(outbox)─► S3 {userId}/vault/  ← 항상 최신 원본 유지 (다운로드·압축·백업)
            ├─ working: /app/data/{userId}/vault/  ← DynamoDB에서 파생된 캐시 (언제든 재생성)
            └─ /mnt/app-data/{userId}/notes.db     ← agent 채팅 기록 (S3 Files, ECS only)
```

- **한 방향 흐름**: `API → DynamoDB → (S3, 로컬 캐시)`. S3에서 로컬로 내려받아 병합하는 단계가 없어서,
  읽는 도중 다른 작업이 파일을 덮어쓰거나 지우는 경로가 없습니다.
- **S3 반영**: 쓰기는 DynamoDB 조건부 put 후 바로 응답하고, S3 업로드는 백그라운드에서 이어집니다.
  DynamoDB 항목 자체가 durable outbox라서 ECS task가 교체돼도 다음 task가 이어서 반영합니다.
  삭제·이름변경은 같은 트랜잭션에 S3 tombstone을 남겨 S3 원본도 반드시 지워집니다.
- **큰 파일·이미지·영상**: DynamoDB 항목 한도(400KB) 때문에 본문은 S3에 두고 메타만 DynamoDB에 둡니다.
- **계정 분리**: Google `userId`(email)로 DynamoDB `USER#{email}`·로컬 `data/{email}/`를 나누고, **S3 object prefix도 전체 이메일(소문자)**(`kyopark2014@gmail.com/vault/…`)을 사용합니다. local-part만 쓰면 `a@x.com`과 `a@y.com`이 같은 vault를 공유하게 됩니다
- **압축/다운로드**: 시작 전에 S3 반영을 끝내고 로컬 사본을 완성한 뒤 진행하므로 zip은 S3 원본과 같습니다.
- **설정 파일** `.vault/*.json`(공유 목록, 폴더 정렬 등)은 노트가 아니라서 기존처럼 S3 객체로 두고,
  새 task 시작 시 없는 것만 한 번 복원합니다.
- **App-data (ECS only)**: `notes.db`는 이제 agent 채팅 기록만 담고, 노트 id는 DynamoDB의 `note_id`를 씁니다.
  S3 Files를 `/mnt/app-data`에 마운트하는 방식(working → persist 복사)은 그대로입니다.
- **레거시 모드**: `dynamodb_table`이 없거나 `NOTES_DDB_DISABLE=1`이면 기존 로컬+S3 큐 동작을 유지합니다.
  로컬 개발(`run_local.sh`)은 `VAULT_S3_ENABLE`이 없으므로 DynamoDB 없이 동작합니다.

### DynamoDB 마이그레이션 / 점검

```bash
.venv/bin/python migrate_notes_to_dynamodb.py --dry-run        # 계획만 출력 (아무것도 쓰지 않음)
.venv/bin/python migrate_notes_to_dynamodb.py --create-table   # 테이블 생성 + S3 노트 복사 (S3는 읽기 전용)
.venv/bin/python migrate_notes_to_dynamodb.py --verify         # DynamoDB ↔ S3 일치 여부만 점검
```

- 재실행해도 안전합니다. DynamoDB 쪽 내용이 S3와 다르면 덮어쓰지 않고 `conflicts`로 보고합니다(`--overwrite`로 강제).
- 기존 `{user}/notes.db`의 `note_id`를 그대로 승계해 agent 채팅 기록이 유지됩니다.
- 같은 노트가 NFC/NFD(한글 유니코드 표기)로 중복 저장된 경우 더 최신 쪽을 채택하고, 나머지는 S3에 그대로 둔 채 리포트합니다.
- 테스트: `.venv/bin/python -m pytest tests` (moto로 DynamoDB/S3를 흉내 내므로 AWS 계정이 필요 없습니다).

## 빠른 시작 (로컬)

```bash
cd ob-note
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
chmod +x run_local.sh
./run_local.sh
```

브라우저: [http://localhost:8502/](http://localhost:8502/)

로컬에서는 `ALLOW_LOCAL_AUTH_BYPASS=1`로 세션 없이 동작합니다.

프론트만 개발할 때:

```bash
# 터미널 1 — API
PYTHONPATH=. ALLOW_LOCAL_AUTH_BYPASS=1 uvicorn application.server:app --port 8502

# 터미널 2 — Vite
cd web && npm install && npm run dev
# http://localhost:5174/
```

## Vault 구조

```text
data/
├── vault/_public/shares_index.json   # token → user_id (공개 /s/{token})
├── alice@example.com/vault/          # working copy
│   ├── 00-Inbox/
│   ├── notes/
│   ├── attachments/
│   └── .vault/
│       ├── app.json
│       ├── shares.json
│       ├── graph.json
│       ├── pending_s3_ops.json
│       └── cache/
└── bob@example.com/vault/
```

`userId`(email)는 path-safe segment로 sanitize됩니다. `_public` 등은 예약 이름입니다.

위키링크 `[[Note]]`, frontmatter(`aliases`, `tags`)를 파싱해 그래프·검색·백링크를 만듭니다.

**좌측 rail → Graph**

| 메뉴 | 동작 |
|---|---|
| Sync | vault markdown 위키링크 인덱스를 갱신하고 Notes Graph HTML 생성 |
| Rebuild | 캐시를 비우고 전체 재빌드 |
| Graph | Notes Graph 모달 (Force Atlas / Neo4j Explore / Holistic View · 검색·범례) |
| Configure | 포함할 폴더·미해결 링크 표시 설정 |

## API

| Method | Path | 설명 |
|---|---|---|
| GET | `/api/health` | 헬스체크 |
| GET | `/api/session` | 공유 세션 확인 |
| GET/PUT | `/api/prefs` | 계정 UI prefs (핀·정렬·테마 등 → DynamoDB `META#ui`) |
| GET | `/api/files/tree` | 파일 트리 |
| GET | `/api/files/list?prefix=&ext=` | 플랫 파일 목록 |
| GET | `/api/files/read?path=` | 노트 읽기 |
| PUT | `/api/files/write` | 노트 저장(덮어쓰기) |
| POST | `/api/files/append` | 노트 이어쓰기 |
| POST | `/api/files/sync` | DynamoDB→S3 반영(outbox flush) 후 로컬 캐시 갱신 (S3→DynamoDB pull 없음) |
| GET | `/api/files/sync` | S3 반영 대기(outbox) 상태 |
| POST | `/api/files/share` | 노트·파일·폴더 public 공유 링크 생성/재사용 |
| GET | `/api/files/shares` | 공유 목록 |
| POST | `/api/files/share/delete` | 공유 토큰 삭제 |
| GET | `/s/{token}` | **공개** markdown viewer (쿠키 불필요) |
| GET | `/s/{token}/raw?path=` | **공개** 상대 이미지/첨부 |
| POST | `/api/files/mkdir` | 폴더 생성 |
| POST | `/api/files/rename` | 이동/이름변경 |
| POST | `/api/files/delete` | 삭제 |
| GET | `/api/search?q=` | 검색 |
| GET | `/api/graph` | Notes 위키링크 그래프 JSON |
| GET | `/api/graph/status` | Notes 그래프 동기화 상태 |
| POST | `/api/graph/sync` | Notes Sync (`?full=1` = Rebuild) |
| POST | `/api/graph/rebuild` | Notes 전체 재빌드 |
| GET | `/api/graph/graph` | Notes Graph HTML (iframe) |
| PATCH | `/api/graph/pattern` | 그래프 뷰 패턴 전환 |
| GET/PUT | `/api/graph/sources` | Notes Configure (포함 폴더) |
| GET | `/api/graph/backlinks` | 백링크 |
| GET | `/api/agent/health` | Open Agent(LangGraph) 준비 여부 |
| GET | `/api/agent/models` | 선택 가능한 모델 목록 |
| GET | `/api/agent/note-meta?path=` | 에이전트 칩용 노트 메타 |
| POST | `/api/agent/chat` | Open Agent SSE (`token` / `tool` / `note_updated` / `done`) |

인증: `agent_user_id` 쿠키, `Authorization: Bearer <session>`, 또는 **Cognito ID token** (`Authorization: Bearer <Cognito ID token>`, JWKS로 검증). 레거시 `VaultAgent` HMAC은 Cognito가 설정되면 기본 비활성입니다.

- Secrets Manager 키: `ob-note/session-signing-key` (웹 세션)
- Secrets Manager 키: `ob-note/vault-agent-token` (use-vault skill / AgentCore)
- 또는 환경변수 `SESSION_SIGNING_KEY` / `VAULT_AGENT_TOKEN`
- 미인증 시 같은 앱의 로그인 UI 표시 (Cognito Hosted UI → Google federation)
- `/s/*` 공개 viewer만 세션 없이 접근 가능

Open Agent 사용법·동작은 [Agent로 Note 수정하기](#agent로-note-수정하기)를 보세요.

## Agent로 Note 수정하기

선택한 마크다운 노트를 **ECS 인프로세스 LangGraph** 에이전트로 요약·수정합니다.  
(이전 AgentCore InvokeHarness + Code Interpreter 경로는 제거되었습니다 — CI 샌드박스 권한으로 노트 저장이 실패하던 문제를 해결하기 위함입니다.)

노트 I/O는 **`vault_read` / `vault_write` / `vault_search` / `vault_list`** 도구가 같은 프로세스에서 vault를 직접 읽고 씁니다.  
계산용으로 `execute_code` / `bash`도 제공하지만, **노트 저장에는 쓰지 않습니다.**

### 여는 방법

| 진입점 | 동작 |
|---|---|
| 노트 우클릭 → **Open agent** | 문서 창 오른쪽에 Agent 패널 오픈 |
| 문서 툴바 **Agent** 아이콘 | 현재 열린 노트로 동일하게 오픈 |

패널 UI는 타임라인 · tool 카드 · 입력창 구성입니다.

### 구성 (LangGraph)

| 항목 | 내용 |
|---|---|
| Runtime | ECS 앱 프로세스 내 LangGraph StateGraph (`application/open_agent/`) |
| Tools | `vault_*` (직접 vault 쓰기) + `execute_code` / `bash` (계산 전용) |
| 모델 | 좌측 rail 하단 **Model** 아이콘에서 선택 (기본 `Claude 4.6 Sonnet`) |
| 세션 | 채팅 `session_id` = 노트 `note_id` (대화방); 히스토리는 SQLite |

첨부/선택 노트 본문은 프롬프트에 넣지 않고, 에이전트가 `vault_read`로 가져옵니다.  
레거시 `<<<VAULT_WRITE>>>` 마커가 응답에 남아 있으면 서버가 파싱해 저장하는 폴백도 유지합니다.

배포 시 `python installer.py`는 Open Agent를 **langgraph** 백엔드로 설정합니다 (InvokeHarness 프로비저닝 없음).

### 요청 흐름

```text
UI (Agent 패널)
  → POST /api/agent/chat  (SSE)
  → LangGraph StateGraph (agent ↔ tools)
  → vault_read / vault_write / vault_search / …
  → 스트림: token / text / tool / tool_result / note_updated
  → 에디터 탭 다시 로드
```

1. **선택 노트**: 입력창 칩으로 경로·크기가 보이고, 본문은 `vault_read`로 가져옵니다.
2. **모델**: rail Model에서 고른 display name이 `model_name`으로 전달되고, 서버가 Bedrock `modelId`로 변환합니다.
3. **도구**: 노트 수정은 `vault_write`, 계산은 `execute_code`/`bash`. UI에는 **tool / tool_result** 카드가 타임라인에 표시됩니다.
4. **최종 답변**: tool 카드 **아래**에 텍스트가 오도록 서버·클라이언트가 타임라인을 맞춥니다.

### 노트 저장 (`vault_write`)

에이전트가 `vault_write(path, content)`를 호출하면 **같은 ECS 프로세스**에서 vault 파일을 덮어쓰고 인덱스를 갱신합니다.  
(Code Interpreter 샌드박스 ACL과 무관합니다.)

레거시 폴백으로 응답에 아래 마커가 있으면 서버가 파싱해 저장합니다.

```text
<<<VAULT_WRITE Meeting/Weekly-Sync.md>>>
# Weekly Sync

본문 전체 (YAML frontmatter 금지)
<<<END_VAULT_WRITE>>>
```

- 선택된 노트 경로만 쓰기가 허용됩니다 (다른 path는 도구가 거부).
- 저장 후 UI에 `vault_write` tool 카드와 `note_updated`가 보이고 Preview/Edit 탭이 갱신됩니다.

### 첨부 (사진 / Load files)

입력창 **+** 는 메시지 입력 전과 관계없이 항상 사용할 수 있습니다.

| 메뉴 | 동작 |
|---|---|
| **사진 첨부** | 이미지 선택 또는 Ctrl/⌘+V 붙여넣기 → **현재 노트와 같은 폴더**에 저장 → 미리보기 칩 |
| **Load files** | 문서/텍스트 등을 같은 폴더에 올린 뒤 칩으로 표시 |

전송 시:

- 이미지: Bedrock Converse로 설명을 뽑아 프롬프트에 합침 (InvokeHarness는 텍스트 전용)
- 텍스트형 파일: 본문을 프롬프트에 포함
- 바이너리: 경로·크기만 안내

파일명은 충돌 방지를 위해 `타임스탬프-원본이름` 형식으로 저장됩니다.

### Preview와 Mermaid

노트 Preview와 공개 공유 페이지(`/s/…`)에서 mermaid 펜스 코드 블록(예: flowchart)은 다이어그램으로 렌더링됩니다. Edit 모드에서는 원문 그대로입니다. 공유 페이지의 목록 중첩, 줄바꿈, 본문 서식은 노트 Preview의 markdown과 맞춥니다.

### API 요약

| Method | Path | 설명 |
|---|---|---|
| GET | `/api/agent/health` | harness·skill·모델 기본값 |
| GET | `/api/agent/models` | 선택 가능 모델 목록 |
| GET | `/api/agent/note-meta?path=` | 칩용 name/size |
| POST | `/api/agent/chat` | SSE 채팅 (`prompt`, `note_path`, `session_id`, `model_name`, `image_paths`, `file_paths`) |

SSE 이벤트 예: `session`, `token`, `text`, `tool`, `tool_result`, `note_updated`, `done`, `error`.

다른 앱에서 vault를 쓰려면 [외부 공유하기](#외부-공유하기)를 보세요.

## 외부 공유하기

다른 에이전트·앱이 OB Note vault를 읽고 쓰려면 **use-vault MCP**(도구 + Skills over MCP)를 사용합니다.  
같은 vault HTTP API(`https://vault.my-agentic-ai.click/api/…`)를 호출하며, 계정은 `actor_id`(email)로 분리됩니다.

| 방식 | 적합한 경우 | 진입점 |
|---|---|---|
| **MCP + Skills** | MCP 클라이언트·AgentCore 앱 (권장) | [`MCP/use-vault/`](MCP/use-vault/) — `vault_*` 도구 + `skill://my-vaults/SKILL.md` |
| **search-note MCP** | Notes 그래프 검색 | [`MCP/search-note/`](MCP/search-note/) + [`create_mcp.py`](create_mcp.py) |

인증: 두 MCP Runtime은 **CUSTOM_JWT**(agentic-work가 만든 Cognito User Pool)로 보호됩니다. 호출자는 `Authorization: Bearer <Cognito ID token>`을 보내고, MCP는 이 토큰을 그대로 vault API로 전달하며 ob-note가 JWKS로 검증해 사용자(email)를 결정합니다. 기존 VaultUser(Ed25519) 토큰 흐름은 제거되었습니다.

워크플로 지침(폴더 규약·합니다체·deep link·Open Agent `VAULT_WRITE`)은  
[`MCP/use-vault/skills/my-vaults/SKILL.md`](MCP/use-vault/skills/my-vaults/SKILL.md)가 **단일 소스**입니다.  
agentic-work는 Skills over MCP로 이 지침을 로드합니다 (`agentic-work/skills-over-mcp.md`).

### MCP 활용

같은 vault API를 **AgentCore Runtime MCP**(Streamable HTTP)로 배포하면 MCP 도구로 읽고 쓸 수 있습니다.  
harness-work의 KB MCP는 **Gateway + Runtime**이지만, OB Note는 **Runtime MCP만** 제공합니다 (Gateway 없음).

#### 구성 코드

| 경로 | 역할 |
|------|------|
| [`MCP/use-vault/`](MCP/use-vault/) | vault 읽기/쓰기 Streamable HTTP MCP + [`installer.py`](MCP/use-vault/installer.py) / [`uninstaller.py`](MCP/use-vault/uninstaller.py) |
| [`MCP/search-note/`](MCP/search-note/) | Notes 그래프 검색 MCP + [`installer.py`](MCP/search-note/installer.py) / [`uninstaller.py`](MCP/search-note/uninstaller.py) |
| [`create_mcp.py`](create_mcp.py) | 멀티 타겟 MCP 배포 헬퍼 (`--target use-vault\|search-note\|all`) |

MCP 서버는 vault 저장소를 직접 열지 않고 `OB_DOCS_URL`의 HTTP API를 호출합니다.  
도구마다 **`actor_id`**(계정 email/login id)가 필수이며, Runtime은 호출자의 `Authorization: Bearer <Cognito ID token>`(`requestHeaderAllowlist: ["Authorization"]`)을 vault API로 전달합니다.

```text
Other app (Bearer Cognito ID token)
  → AgentCore Runtime MCP (CUSTOM_JWT)  URL  (use_vault_mcp_url / search_note_mcp_url)
       → MCP tools (+ actor_id)
            → https://vault…/api/files|search|graph  (Bearer 전달 → ob-note가 JWKS 검증)
                 → {actor_id}/vault/…
```

#### 도구

**use-vault**

| Tool | 설명 |
|------|------|
| `vault_health` / `vault_tree` / `vault_list` / `vault_read` | 조회 |
| `vault_search` / `vault_graph` / `vault_backlinks` | 전문 검색·위키링크 그래프 |
| `vault_write` / `vault_append` / `vault_str_replace` / `vault_mkdir` / `vault_rename` / `vault_delete` | 쓰기 |
| `vault_rebuild` | 그래프 재빌드 |

**search-note**

| Tool | 설명 |
|------|------|
| `search_note` | Notes Knowledge Graph 문서 검색 (BFS/DFS + excerpt). `vault_search`와 달리 그래프 순회 기반 |

#### 배포

```bash
cd ob-note
# use-vault / search-note (권장: 패키지 installer — korea-weather 형식)
python MCP/use-vault/installer.py
python MCP/search-note/installer.py
# 또는
python installer.py --use-vault-only
python installer.py --search-note-only
python create_mcp.py --target all   # 둘 다 (호환)

# 삭제
python MCP/use-vault/uninstaller.py --yes
python MCP/search-note/uninstaller.py --yes
# 또는 python uninstaller.py --use-vault-only|--search-note-only --yes
```

수행 내용 (타겟별):

1. Cognito 설정(`cognito_user_pool_id`, `cognito_client_id`, `cognito_allowed_client_ids`)을 상위 `config.json`에서 읽음  
2. IAM role `role-{target}-mcp-for-ob-note-{region}` (ECR pull, Secrets, logs)  
3. `MCP/<target>` 이미지 빌드 → ECR `use_vault` / `search_note`  
4. AgentCore Runtime 생성/갱신 (`serverProtocol=MCP`, `networkMode=PUBLIC`)  
5. `authorizerConfiguration`(CUSTOM_JWT, discovery URL + `allowedAudience`) 적용. 기존 resource policy가 붙어 있으면 먼저 제거한 뒤 갱신 (policy가 있으면 authorizer를 바꿀 수 없음)  
6. `config.json`에 `{use_vault|search_note}_mcp_runtime_arn` / `_url` 등 저장  

Runtime 엔드포인트는 **CUSTOM_JWT**입니다. 유효한 Cognito **ID token**(`aud` = 허용된 app client)이 없으면 **401/403**이 납니다. SigV4 호출은 더 이상 지원하지 않습니다 (Gateway target으로도 붙이지 않고 agent가 직접 연결).

#### 다른 앱 설정 (`mcp.json`)

배포 후 `config.json`의 `use_vault_mcp_url` / `search_note_mcp_url`을 씁니다. 클라이언트는 로그인한 사용자의 Cognito ID token을 `Authorization: Bearer` 헤더로 보내야 합니다.

```json
{
  "mcpServers": {
    "use-vault": {
      "type": "streamable_http",
      "url": "https://bedrock-agentcore.us-west-2.amazonaws.com/runtimes/arn%3Aaws%3Abedrock-agentcore%3Aus-west-2%3AACCOUNT%3Aruntime%2Fuse_vault-XXXX/invocations?qualifier=DEFAULT",
      "headers": { "Authorization": "Bearer <Cognito ID token>" }
    },
    "search-note": {
      "type": "streamable_http",
      "url": "https://bedrock-agentcore.us-west-2.amazonaws.com/runtimes/arn%3Aaws%3Abedrock-agentcore%3Aus-west-2%3AACCOUNT%3Aruntime%2Fsearch_note-XXXX/invocations?qualifier=DEFAULT",
      "headers": { "Authorization": "Bearer <Cognito ID token>" }
    }
  }
}
```

| 필드 | 값 |
|------|-----|
| `type` | `streamable_http` |
| `url` | `config.json` → `use_vault_mcp_url` 또는 `search_note_mcp_url` |
| `headers.Authorization` | `Bearer <Cognito ID token>` (access token 아님: email claim 필요) |

토큰의 `aud`가 `cognito_allowed_client_ids`에 있어야 합니다.  
도구 호출 시 **`actor_id`에 vault 소유자 email**을 넘기세요.  
로컬: [`MCP/use-vault/README.md`](MCP/use-vault/README.md), [`MCP/search-note/README.md`](MCP/search-note/README.md).

## 노트 deep link (로그인 필요)

주소창에 vault 상대경로를 넣어 **본인 계정**의 노트로 바로 이동합니다. public 공유(`/s/{token}`)가 아닙니다.  
로그인되어 있지 않으면 로그인 화면을 띄운 뒤, 성공하면 해당 노트를 엽니다.

**URL 형식**

```text
https://vault.my-agentic-ai.click/?note=AI/Knowledge%20Graph/Note.md
```

- 쿼리 키: `note` (별칭 `path`도 허용)
- 값은 vault 상대경로. 공백·한글은 URL 인코딩(`%20` 등)
- `.md` 생략 시 자동으로 붙입니다
- 노트를 열 때마다 주소창의 `?note=`가 현재 경로로 갱신되므로, 주소창을 복사해 같은 계정으로 공유할 수 있습니다
- `https://vault…:note?"…"` 형태는 포트/문법상 유효하지 않습니다. 반드시 `/?note=…`를 사용하세요

**예시**

```text
https://vault.my-agentic-ai.click/?note=AI/Ontology.md
https://vault.my-agentic-ai.click/?note=Meeting/Sprint-Review.md
```

## 노트의 public 공유

로그인된 사용자가 markdown 노트, **첨부 파일**(PDF/PPT/Excel/ZIP 등), 또는 **폴더**를 **쿠키 없이** 볼 수 있는 CloudFront URL로 공유합니다. 노트·폴더는 HTML viewer, 파일은 브라우저에서 열리거나 다운로드됩니다.

노트 폴더에는 이미지·동영상뿐 아니라 **PDF / PPT / Excel / ZIP** 을 드래그앤드롭으로 넣을 수 있습니다 (최대 15MB).

**UI**

1. 노트·파일·폴더 우클릭 → **Share public link** → 새 탭에서 공개 페이지 오픈
2. Settings → **Shared List** → 제목 · 종류(Note/File/Folder) · 공유 시각 · URL 목록, **Link**(열기) / **삭제**
3. Settings → **Share permission** → 폴더 공유 위키 범위: Current / 1-hop(기본) / Shared folder / Entire vault

**폴더 공유**

- 폴더당 토큰 하나. 방문 시 해당 폴더의 **직속 `.md`만** 동적으로 나열합니다 (하위 폴더는 포함하지 않음).
- 목록의 노트는 `/s/{token}/n/{Note.md}` 로만 열리며, 노트별 독립 public 토큰은 만들지 않습니다.
- 폴더 토큰을 삭제하면 인덱스·노트·asset URL이 모두 무효화됩니다.
- 노트 본문의 `[[위키링크]]` 는 Settings → **Share permission** 에 따라 공개 범위가 정해집니다 (기본값 **1-hop**).
  - **Current**: 공유 폴더 **직속 `.md`** 끼리만
  - **1-hop**: 직속 노트 + 그 노트들이 **직접** 가리키는 문서(`[[위키링크]]`, `[제목](노트.md)`, `/s/{token}/w/…`, 상위·다른 폴더 포함). 외부 노트의 추가 hop은 열리지 않음
  - **Shared folder**: 공유 폴더 트리 아래 모든 `.md` (하위 폴더 포함). 인덱스 목록은 여전히 직속만
  - **Entire vault**: vault 내 임의 노트
- **단일 노트 공유**에서도 `[[위키링크]]` 와 `[제목](노트.md)` 가 동작합니다. 공유 노트에서 **직접** 가리키는 노트만 같은 토큰의 `/s/{token}/w/…` 로 열리며, vault 전체는 노출되지 않습니다.

**노트·폴더 삭제·이동**

- 노트(또는 폴더) **삭제** 시 해당 경로의 public share 는 Shared List / `{user}/.vault/shares.json` 과 `_public/shares_index.json` 에서 함께 제거됩니다. 공개 URL은 더 이상 열리지 않습니다.
- 노트·폴더 **이동·이름 변경** 시 share 경로가 새 위치로 갱신되고, 노트 본문도 S3에 다시 올려 CloudFront에서도 이어집니다.

**URL 형식** (`config.json`의 `sharing_url`)

```text
https://vault.my-agentic-ai.click/s/{token}              # 노트 viewer · 파일 · 폴더 인덱스
https://vault.my-agentic-ai.click/s/{token}/n/{Note.md}  # 폴더 공유 안의 직속 노트
```

**생성 흐름** (인증 필요)

```text
POST /api/files/share  { "path": "folder/Note.md" }   # 노트
POST /api/files/share  { "path": "folder/deck.pdf" }  # 파일 (pdf/ppt/xls/zip…)
POST /api/files/share  { "path": "folder" }           # 폴더
  → {user}/.vault/shares.json 에 token 등록 (type: note|file|folder)
  → vault/_public/shares_index.json 에 token → user_id 등록
  → { url, url_path, token, title, type, created_at } 반환

GET  /api/files/share/permission
PUT  /api/files/share/permission  { "permission": "one_hop" }
  → current | one_hop | folder | vault  (기본 one_hop, shares.json top-level)
```

**접속 흐름** (인증 불필요)

```text
GET /s/{token}
  → _public/shares_index.json 에서 token → user_id + path (+ type)
  → type=note  : vault .md → HTML viewer
  → type=file  : PDF는 인라인, 그 외는 다운로드
  → type=folder: 직속 .md 목록 → 인덱스 HTML

GET /s/{token}/n/{Note.md}   # folder share only
  → {folder}/{Note.md} 를 HTML viewer 로 반환

GET /s/{token}/w/{vault/path.md}  # Share permission 범위 안의 위키 대상
```

- 노트 본문 상대 이미지(`![](img.png)`)는 `/s/{token}/raw?path=…` (폴더 공유는 `?note=…&path=…`) 로 다시 쓰여 공개 제공됩니다.
- 공개 viewer는 헤딩에 `id`를 붙이고, `## 목차` 아래 항목이 본문 헤딩과 같으면 `#앵커` 링크로 연결합니다.
- SPA catch-all(`/{path}`)은 `api/`, `s/` 를 제외합니다. 공개 URL이 vault 앱 전체가 보이면 **구버전 배포**이거나 롤아웃 전일 수 있습니다.

## ECS / ALB

1. **S3**: 프로젝트 버킷 — `{userId}/vault/` (markdown API sync), `{userId}/backup/` (compress zip). notes.db는 `{userId}/notes.db`
2. **S3 Files (ECS only)**: 버킷 `/` → 컨테이너 `/mnt/app-data` (notes.db persist)
3. **ECS 서비스**: 이 이미지, 포트 `8502`, health `/api/health`
4. **ALB listener rule**: path `/*` (+ CloudFront origin header) → ob-note target group
5. **CloudFront**: ALB origin (`CloudFront-for-ob-note`) + alias `vault.my-agentic-ai.click`  
   (`config.json`의 `custom_domain` / `sharing_url`)

환경변수 예:

```bash
APP_CONFIG_JSON='{...config.json...}'
SESSION_SIGNING_KEY=...
VAULT_S3_ENABLE=1
VAULT_DIR=/app/data
APP_DATA_MOUNT=/mnt/app-data
TASK_DB_MOUNT=/mnt/app-data
```

## Docker

```bash
docker build -t ob-note .
docker run --rm -p 8502:8502 \
  -e ALLOW_LOCAL_AUTH_BYPASS=1 \
  -v "$PWD/data:/app/data" \
  ob-note
```

## 배포 (installer)

`config.json`이 없거나 일부만 있어도 `installer.py`가 전용 인프라를 만든 뒤 배포합니다.

```bash
python installer.py
```

배포 후 URL: `https://vault.my-agentic-ai.click`  
(`custom_domain`이 비어 있거나 ACM이 미발급이면 CloudFront 기본 도메인 사용)

### 커스텀 도메인 (`vault.my-agentic-ai.click`)

- **인프라 계정** (`default` / `262976740991`): CloudFront + ACM(us-east-1)
- **DNS 계정** (`stock` / `567536745292`): Route53 `my-agentic-ai.click`

installer가 `route53_profile`(`stock`)으로 ACM 검증 CNAME과 A/AAAA alias를 자동 등록합니다.

Google OAuth 콘솔의 **Authorized redirect URI**에 Cognito 도메인의 `https://<cognito_domain>.auth.<region>.amazoncognito.com/oauth2/idpresponse` 를 등록하세요 (Cognito가 Google로 보내는 redirect URI).

### 인증하기

웹 로그인은 **Cognito Hosted UI (Authorization Code + PKCE) → Google federation** 하나로 통일되었습니다. Google에 직접 붙는 경로(GIS credential / access token)는 제거되었고 `POST /api/session`에 `credential`/`access_token`을 보내면 **410**이 반환됩니다.

- Cognito User Pool은 **agentic-work**가 생성합니다 (`agentic-work/scripts/setup_cognito_gateway.py`: User Pool `agentic-work-users`, Google IdP, Hosted UI 도메인, app client `agentic-work-web` / `ob-note-web`). 이 스크립트가 ob-note의 `config.json`에 `cognito_*` 값을 기록합니다.
- `agentic-work/installer.py`가 `scripts/setup_cognito_gateway.py`를 자동 실행합니다 (이미 구성돼 있으면 skip). Google OAuth client secret은 Secrets Manager `agentic-work/google-oauth-client`에 저장되며, 없으면 설치 중 한 번 입력을 받습니다.
- Google IdP attribute mapping에 `email`, **`email_verified`**, `name`, `picture`, `username`이 포함되어야 합니다.
- agentic-work와 ob-note는 **같은 User Pool**을 쓰므로, 같은 Cognito ID token으로 use-vault / search-note MCP도 인증합니다.

```json
{
  "cognito_user_pool_id": "us-west-2_XXXXXXXXX",
  "cognito_region": "us-west-2",
  "cognito_domain": "agentic-work-<account>",
  "cognito_client_id": "<ob-note-web client id>",
  "cognito_allowed_client_ids": ["<ob-note-web>", "<agentic-work-web>"]
}
```

로그인 흐름:

```text
브라우저 → GET /api/session/cognito/login
        → (PKCE, 서명된 state 쿠키 ob_cognito_login) Cognito Hosted UI → Google
        → GET /api/session/cognito/callback?code&state
        → code 교환 → ID token JWKS 검증 → allowlist 확인 → 세션 쿠키 → /
        (실패 시 /?login_error=…)
```

- 검증 (`application/cognito_federation.py`): RS256, issuer, audience(`cognito_allowed_client_ids` + `cognito_client_id`), `token_use=id`, `email` 필수, `email_verified`가 `false`면 거부.
- 사용자 id는 소문자 email이며, 허용 계정은 DynamoDB `ob-note`의 `APP#allowlist` 항목이 기준입니다 (항목이 없을 때만 `allowlist.json`으로 시드). 관리 API는 `GET/POST/DELETE /api/allowlist`이며 admin(`admin_emails` 또는 기본 `kyopark2014@gmail.com`)만 호출할 수 있습니다.
- `GET /api/config`의 `cognito_login`이 true일 때 로그인 버튼이 Cognito로 이동합니다 (`cognito_domain`이 앱 설정에 들어가 있어야 하므로 installer로 재배포가 필요합니다).
- Cognito가 설정되면 레거시 HMAC(`VaultAgent`) 사용자 인증은 기본 비활성입니다.
- VaultUser(Ed25519) 토큰 흐름과 `vault_user_token_public_key` 설정은 제거되었습니다.

**문제 해결**

| 증상 | 원인 / 조치 |
|---|---|
| Google `redirect_uri_mismatch` | Google 콘솔에 Cognito `/oauth2/idpresponse` redirect URI 등록 |
| `/?login_error=…` + 로그 `Cognito login rejected: Email is not verified` | IdP mapping에 `email_verified`가 없던 때 생성된 federated 사용자(`Google_<sub>`)에 `email_verified=false`가 남음. mapping을 고친 뒤 해당 사용자를 삭제(`aws cognito-idp admin-delete-user`)하고 다시 로그인하면 재생성됨 |
| 로그인 버튼이 "Cognito 로그인이 설정되지 않았습니다" | 배포된 앱 설정에 `cognito_domain` 누락 → installer 재배포 |

로컬 개발만 `ALLOW_LOCAL_AUTH_BYPASS=1`로 User ID 입력을 허용합니다 (loopback).

### config.json

- 없으면 생성합니다. `accountId` / `region` / `s3_bucket` 등은 STS·기본값으로 채웁니다.
- 버킷 기본값: `storage-for-ob-note-{account}-{region}`
- `custom_domain` 기본값: `vault.my-agentic-ai.click` → `sharing_url`
- 인증 키: `cognito_*` (위 **인증하기** 참고). agentic-work installer가 기록하므로 **agentic-work를 먼저 설치**해야 합니다

### installer가 수행하는 일

0. **인프라 ensure** (`shared_infra.py`)
   - S3 `storage-for-ob-note-{account}-{region}`
   - Secrets: `ob-note/cloudfront-alb-origin-header`, `ob-note/session-signing-key`
   - IAM: `role-ecs-{task,execution}-for-ob-note-{region}`
   - ECS cluster `cluster-for-ob-note`
   - VPC + `alb-for-ob-note` (없으면 생성)
   - ACM + CloudFront `CloudFront-for-ob-note` (alias → `custom_domain`) → `sharing_url`
1. **skills 업로드** (`MCP/use-vault/skills/my-vaults` → `s3://…/skills/`)
2. **AgentCore Harness** (`ob_note`, skill=`my-vaults`, tools=`exa` + `code`) → `HARNESS_ARN`
3. ECR `ecr-for-ob-note` 빌드/푸시
4. ALB rule `/*` → `TG-for-ob-note` (CloudFront origin header 조건)
5. ECS `service-for-ob-note` on `cluster-for-ob-note`
   - 계정 vault는 로그인 시 `{userId}/vault/`에 생성 (installer가 샘플 노트를 seed하지 않음)

### 제거 (uninstaller)

```bash
python uninstaller.py
python uninstaller.py --yes
python uninstaller.py --yes --keep-s3              # 버킷 유지
python uninstaller.py --yes --keep-s3 --purge-vault-prefix
```

- ECS · TG · `/*` rule · ECR · 로그 · secrets · CloudFront · ALB/VPC/cluster/IAM · S3 삭제
- `--keep-s3`면 버킷만 남깁니다
