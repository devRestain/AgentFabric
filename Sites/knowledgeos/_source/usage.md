# 사용 가이드

이 페이지는 KnowledgeOS를 **Obsidian에서 실제로 누르고, 클릭 뒤에 어떤 일이 벌어지는지 확인하며, 콘솔·CLI·예약 작업까지 운영하는 순서**를 안내합니다. 각 기능의 상세한 내부 판단과 규칙은 해당 기능 페이지([[c1]]~[[c12]])에서 이어서 읽을 수 있습니다.

한 가지만 먼저 잡으면 헷갈리지 않습니다. **문서 작성·검토는 Obsidian 안에서** 그대로 유지하고, **상태 확인·작업 취소·예약 일시정지·결과 불명 기록은 소유자가 선택해 둔 Mac 로컬 브라우저 관리 콘솔(`frontend/`, 별도 로그인·토큰 없는 `127.0.0.1:8765` loopback 전용)과 CLI에서** 합니다. `config/core-adoption.json`에 고정된 Core 릴리스에서도 이 Mac 로컬·Obsidian 네이티브 경계는 바뀌지 않으며, 정적 `Sites` 위키의 운영 배포 대상인 비공개 tailnet 연결 별도 서버 컴퓨터와 분리됩니다. Obsidian을 꺼도 Mac의 온디맨드 서비스(LaunchAgent)로 동작하는 **Owner**가 켜져 있어야 요청이 처리되고 예약 작업도 돕니다([[architecture]], [[status]]).

## 하고 싶은 일 → 누를 것과 뒤에서 벌어지는 일

| 하고 싶은 일 | Obsidian에서 누를 것 | 누른 뒤 일어나는 일 (실행 경로 · 결과) | 자세히 |
|---|---|---|---|
| Owner 켜기·끄기 | 사이드바 하단 **전원 버튼** (명령: `Owner 시작` / `Owner 중지`) | 시작 시 LaunchAgent가 필요하면 로컬 Colima·Host Temporal을 먼저 켜고 health를 최대 약 180초 확인. 중지는 Owner만 종료. Work·문서 변경 없음 | [[c11]] |
| 빠진 속성 채우기·정돈 | **규격화 → 미리보기** | `StandardizationOfficer` Work가 diff 계산 후 대기(`awaiting_confirmation`). 필요 시 규칙 9만 System One(`gpt-6-luna`) 질의 | [[c2]] |
| 미리보기 반영·취소 | 인라인 미리보기 아래 **적용** / **취소** | `ActionWorkflow`가 대기 Work를 재개해 preimage 확인 후 노트 수정 또는 취소. 다른 탭/노트로 옮기면 자동 취소 | [[c2]], [[c11]] |
| 분류·제목·태그·연결 제안받기 | **정리 → 정리 요청** (폴더·다중 선택은 파일 메뉴) | Curation Team(`kos-curation-manager`, `scout`, `kos-classifier`, `kos-linker`)이 `WorkWorkflow` + 동적 Graph로 `01_AI_Review/Proposals/`에 제안 작성. 원본 불변 | [[c1]] |
| 제안 반영·거절 | 제안 노트에서 **적용** / **거절** (사이드바·Note Toolbar·명령) | Work 없이 Owner가 즉시 처리. 체크한 항목만 원본에 반영하고 제안 파일 삭제 | [[c6]] |
| 자동 규격화 되돌리기 | **더보기 → 되돌리기** (명령: `자동 변경 되돌리기`) | Work 없이 Owner가 즉시 직전 규격화 결과와 일치할 때만 복원. 그사이 고쳤다면 거절 | [[c6]] |
| 아이디어 발전·질문·프로젝트 회고 | **강화** → **발전** / **묻기** / **돌아보기** → 요청 버튼 | Thinking Team(`kos-thinking-manager`, `retriever`, `kos-connector`, `kos-challenger`, `kos-synthesizer`)이 `WorkWorkflow` + 동적 Graph로 `01_AI_Review/Reports/`에 보고서 생성 | [[c4]] |
| 관련 노트·의미로 찾기 | **찾기** → **관련 노트** / **의미 검색** → 검색 버튼 | Work 없이 Owner가 즉시 검색 응답. `의미 검색`은 로컬 Ollama로 질의 임베딩, `관련 노트`는 설정 시 System One 거르기 | [[c3]] |
| 말로 자유롭게 시키기 | **더보기 → 자유 요청** 입력 → **요청** | System One(`gpt-6-luna`)이 명령 밖 요청을 먼저 거른 뒤 `kos-director`(`gpt-6.1-sol`)가 표준 명령 1개로 번역해 파생 요청 실행 | [[c11]] |
| 오늘 데일리·할 일 인계 | `T10_Daily.md` 생성 또는 매일 07:00 자동 실행 | `DailyOfficer` Work가 이전 날 열린 `[ ]`/`[/]`를 오늘 노트로 옮기고 원본만 `[>]`로 표시. `#task`는 Discord 알림 | [[c12]] |
| 작업 이력·예약·불명 관리 | **더보기 → 관리 콘솔** (또는 CLI) | `http://127.0.0.1:8765/` 로컬 콘솔 열기. 작업 취소·예약 일시정지·불명 확인 기록 수행 | [[c11]], [[c7]] |

## 1. Obsidian에서 쓰기

### 1.1 사이드바 설치와 기본 조작

`thin-client/`의 `main.js`, `manifest.json`, `styles.css`를 Vault 설정 폴더 안의 `plugins/knowledgeos-thin-client/`에 함께 두고 플러그인을 다시 불러옵니다(기존 `data.json`이 있다면 그대로 둡니다). 플러그인 설정에는 **Owner 주소**(기본 `http://127.0.0.1:8765`)와 **Owner launchd 라벨**(기본 `com.agentfabric.knowledgeos.owner`)만 있습니다.

리본의 KnowledgeOS 아이콘이나 명령 팔레트 **KnowledgeOS: 사이드바 열기**를 누르면 오른쪽 탭 하나가 열립니다. 다시 열어도 탭은 하나만 재사용됩니다.

- **맨 위 대상 노트**: 마지막으로 열어 둔 Markdown 노트가 표시됩니다. 사이드바 안을 클릭해도 이 대상이 유지되며, 다른 노트로 이동하면 바뀌고, 대상 노트를 삭제하면 비워집니다. 열린 노트가 없을 때는 노트 전용 버튼들이 비활성화되고 **묻기**, **의미 검색**, **자유 요청**만 쓸 수 있습니다([[SUR-8]]).
- **이동 버튼(`규격화 · 정리 · 강화 · 찾기`)**: 누르면 그 아래 **인라인 기능 영역**만 전환될 뿐 아무 요청도 보내지 않습니다. 질문·날짜·검색어·자유 요청 입력창과 결과 링크, 규격화 diff와 적용·취소 버튼도 모두 사이드바 안에서 처리되며 팝업 메뉴나 모달을 띄우지 않습니다. 입력 중이던 글은 메모리에만 남아 다른 기능으로 잠깐 옮겼다가 돌아와도 이어서 쓸 수 있습니다([[SUR-9]]).
- **제안 전용 막대**: 현재 대상 노트의 frontmatter가 `type: proposal`일 때만 기능 영역 아래에 **적용 · 거절** 버튼이 나타납니다.
- **더보기(`…`)와 전원 버튼**: **더보기**는 인라인 자유 요청 입력란·**되돌리기**·**관리 콘솔**을 엽니다. **전원 버튼**은 관찰된 연결 상태(`연결됨` / `연결 끊김`)에 따라 Owner 중지 또는 시작을 부르며, 사이드바를 여는 것만으로는 Owner가 켜지거나 꺼지지 않습니다.
- **명령 팔레트·문맥 메뉴·Note Toolbar**: 여러 파일 선택이나 폴더 단위 작업은 파일 메뉴에서 부릅니다. 명령 팔레트나 문맥 메뉴에서 부르면 작은 입력 창·미리보기 창·결과 목록 모달이 뜨지만, Owner로 보내는 요청과 확인 규칙은 사이드바와 똑같습니다.

> [!note] 함께 쓰는 Obsidian 기본·커뮤니티 플러그인
> 새 노트를 처음부터 규격에 맞게 만들 때는 **QuickAdd**·**Templater**(`99_System/Templates/`)·**Daily Notes**를, 키워드 검색은 **Obsidian 기본 검색**을, 검토 대기·포착함·프로젝트 목록은 **Bases**(`99_System/Bases/`)를 씁니다. 제안 노트의 상·하단 버튼은 **Note Toolbar**가, 할 일·홈 대시보드는 **Tasks**·**Homepage**·**Breadcrumbs**가 맡으며, Git 이력은 **Obsidian Git**으로 봅니다. KnowledgeOS는 `git` 명령을 실행하지 않습니다.

테마·CSS 스니펫·커뮤니티 플러그인은 기기마다 자유롭게 설치·삭제·업데이트하고 설정합니다. 위 목록은 연동 예시이지 허용 목록이 아닙니다. 외형과 플러그인 설정은 사용자 소유이므로 KnowledgeOS가 관리하거나, 유지보수 과정에서 요청하지 않은 설정을 프리셋으로 되돌리지 않습니다. 플러그인을 끄면 그 화면 기능은 사라질 수 있지만 Vault와 나머지 KnowledgeOS 기능의 사용 자격이 없어지지는 않습니다.

### 1.2 버튼을 누른 뒤 공통으로 일어나는 일

문서 처리 명령을 제출하면 Thin Client는 **첨부 노트의 본문은 빼고** 경로와 현재 파일의 SHA-256 해시를 보냅니다. 폼에 입력한 질문·기간·자유 요청 문장은 함께 전송합니다. Owner가 State에 영수증을 먼저 기록하고 요청 ID를 돌려주면, 사이드바는 `진행 N`을 띄우고 영수증을 주기적으로 조회합니다. 연결이 끊겨도 원래 요청 ID로 결과부터 확인하므로 같은 작업을 섣불리 두 번 보내지 않습니다([[REV-4]]). 기능 탭 이동과 Owner 전원 조작은 이 문서 실행 요청과 다릅니다.

### 1.3 기능별 조작과 클릭 후 흐름

#### 규격화 (`규격화 → 미리보기`)

1. 노트를 열고 **규격화 → 미리보기**를 누릅니다(폴더나 여러 파일은 파일 메뉴의 **규격화 미리보기**).
2. Owner가 정적 `StandardizationOfficer` Work(`WorkWorkflow`)를 돌려 빠진 `id`·`type`·`created`·`status`·`ai_policy`, 본문 끝 잘못 놓인 `tags:` 이동, 그리고 폴더로 알 수 없는 `type`·잘못된 `status`·`confidence`·`capture_kind`(규칙 9, 설정 시 System One 질의)를 계산합니다. 이 단계에서는 파일을 고치지 않고 Work를 확인 대기(`awaiting_confirmation`)로 멈춰 둡니다.
3. 사이드바 안에 바뀔 diff와 System One 선택 결과(예: `System One: status → seed (93%)`)가 표시됩니다. 바뀔 것이 없으면 `"바꿀 내용이 없습니다"`를 알리고 끝납니다.
4. **적용**을 누르면 `ActionWorkflow`가 실행되어 방금 본 preimage 해시와 현재 파일이 여전히 같을 때만 노트를 고칩니다. 미리보기 사이에 노트를 고쳤다면 쓰지 않고 다시 미리보기를 띄우라고 알립니다([[STD-3]]). **취소**를 누르거나 확정 전에 다른 기능·노트로 옮기면 해당 미리보기 ID가 자동으로 취소되고 아무것도 쓰이지 않습니다([[STD-8]], [[SUR-9]]).

- **제외·주의**: 기존 `ai_policy`·`sensitivity`, 이미 유효한 `type`, 제목 같은 자유 값은 바꾸지 않으며 데일리 노트에는 `status`를 넣지 않습니다. 빠진 `ai_policy`의 기본값 채우기와 잘못 놓인 `tags:` 이동은 예외적으로 정해진 규칙입니다. `deny`·충돌·깨진 YAML·중복 ID 노트는 건너뜁니다. 자동 규격화는 최근 10분 안에 편집한 노트를 기다리지만([[STD-4]]), 수동 미리보기는 방금 저장한 노트도 처리합니다.
- **되돌리기·대량 실행·템플릿**: 잘못 바뀐 규격화는 **더보기 → 되돌리기**로 복원합니다(그사이 직접 고쳤다면 거절, [[REV-3]]). 많은 노트는 CLI `knowledgeos standardize PATH --dry-run` / `--apply`를 쓰고, 새 노트를 처음부터 규격에 맞게 만들 때는 QuickAdd·Templater(`99_System/Templates/`)를 씁니다([[STD-7]]). 상세 규칙은 [[c2]]를 보세요.

#### 정리 요청 (`정리 → 정리 요청`)

1. 분류·제목·태그·관련 링크·폴더 이동 제안을 받고 싶은 노트를 열고 **정리 → 정리 요청**을 누릅니다(폴더·다중 선택은 한 번에 최대 10개). `type: daily`, `ai_policy: deny`, 충돌 표시, 중복 ID 노트는 거절됩니다([[ORG-8]]).
2. 요청이 접수되면 Temporal `WorkWorkflow`가 시작되고 `kos-curation-manager` Profile(`gpt-6.1-sol`)이 대상에 맞춰 팀원 순서를 동적으로 짭니다. 정적 `scout`이 대상과 후보·태그 어휘를 모은 뒤 `kos-classifier`(`gpt-6.1-terra`)와 필요 시 `kos-linker`(`gpt-6.1-terra`)가 인계물(handoff)을 만들고, 정적 검사와 `kos-eval`(`gpt-6.1-sol`) 평가를 통과하면 Owner가 `01_AI_Review/Proposals/`에 제안 노트 하나를 만듭니다. 부족하면 예산 안에서 후속 구간을 한 번 더 돕니다([[c1]]).
3. **원본 노트는 전혀 바뀌지 않습니다**([[ORG-1]]). 사이드바 하단에 생성된 제안 노트 링크가 뜨며, 같은 대상에 이미 열린 제안이 있으면 중복 생성하지 않고 덮어쓰기 규칙에 따라 갱신합니다(사용자가 직접 고친 제안은 건드리지 않음). 매일 06:00에는 미처리 포착과 종류 없는 `approve` 노트를 최대 10개씩 자동으로 정리합니다.

#### 제안 검토 (`적용` · `거절`)

1. `01_AI_Review/Proposals/`의 제안 노트를 열면 사이드바 아래에 **적용 · 거절** 막대가 나타납니다(Note Toolbar의 제안 전용 도구 모음과 명령 팔레트에도 같은 버튼이 있습니다).
2. 제안 안의 체크리스트에서 반영하기 싫은 항목의 체크를 해제합니다. 해제한 항목은 건너뛰고 체크된 변경만 반영됩니다([[ORG-4]]).
3. **적용** 또는 **거절**을 누르면 Work나 Temporal을 새로 열지 않고 Owner가 접수 단계에서 즉시 처리합니다. 적용 시에는 대상 노트의 SHA-256 해시가 제안을 만들 때와 같은지 확인한 뒤 변경(또는 폴더 이동)을 쓰고 제안 파일을 삭제합니다([[REV-1]]). 그사이 대상 노트를 수정했다면 원본은 그대로 두고 제안을 `stale`(낡음, 7일 뒤 자동 정리)로 표시하며 다시 정리 요청하도록 안내합니다([[REV-2]]). 거절 시에는 결정을 기록하고 제안 파일만 지웁니다. 상세는 [[c6]]을 보세요.

#### 강화 (`강화 → 발전 / 묻기 / 돌아보기`)

| 모드 | 언제 고르는가 | 입력할 것 | 만들어지는 보고서(`01_AI_Review/Reports/`) |
|---|---|---|---|
| **발전** (`develop`) | 지금 연 아이디어·지식·질문 노트를 깊게 풀고 싶을 때 | 현재 노트 (버튼 한 번) | 내 말로 본 핵심, 이미 쓴 관련 생각, 연결과 긴장, 빈틈·열린 질문, 다음 걸음 |
| **묻기** (`ask`) | Vault 전체를 상대로 질문을 던지고 답을 모을 때 | 인라인 질문 입력 (노트 없어도 가능) | 답, 뒷받침하는 노트, 상충하는 노트, Vault가 다루지 않는 것 |
| **돌아보기** (`review`) | 프로젝트 노트의 일정 기간 진척을 회고할 때 | 프로젝트 노트 + 시작일·종료일(`YYYY-MM-DD`) | 움직인 것, 멈춘 것, 열린 결정, 다음 행동 |

모드 선택만으로는 요청하지 않습니다. 요청 버튼을 누르면 접수 검사 뒤 Thinking Team이 실행됩니다. `kos-thinking-manager`가 근거 수집과 연결·반론·보고서 역할의 순서를 고르고, 정적 검사와 `kos-eval` 평가를 통과한 보고서를 Owner가 씁니다. 단, 노트 없이 **묻기**를 했는데 일치하는 노트가 전혀 없으면 Team을 시작하지 않고 “Vault가 다루지 않음”으로 끝납니다. 보고서에는 **인용 / 추론 / 찾지 못함**이 구분되며, 읽은 입력의 정책을 물려받습니다. 생성 뒤에는 자유롭게 수정·이동할 수 있고, `type`을 바꾸기 전에는 역할의 근거로 다시 쓰지 않습니다. 역할별 Profile과 구간 구성은 [[c4]]에서 설명합니다.

#### 찾기 (`찾기 → 의미 검색 / 관련 노트`)

- **의미 검색**: 질문을 적고 **검색**을 누르면 Work나 영수증을 만들지 않고 Owner가 `POST /api/search`로 즉시 답합니다. Owner가 로컬 Ollama로 질문을 임베딩해 `<State>/semantic/`에서 가장 가까운 조각(제목·경로·발췌·줄 위치·점수)을 사이드바 링크로 띄우며, 누르면 그 노트의 해당 줄로 바로 열립니다. 색인이 아직 없거나 Ollama가 꺼져 있으면 `"unavailable"`이라고 알릴 뿐 키워드 검색으로 몰래 대체하지 않습니다([[SRC-3]]).
- **관련 노트**: **관련 노트 찾기**를 누르면 현재 노트의 링크·백링크·공통 태그·의미 이웃을 이유 표시와 함께 인라인 링크로 보여 줍니다. System One이 설정되어 있으면 의미 이웃 후보가 정말 관련 있는지 확률로 걸러 표시합니다([[SRC-9]]). `deny` 노트와 제안 노트는 어떤 검색에도 나오지 않습니다([[c3]]).

#### 자유 요청 (`더보기 → 자유 요청`)

정확히 어떤 명령을 눌러야 할지 애매할 때 문장으로 적고 **요청**을 누릅니다. Owner는 먼저 요청 문장만 System One(`gpt-6-luna`)에 보내 KnowledgeOS와 무관한 요청(`none_of_these`, 확신도 `0.7` 이상)을 즉시 거절하고([[SUR-10]]), 통과한 요청만 `kos-director`(`gpt-6.1-sol`)가 허용된 명령(`standardize.preview`, `organize`, `enhance`) 중 하나로 번역해 파생 요청을 실행합니다. 작업 관리나 제안 적용·거절로는 연결되지 않으며, 매핑할 수 없으면 Work를 만들지 않고 이유를 보여 줍니다([[c11]]).

#### 데일리 노트 (`T10_Daily.md` · 매일 07:00)

Obsidian에서 오늘 데일리 노트(`10_Journal/Daily/YYYY-MM-DD.md`)를 **메모 / 할 일 / 일정 / 하루 정리** 네 구역으로 씁니다. 이어갈 항목은 최상위 `- [ ]`나 `- [/]`로 적고, 아침 Discord 알림으로 받을 할 일에는 `#task`를 붙입니다. 매일 07:00에 Owner 안의 `DailyOfficer` Work가 이전 날짜의 열린 항목을 오늘 노트로 옮기고 원본 체크박스만 `[>]`로 바꾸며, `#task`가 있으면 할 일 이름만 추려 하루 한 번 알림을 보냅니다. `type: daily` 노트는 정리 제안 대상이 아닙니다([[c12]], [[ORG-8]]).

## 2. 브라우저 관리 콘솔과 CLI

### 브라우저 관리 콘솔

사이드바 **더보기 → 관리 콘솔**을 누르면 Owner가 loopback(`http://127.0.0.1:8765/`)에서 직접 서빙하는 로컬 콘솔이 열립니다. 조회만으로는 상태나 알림이 변하지 않으며, 문서 편집 기능은 없습니다.

- **볼 수 있는 것**: **작업** 목록과 상세(`WorkSpec`, `Graph 세그먼트`, `역할 호출`의 Profile·모델 경로·skill 해시, `독립 평가`, `CompletionAssessment`, `RemainingWork`, `TeamReview`), **예약** 실행 기록, **결과 불명**, **주의**(Bases로 보기 어려운 중복 ID·충돌·깨진 YAML·낡은 제안·실패 작업), **알림**, **Experience** outbox, **역할** 지도와 학습 기록, 현재 탭 **요청** 추적.
- **할 수 있는 것**: 실행 중 **작업 취소**, 예약 작업 **일시정지 · 재개**, **결과 불명 확인 기록**(`적용됨`/`적용 안 됨` — 과거 기록은 고쳐 쓰지 않고 관찰만 남김), `TeamReview` 개선 제안 **검토함 표시**. 모두 Thin Client와 같은 ExOps 접수 경로를 지납니다([[c11]]).

### CLI와 서비스 설치

운영자 유지보수·설치용 `knowledgeos` CLI는 `--config owner.json` 또는 `--endpoint URL`로 Owner에 붙습니다. `owner.json`에서 `vault`, `state`, `runtime`은 서로 겹치거나 포함되지 않게 따로 지정해야 합니다.

| 명령 | 언제 쓰는가 |
|---|---|
| `knowledgeos install service --config owner.json [--dry-run]` | `serve --start-host-temporal`을 실행하는 macOS LaunchAgent 등록(`RunAtLoad`·`KeepAlive` 꺼짐, 로그는 Runtime `logs/`). `--dry-run`은 plist와 `launchctl` 인자만 출력([[SUR-7]]) |
| `knowledgeos install profiles --config owner.json [--dry-run]` | `config/roles.json`·`roles/` 기준으로 9개 역할 Profile과 `kos-ops` 설치([[c9]]) |
| `knowledgeos serve --config owner.json [--start-host-temporal]` | Owner, Temporal Worker, 스케줄러, ExOps와 관리 콘솔 실행. 플래그를 주면 Owner 생성 전에 꺼진 loopback Host Temporal을 기동하고, Mac이 잠들었다 깬 뒤 첫 Work 직전마다 Docker VM 시계를 Mac에 맞춤. 플래그가 없으면 의존성을 켜지도 시계를 맞추지도 않음 |
| `knowledgeos health` / `vault-check` | Owner·의존성(`search_semantic`, `system_one` 등) 상태 확인 / 깨진 YAML·충돌·중복 ID 점검 |
| `knowledgeos index rebuild \| verify \| embed` | 키워드 색인 재구축, 의미 색인 준비 상태 점검, 남은 노트가 없을 때까지 `index.embed` 실행([[c3]]) |
| `knowledgeos standardize PATH --dry-run \| --apply` | 폴더 또는 노트 대량 규격화 계획 출력 및 적용([[SUR-5]]) |
| `knowledgeos job run standardize\|embed\|curate\|daily\|digest` | 예약 작업을 즉시 실행하고 자식 요청의 최종 영수증까지 함께 보고 |
| `knowledgeos reconcile UNKNOWN_ID --resolution applied\|not_applied --yes` | 결과 불명 항목의 실제 관찰 결과를 기록(재실행 아님) |
| `knowledgeos work export WORK_ID` | Work 기록 하나를 JSON으로 출력 |

## 3. 자동으로 도는 작업과 외부 서비스 한눈에 보기

- **예약 작업(Owner가 켜져 있는 동안만 실행)**: 매시 정각 `standardize`(규격화), 매시 30분 `embed`(의미 색인), 매일 06:00 `curate`(정리, 최대 10개), 매일 07:00 `daily`(데일리 인계·할 일 알림), 매일 08:00 `digest`(문서 관리 + 검토할 것이 있을 때만 Discord 요약). Owner가 꺼져 있었다면 다시 켠 뒤 시작 지연(기본 3분) 후 놓친 작업을 작업당 1번씩만 따라잡습니다. 일시정지된 작업은 건너뛰며, 실패 시 자동 재시도하지 않습니다. 자세한 동작은 [[c7]]을 보세요.
- **의미 검색과 로컬 Ollama**: Owner가 loopback HTTP(`http://127.0.0.1:11434`, 기본 모델 `qwen3-embedding:8b-q4_K_M`)로 직접 임베딩해 State `<State>/semantic/`에 저장합니다. 처음 설정할 때는 `knowledgeos index embed`로 전체를 채운 뒤 `index verify`로 확인하세요. 새로 쓰거나 고친 노트는 다음 `embed` 실행 전까지 검색에서 빠집니다([[c3]]).
- **System One (`gpt-6-luna`)**: Owner가 OpenAI Decisions API에 직접 보내는 선택형 판단 서비스입니다(규격화 규칙 9, `system_one` 팀원 도구, 관련 노트 거르기, 문서 관리 상태 제안, 자유 요청 사전 거름). `api_key_file`(Git·Vault 밖 `0600` 파일)이 없거나 실패해도 모든 기능은 System One 없이 동작하던 대로 이어집니다. `GET /api/health`의 `system_one`이 `ready`인지로 확인할 수 있습니다.
- **Hermes 모델 경로**: 현재 `config/roles.json`은 `classifier`·`linker`·`connector`에 `openai-codex/gpt-6.1-terra`, Director·Manager·EvalOfficer·`challenger`·`synthesizer`에 `openai-codex/gpt-6.1-sol`을 지정하며 추론 노력은 모두 `high`입니다. 한 모델 단계는 하나의 Temporal Activity 안에서 끝나야 하며 기본 시간 제한은 120초(실제 호스트 `owner.json`은 600초)입니다([[architecture]]).
- **Discord 알림 (`kos-ops`)**: 매일 07:00 할 일 알림(이름만), 매일 08:00 검토 요약(볼 것이 있을 때만), 즉시 알림(Vault 충돌과 해결 안 된 효과·액션 결과 불명만). Discord는 발송 전용이라 답장·반응으로 승인이나 명령을 받지 않습니다([[c8]]).
- **모바일**: KnowledgeOS Owner의 모바일 런타임은 없습니다. iPhone·iPad에서는 Obsidian과 기존 Working Copy Pro 흐름으로 문서를 동기화하고, Mac의 Owner가 켜져 있을 때만 기존 예약 작업이 받은 변경을 처리합니다. M1의 `KOS 캡처`·`KOS Pull`·`KOS Push` 세 Shortcut은 생성 소스([shortcuts_author.py](config/obsidian-mobile/automation/shortcuts_author.py))의 정적·참조 검증과 Apple Anyone 로컬 서명을 거쳐 Vault의 `99_System/Shortcuts/`에 로컬 배치한 상태입니다. 폰 툴바 설정은 push된 Vault commit `1d89494319`에서 관측되었습니다([[E_PHONE_TOOLBAR_RELOAD_CAUSE]]). 세 서명 단축어 파일의 원격 전달을 입증하는 기록은 없습니다([[E_THREE_SHORTCUT_DELIVERY]]). 실제 iPhone·Obsidian 모바일 동작은 확인하지 않았습니다([[status]]). M2 모바일 요청과 M3 GitHub Actions는 [[roadmap]]의 예약 후속입니다.

### 자유롭게 꾸미는 iPhone 설정

모바일 설정은 Vault의 `.obsidian-phone/`에 두고 MacBook이나 폰에서 자유롭게 바꿉니다. `config/obsidian-mobile/profile/`은 참조 프리셋이지 개인 설정을 맞춰야 하는 기준본이 아닙니다. 별도 업데이터나 자동 초기화는 없습니다. 폴더 전체가 기존 GitHub–Working Copy Pro 동기화 대상이며 공통 `.DS_Store`·임시 파일 제외만 유지하므로 workspace·캐시도 생성되면 동기화될 수 있습니다. Mac의 `.obsidian-mac/`과는 별개이므로 Mac에서 선택한 테마나 플러그인이 폰에 자동으로 적용되지는 않습니다.

기존 Mac 동기화로 변경을 GitHub에 올리고 iPhone Working Copy에서 pull한 뒤, iPhone Obsidian의 **Settings → Files and links → Override config folder**를 `.obsidian-phone`으로 지정하고 앱을 완전히 강제 종료한 뒤 다시 엽니다(설치된 Note Toolbar 1.25.23 `main.js`에는 `onExternalSettingsChange` 핸들러가 없어 Working Copy로 `.obsidian-phone/plugins/note-toolbar/data.json`을 pull해도 Obsidian이 열려 있거나 일시 중단 상태면 이전 설정을 메모리에 유지하므로, 앱을 완전히 강제 종료 후 재실행하거나 Note Toolbar를 껐다 켜야 갱신된 4개 항목 속성 아래 툴바가 표시됩니다). 기존 모바일 설정은 전환 전에 백업합니다. 로컬 파일 배치와 Git 추적 가능 여부는 원격 전송·iPhone 실제 적용과 다르며, 새 동기화 파이프라인이나 디렉터리 연결은 만들지 않습니다.

#### 폰에 채택한 Style Settings와 Notebook Navigator

두 플러그인은 모바일 실행을 지원하며(`isDesktopOnly: false`), **Style Settings**는 테마·플러그인·활성 스니펫의 CSS `@settings` 항목을 설정 UI로 보여 주고 **Notebook Navigator**는 폴더·태그·속성·노트 목록을 탐색합니다. 스타일 조정은 Obsidian 안에서 즉시 처리되고 KnowledgeOS Owner, Hermes Profile, Graph, Temporal은 사용하지 않습니다.

소유자 요청에 따라 폰 프로필(`.obsidian-phone`, `config/obsidian-mobile/profile`에 미러링, 대상 iPhone 17 402×874 pt)에는 Mac 설치본과 바이트 단위로 동일한 **Notebook Navigator 3.4.1**과 **Style Settings 1.0.9**를 새 다운로드 없이 고정해 활성화했습니다. 두 설정 폴더(`.obsidian-mac`·`.obsidian-phone`)는 계속 분리 유지되며, 필요할 때만 테마 설정을 Style Settings의 Export/Import로 선택적으로 맞출 수 있습니다(테마나 플러그인 자체를 옮기지는 않으며 다른 테마 간 옵션 호환을 가정하지 않음).

- **Notebook Navigator 폰 설정**: `data.json`은 26개 ID 전부에 `synced`를 선언한 `syncModes`를 포함하며(없으면 3.4.1이 프로필·툴바·행 높이 설정을 기기 로컬로 취급해 `data.json`에서 버리는 점을 실제 Obsidian 1.13.7 로드에서 확인), 저장 파일은 플러그인 자체 정규화 출력으로 자동 생성된 빈 `default` 프로필도 함께 보관하며 활성 프로필은 `iPhone`입니다. 탐색 시 열리며, 바로가기 `홈(Mobile.md)·Inbox·검토·일기·프로젝트·지식`, `99_System`·`80_Assets` 숨김, `type`/`status` 속성 탐색, 하위 폴더 표시, 최신순 정렬(Daily는 제목 내림차순), 2줄 미리보기(대표 이미지·외부 다운로드 끔), 하단 플로팅 툴바, `mobileScale` 1.1(행 높이 약 44pt), 캘린더 끔(Today는 Note Toolbar 유지), Navigator 홈 없음(Homepage 플러그인이 계속 `Mobile.md`를 엶)을 씁니다.
- **왼쪽 서랍 열기**: Navigator는 기본 파일 탐색기를 자동 대체하지 않는 독립 왼쪽 서랍 뷰입니다. 폰에서 명령 팔레트로 `Notebook Navigator: Open`을 한 번 실행하고 왼쪽 서랍에서 해당 탭을 선택한 채 두면 Obsidian이 기억합니다.
- **Style Settings 및 스니펫**: 폰 `data.json`은 Navigator 행 반경 8, 파일 반경 10, 선택 파일 테두리 1px을 지정합니다. 공유 대시보드 스니펫(`knowledgeos-home.css`/`dashboard.css`)에는 `KnowledgeOS Dashboard` 섹션(모바일 줄 높이, 기본 세로 간격 배율 0.8, 글자 크기, 44px 터치·행 크기, `ko-mobile-task-row-height`)이, `mobile-toolbar.css`에는 `KnowledgeOS Toolbars` 섹션(툴바 터치 크기 44px)이 있습니다. `Mobile.md`의 Task 목록은 소유자 선택으로 다른 목록보다 촘촘합니다. 참조 프리셋의 행 최소 높이 기본값은 **35px**(`ko-mobile-task-row-height`, 24~44px에서 조절)이고, 할 일 체크박스 터치 영역은 이 값을 따르되 28px 아래로 내려가지 않으며 나머지 대상은 44px 이상을 유지합니다. 처음 채택할 때는 28px로 줄여 행이 50px에서 28px가 되는 것을 측정했고([[E_PHONE_MOBILE_DENSITY]]), 이후 기본값을 35px로 올린 상태의 렌더와 행 간격은 측정하지 않았습니다([[E_MOBILE_PROFILE_32DE202_RENDER]]).

공식 문서의 구름 아이콘은 해당 Navigator 설정을 동기화 파일 `data.json`에 저장할지, 기기별 local storage에 저장할지 고릅니다. **Mac·폰의 서로 다른 프로필 사이를 연결하는 동기화 기능은 아닙니다.** 폰에서 바꾼 파일 설정은 기존 Working Copy commit·push 후 Mac pull로 같은 `.obsidian-phone` 경로에 돌아오며, Mac 활성 프로필은 그대로 남습니다. 양쪽에서 같은 파일을 동시에 수정하지 않는 편이 좋고, 전체 Mac 프로필을 폰 위에 덮어쓰지는 않습니다.

Notebook Navigator 채택 후에도 기존 QuickAdd·Today·Note Toolbar·Homepage 경로는 그대로 유지됩니다. 커뮤니티 플러그인은 KnowledgeOS의 `ai_policy`를 강제하지 않으므로 외부 이미지·썸네일 다운로드 등 네트워크 기능은 꺼 두었습니다. 현재 확인된 범위는 정적·설정 변경과 402×874 데스크톱 모바일 에뮬레이션 렌더링(`iPhone` 프로필·6개 바로가기·44pt 탐색 행 확인, [[E_PHONE_NAVIGATOR_LOAD]])까지이며, 실제 iPhone의 플러그인 로드·서랍 탭 선택·Style Settings 렌더링은 확인하지 않았습니다([[E_PHONE_NAVIGATOR_DEVICE]]). 참고 문서: [Style Settings](https://github.com/community-archive/obsidian-style-settings), [Navigator 설정·동기화](https://notebooknavigator.com/docs.html#5-synced-and-local-settings), [Navigator 테마 가이드](https://github.com/johansan/notebook-navigator/blob/main/docs/theming-guide.md).

#### 새 노트 만들기

속성 아래 툴바의 **새노트**는 QuickAdd 선택 목록을 엽니다. 템플릿(`T00`·`T11`·`T12`·`T20`·`T21`·`T22`·`T40`·`T41`)에는 `title:` 속성과 H1 제목이 없고 인라인 제목(= 파일명)이 유일하게 보이는 제목입니다. `T40`의 `claim`은 비어 있는 상태로 시작하며 `T00`의 `captured_from`은 플랫폼에 따라 `phone_quickadd` 또는 `mac_quickadd`입니다(`T10_Daily.md`는 변경 없음). 캡처 파일명에는 시각 숫자를 넣지 않고 생성 시각은 `created` 속성에 저장합니다. **아이디어·질문·지식·자료·프로젝트**는 제목 한 번만 물은 뒤 기존 Vault 템플릿을 렌더링합니다. 별칭은 빈 목록으로 시작하므로 모바일에서 YAML이나 별칭을 따로 입력할 필요가 없습니다. 프로젝트에는 허브 노트와 `Working/`·`Artifacts/` 폴더를 준비하고, 같은 이름의 기존 노트는 덮어쓰지 않습니다.

폰 **입력**은 `PrepareInputs`로 제목을 묻고 `T00_Capture` 템플릿으로 `00_Inbox/Captures/{{VALUE:title}}`을 만드는 템플릿 선택으로 코어 고유 노트 생성을 대체하며(폰에서는 코어 고유 노트 `zk-prefixer`를 끄고 `showInlineTitle`을 켬), Mac QuickAdd 캡처도 `YYYYMMDD-HHmmss` 접두사 없이 입력한 제목만 파일명으로 쓰고 충돌 시 번호를 증가시킵니다. 제목에 QuickAdd·Templater 실행 구문을 넣는 입력은 거부하며, 본문은 QuickAdd Capture를 거치지 않습니다.

**오늘 / Today**는 `T10_Daily.md`를 명시적으로 렌더링해 `10_Journal/Daily/YYYY-MM-DD.md`를 만들며, 이미 있으면 수정 없이 엽니다. Templater 새 파일 자동 실행은 폰과 Mac 모두 끄므로 Git으로 들어온 외부 문서가 자동으로 템플릿 코드로 실행되지 않습니다. Mac의 기존 Daily Note 버튼과 `Mod+Shift+E` 단축키는 폰과 같은 QuickAdd Today를 호출하고, Core Daily Notes 직접 생성은 Templater를 자동 실행하지 않습니다. Core Daily Notes를 직접 호출하는 외부 호출자는 이 전환 밖입니다. 모바일 코어 Daily Notes도 끄며, Tasks는 `#task`와 이월된 `[>]`의 `NON_TASK` 구분을 유지하고 시작 화면은 `Home.md`가 아닌 `Mobile.md`입니다.

#### 모바일 단축어: 목표와 현재 상태

M1의 세 단축어는 `KOS 캡처`, `KOS Pull`, `KOS Push`입니다. 별도 음성·Today 단축어는 두지 않습니다. `KOS 캡처`는 메모를 먼저 받고, 그다음 클립보드에서 native `detect.link`로 URL을 추출해 HTTP(S) 전체 줄만 남긴 뒤 실제 URL을 보여 주고 포함 여부를 묻습니다. URL은 필수가 아니며 명시적으로 확인한 경우에만 저장합니다. 캡처 호스트(`CaptureNote.js`)는 `KOS Capture` Macro의 `body`·`source_url`을 받아 `00_Inbox/Captures/` 아래에 첫 메모 줄(경로 안전 정규화, 40자 이하), 없으면 출처 URL 호스트명, 그것도 없으면 `캡처`를 파일명으로 노트를 만들고(충돌 시 ` 2`, ` 3`…를 붙여 절대 덮어쓰지 않음; 파일명에는 시각 숫자를 넣지 않고 `id` UUID와 `created`는 frontmatter에 유지) raw memo를 평가하지 않습니다. `KOS Pull`은 고정 `KnowledgeHub` 저장소에 native Pull만 실행하고 성공 시 Obsidian으로 돌아오며 Working Copy 열기·상태 리다이렉트는 없습니다. `KOS Push`는 native 수정 파일 조회 뒤 본문 없이 저장소 상대 경로(`pathInRepo`)를 보여 주고 한 번 확인을 받아 dated 기본 메시지(`Mobile sync yyyy-MM-dd HH:mm`)로 자동 commit한 뒤 Pull 없이 push하며, 새 수정 파일이 없을 때는 빈 커밋 없이 기존 로컬 커밋 푸시 여부만 한 번 확인합니다. staging UI·수동 메시지 입력은 없고 비동기 결과를 완료로 가장하지 않습니다. Shortcut이 잠시 foreground될 수 있고 zero-app-switch를 보장하지 않으며 Working Copy를 자동으로 열지 않습니다.

현재 세 단축어는 **로컬 서명 자산 준비 완료** 상태입니다. 확인한 것은 정적·참조 검증과 서명까지이며 **실제 iPhone 및 Obsidian 모바일 동작 검증은 미실행**입니다([[E_THREE_SHORTCUT_PHONE_RUNTIME]]). 소유자 비실행 reference로 Working Copy 메타데이터(`repo` 키·선택적 표시용 `image`를 제거한 `KnowledgeHub` AppEntity·`FileDetailsIntent`·`pathInRepo`)를 확보해 [shortcuts_author.py](config/obsidian-mobile/automation/shortcuts_author.py)에서 세 단축어를 모두 생성합니다(`Operations/KnowledgeOS`에서 `python3 config/obsidian-mobile/automation/shortcuts_author.py --repo-entity-ref <repo-entity.wflow> --wc-actions-ref <wc-actions.wflow> --out-dir <out-dir>`). `KOS Capture` host receiver와 공개 C2 계약, macOS 26.6.2 `WorkflowKit`/`ActionKit` 내장 동작 admission(캡처 25·Pull 2·Push 15개, 오류 0), 소유자 donor 템플릿 대조(Pull 1·Push 4개 Working Copy 동작, 오류 0, [[E_THREE_SHORTCUT_NATIVE_ADMISSION]]), Apple Anyone 로컬 서명 및 복호화 액션 그래프 일치([[E_THREE_SHORTCUT_SIGNING]])를 확인한 뒤 서명된 3개 파일(`KOS 캡처.shortcut`, `KOS Pull.shortcut`, `KOS Push.shortcut`)을 로컬 `Vaults/KnowledgeHub/99_System/Shortcuts/`에 배치했습니다([[E_THREE_SHORTCUT_LOCAL_ASSETS]]). 서명은 정의만 Apple에 전송하므로 단축어에 민감 정보를 넣지 않습니다. 폰 툴바 설정은 push된 Vault commit `1d89494319`에서 관측되었습니다([[E_PHONE_TOOLBAR_RELOAD_CAUSE]]). 세 서명 단축어 파일의 원격 전달을 입증하는 기록은 없습니다([[E_THREE_SHORTCUT_DELIVERY]]). 실제 폰 검증을 하려면 사용자가 기존 동기화 경로에서 3개 서명 `.shortcut`, `99_System/Scripts/QuickAdd/CaptureNote.js`, `.obsidian-phone/` 설정이 폰에 전달됐는지 확인하고 빠진 파일을 옮긴 다음 3개 단축어를 가져온 뒤(기존 `KOS 캡처` 등 이전 버전 교체), 캡처(메모/선택 URL/취소)·Pull·Push(신규/수정/삭제/변경 없음/기존 커밋 푸시, Working Copy UI 미전환)를 직접 확인해야 합니다. `GetFiles`/`Commit`의 신규·미추적·삭제 파일 포함 범위와 실제 기기 실행은 폰 검증 전까지 보장하지 않으며, 이전 다섯 흐름은 소유자가 실패를 보고한 뒤([[E_MOBILE_AUTOMATION_REWRITE_USER_FAIL]]) generator와 함께 퇴역해 live Vault에서 제거되었고 archive 사본만 남아 있습니다. 기존 7개 QuickAdd 원본, Obsidian Today, Mac Templater false, `.gitignore`, Owner 중지 정책, AppleScript note opener는 유지합니다. M2 모바일 요청과 M3 GitHub Actions는 예약 상태입니다.

캡처 노트의 계약과 STD-7 무변경은 `tests/test_mobile_capture.py::test_capture_note_contract_and_c2_std7`이 공개 C2 `standardize.preview`로 확인하는 항목입니다. 이 테스트는 Vault의 `CaptureNote.js`가 있어야 실행되며 없으면 건너뜁니다.

#### 노트에 맞춰 바뀌는 속성 아래 툴바

Mac(`.obsidian-mac`)과 폰(`.obsidian-phone` 및 참조 프로필) 모두 Note Toolbar를 속성 아래(`props`)에 둡니다. 노트에 새 속성을 추가하거나 내용을 바꾸지 않고 기존 `type`과 폴더/기본 매핑을 읽습니다. 폰 참조 프리셋은 `type`으로 맞는 툴바를 먼저 고르고, 그렇지 않으면 폴더로 고릅니다. `00_Inbox/`는 capture, `10_Journal/Daily/`는 daily, `20_Projects/`는 project, `40_Knowledge/`의 `Ideas/`·`Questions/`·`Notes/`·`Sources/`는 각각 idea·question·knowledge·source, `01_AI_Review/`는 Review이며 나머지는 `home`입니다. 이 매핑은 설정 파일에서 확인한 것이고([[E_MOBILE_PROFILE_32DE202_CONFIG]]), 실제 iPhone의 툴바 선택은 확인하지 않았습니다([[E_MOBILE_PROFILE_32DE202_PHONE]]).

- **Mac (`.obsidian-mac`, 7개 툴바, 최대 5개 항목)**: Home(`오늘 · 캡처 · 의미 검색 · 할 일 · 주간 점검`), Daily(`홈 · 캡처 · 새 노트 · 할 일 · 주간 점검`), Inbox(`정리 요청 · 규격화 · 강화: 발전 · 관련 노트 · 포착함`), Knowledge(`강화: 발전 · 관련 노트 · 의미 검색 · 백링크 · 지식 목록`), Project(`강화: 돌아보기 · 관련 노트 · 백링크 · 할 일 · 프로젝트 목록`), Review(`검토함 · 주간 점검 · 백링크 · 나가는 링크 · 홈`), Proposal(`적용 · 거절 · 나가는 링크 · 검토함 · 홈`).
- **폰 (`.obsidian-phone` 및 참조 프로필, 최대 4개 항목)**: `동기화` 드롭다운 메뉴와 숨겨진 Sync 툴바는 제거했고 `홈`은 `Mobile.md`, `찾기`는 코어 Quick Switcher를 엽니다. 이전 이름이 `Mobile`이던 툴바는 `home`으로 바꿔 `type: home` 노트(`Home.md`·`Mobile.md`)가 직접 연결되고(`*` 기본도 계속 사용) `"No matching toolbar: home"` 알림이 더 이상 뜨지 않습니다. `home` 툴바는 `오늘 · 새노트 · 받기 · 보내기`이며 `받기`·`보내기`는 고정 URI 버튼(`shortcuts://run-shortcut?name=KOS%20Pull`, `shortcuts://run-shortcut?name=KOS%20Push`)입니다.
  - **capture**: `홈 · 포착함 · 새노트 · 찾기`
  - **daily**: `홈 · 새노트 · 할일 · 찾기`
  - **idea**: `홈 · 질문 · 지식 · 찾기`
  - **question**: `홈 · 지식 · 자료 · 찾기`
  - **knowledge**: `홈 · 자료 · 새노트 · 찾기`
  - **source**: `홈 · 지식 · 새노트 · 찾기`
  - **project**: `홈 · 할일 · 새노트 · 찾기`
  - **Review**: `홈 · 검토함 · 오늘 · 찾기`

URI는 지정한 단축어를 오류를 가리는 `x-error` 콜백 없이 직접 실행합니다. 실행 중 iOS가 Shortcuts 앱을 잠시 전면으로 띄울 수 있고 `KOS Pull`·`KOS Push` 단축어는 끝에서 Obsidian을 다시 엽니다. 모바일용 AI 실행·제안 적용·거절·Owner 시작 버튼은 추가하지 않습니다. 툴바 설정 구성([[E_USABILITY_TOOLBAR_CONFIG]])과 Mac Obsidian의 속성 아래 렌더([[E_USABILITY_MAC_RENDER]])는 확인했지만 실제 iPhone 및 Obsidian 모바일 동작은 미검증이며([[E_USABILITY_PHONE_DEVICE]], [[E_DASHBOARDS_PHONE_DEVICE]]), 실제 기기에서는 앱을 완전히 강제 종료 후 다시 열거나 Note Toolbar를 껐다 켠 뒤 노트 종류별 전환, 제목 입력 취소, 기존 노트 보존과 Daily 렌더링을 확인합니다.

참조 프리셋의 `appearance.json`은 `mobile-toolbar`와 `knowledgeos-home`을 켭니다. `mobile-toolbar`는 `KnowledgeOS Toolbars` Style Settings 섹션(툴바 터치 크기 44px)을 포함해 최대 4개 항목의 속성 아래 툴바에서 실제 누르는 요소를 최소 **44×44px**로 늘리며, 라벨을 숨기거나 가로로 넘기지 않고 두 줄로 배치될 수 있습니다. `knowledgeos-home`은 Home/Mobile의 16px 본문, 범위형 44×44 동작, 노트 폭 기반 배치, Base view 카드·그룹 스타일과 `KnowledgeOS Dashboard` Style Settings 섹션(기본 세로 간격 배율 0.8, `ko-mobile-task-row-height` 기본 35px, 44px 터치·행 크기 포함)을 맡습니다. 사용자는 스니펫을 바꾸거나 끌 수 있으며 유지보수는 요청하지 않은 개인 외형을 바꾸지 않습니다.

이 구성은 소유자가 명시적으로 선택한 설정 유지보수입니다. KnowledgeOS Owner 런타임이 Git 명령을 실행하거나 `.obsidian*/`·기기 로컬 경로에 쓰는 기능을 추가하지 않으며, Apple 단축어 설치·모바일 요청 접수·제안 적용·원격 API도 추가하지 않습니다. 소스 범위는 [모바일 계약](OBSIDIAN_VAULT_BLUEPRINT.md#35-mobile), 검증·기기 적용 상태는 [[status]]에서 구분합니다.

### Home과 Mobile 대시보드

`Home.md`와 `Mobile.md`는 별도 앱이 아니라 Obsidian Reading View가 frontmatter와 Markdown checkbox를 읽어 그리는 작업 화면입니다. Home은 할 일·대기 제안·Inbox, 전체 폭 진행 프로젝트, 열린 질문·읽는 중인 자료, 30일 방치 아이디어의 일곱 구획을 유지합니다. Mobile은 `# Mobile` 제목과 인라인 제목을 숨긴 채 설명문 없이 할 일·Inbox·읽기 전용 AI 검토·진행 중 프로젝트·전체 목록 순서로 이어집니다. AI 검토는 원래 Queue 포함 규칙대로 제안과 report를 함께 보여 주며 적용·거절·Owner 시작 버튼은 두지 않습니다. `99_System/Dashboards/`의 `Tasks.md`·`Weekly_Review.md`도 인라인 제목·무설명 대시보드 원칙에 맞춰 `title:` frontmatter·`#` H1 제목·메타 설명·`Core-only fallback` 문구·안내 목록을 없앴으며, `Tasks.md`는 이월되지 않은 열린 할 일을 `기한 지남`·`오늘`(날짜 없는 데일리 할 일 포함)·`대기`·`예정 · 기타`로 나누고, `Weekly_Review.md`는 다섯 라이브 작업 구획(`Inbox`·`할 일`·`프로젝트`·`자료 · 지식`·`AI 검토`)과 전체 보기 직접 링크를 둡니다.

각 구획은 Obsidian native 기능으로 입력을 고르고 출력을 만듭니다. Tasks query는 완료 여부와 기한·데일리 범위로 고르고 due·priority로 정렬한 뒤 Home 6·Mobile 5로 제한하며 count·backlink·tag는 숨깁니다. Tasks 8.4는 "JavaScript in queries" 활성화를 기기별 local storage에 저장하므로, 이월 `>` 제외용 `filter by function`을 쓰는 `Home.md`·`Mobile.md`·`Tasks.md`·`Weekly_Review.md`의 Task 블록은 해당 설정이 꺼진 기기에서 오류가 표시되며 Tasks 설정에서 직접 켜야 합니다(KnowledgeOS가 바꾸지 않음). Bases의 기존 view 이름과 필터는 유지하되 상태 배지와 type별 색상 커버 수식을 추가했으며, 전체 페이지 view(`Knowledge#Knowledge`, `Ideas untouched 30 days`, `Open questions`, `Sources#Read`, `Inbox#Unprocessed`, status별 그룹화된 `Projects#By status`, `Review#Reports untouched 14 days`)는 카드 형식을, `Review#Queue`는 type별 그룹화를 사용하고 대시보드 임베드(`Home.md`·`Mobile.md`)는 작은 표(Home 3·아이디어 2·Mobile 5, 원래 Home Projects Now 5 유지)로 남습니다. 결과는 Obsidian이 직접 그리며 빈 결과를 예시 행으로 채우지 않습니다. 각 구획 제목의 링크는 full Base view나 dashboard를 열어 전체 목록으로 이어집니다.

제공 스타일 `knowledgeos-home`은 Vault의 `99_System/CSS/dashboard.css`, Mac 스니펫 `.obsidian-mac/snippets/knowledgeos-home.css`, 폰 스니펫 `.obsidian-phone/snippets/knowledgeos-home.css`, 참조 프리셋 `config/obsidian-mobile/profile/snippets/knowledgeos-home.css`에 놓입니다. 35px 기본값은 참조 프리셋에서 확인한 값이며([[E_MOBILE_PROFILE_32DE202_CONFIG]]), Vault의 세 사본이 이와 같은지는 확인하지 않았습니다([[E_MOBILE_PROFILE_32DE202_VAULT_CSS]]). Base view의 카드·그룹 스타일을 추가하며, Home/Mobile 레이아웃 규칙은 두 노트에만 한정합니다. `@container`는 앱 viewport가 아니라 실제 노트 폭을 따르므로 좁은 분할 창에서도 동작합니다. `mobile-toolbar`는 폰 속성 아래 툴바의 44×44px 동작을, `knowledgeos-home`은 대시보드 본문·범위형 동작과 카드·그룹 스타일을 맡습니다. 참조 프리셋은 두 스니펫을 켜지만, 사용자가 별도로 꾸민 사본이나 활성화 선택을 자동으로 되돌리지 않습니다. 새 업데이터·빌드·동기화 파이프라인은 없습니다.

이 화면들은 Obsidian 안에서만 읽고 씁니다. 새 `Tasks.md`·`Weekly_Review.md`는 Mac Obsidian Reading View에서([[E_DASHBOARDS_MAC_RENDER]]), Base view는 Mac Obsidian의 view 평가와 카드 렌더로([[E_USABILITY_BASES]], [[E_USABILITY_MAC_RENDER]]) 확인했습니다. 프로필 준비와 Mac 렌더링은 실제 iPhone 및 Obsidian 모바일 런타임·원격 전달과 별개입니다. 이 화면들은 Owner 시작·제공자 호출·Discord 전송·동기화를 새로 수행하지 않습니다.

## 4. 문제가 생겼을 때

| 증상 | 원인과 할 일 |
|---|---|
| 버튼을 눌러도 연결 안 됨 | Owner가 꺼져 있을 수 있습니다. 사이드바 하단 전원 버튼(**Owner 시작**)으로 켜고 `연결됨`이 될 때까지 기다립니다 |
| `"의미 검색을 사용할 수 없습니다 (unavailable)"` | 색인이 아직 없거나 모델 변경 직후, 또는 Ollama가 꺼진 상태입니다. `knowledgeos index verify`와 Ollama 상태를 확인한 뒤 `knowledgeos index embed`를 실행합니다 |
| 방금 저장한 노트가 의미 검색에 안 나옴 | 정상입니다. 매시 30분 `embed` 또는 `knowledgeos index embed` 뒤에 반영됩니다 |
| 제안 적용 시 `"적용 안 됨, 낡음"` | 제안을 만든 뒤 대상 노트가 바뀌었습니다. 원본은 그대로이고 제안은 `stale`로 표시되므로 다시 **정리 요청**을 보냅니다 |
| 되돌리기가 거절됨 | 마지막 규격화 뒤에 노트를 직접 수정했거나 이미 되돌렸습니다. Git 이력으로 복원합니다 |
| 정리·강화가 모델 불가 오류로 실패 | 해당 `kos-*` Profile이나 자격 증명이 없는 것입니다. 다른 모델로 몰래 바꾸지 않으므로 Profile과 인증을 점검합니다 |
| 콘솔에 결과 불명(`unknown`)이 뜸 | 타임아웃 등으로 결과를 관찰하지 못한 항목입니다. 다시 실행하지 말고 실제 파일 상태를 확인한 뒤 콘솔 **결과 불명** 탭이나 `knowledgeos reconcile`로 확인 기록을 남깁니다 |
| 데일리 노트 정리 요청이 거절됨 | 정상입니다. `type: daily`는 `approve`여도 AI 제안 대상이 아니며 데일리 인계(`daily`)만 동작합니다 |
| 노트가 규격화·정리에서 빠짐 | `ai_policy: deny`, 충돌 표시, 깨진 YAML, 중복 ID, `99_System/`·`01_AI_Review/` 경로는 건너뜁니다. 콘솔 **주의** 탭이나 `knowledgeos vault-check`로 확인하세요 |
| 자동 규격화가 방금 쓴 노트를 건너뜀 | 자동 `standardize`는 최근 10분 안에 편집한 노트를 건너뜁니다. 바로 고치려면 사이드바 **규격화 → 미리보기**를 쓰세요 |

## 참고 자료

- **실제 호스트·Obsidian 확인 범위와 남은 일**: [[status]], [[roadmap]]
- **소스·설정**: [Thin Client](thin-client/main.js), [CLI](src/knowledgeos/cli.py), [콘솔 화면](frontend/app.js), [역할·모델 설정](config/roles.json), [예약 작업 설정](config/jobs.json), [단축어 생성 소스](config/obsidian-mobile/automation/shortcuts_author.py), [CAPABILITIES](docs/CAPABILITIES.md), [USER_FEATURE_SPEC](USER_FEATURE_SPEC.md)
