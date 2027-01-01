# ProductForge

ProductForge는 아이디어를 승인된 명세로 다듬고, 그 명세를 검증된 소프트웨어로 옮기는 AgentFabric Operation이다. AgentFabric의 다른 Operation이나 외부 프로그램을 대상으로 삼을 수 있다. 사용자는 Herdr App에서 `blacksmith`와 대화하며 작업을 진행한다. 여러 Operation을 지휘하는 에이전트도 같은 대화로 일을 맡길 수 있지만, 개요 승인과 PR 병합은 사용자만 한다([누가 요청할 수 있나](SPEC.md#who-may-ask)).

- **처음 시작하거나 다시 접속하려면:** [`blacksmith` 설정과 접속 안내](.agents/skills/blacksmith-profile/SKILL.md#4-start-or-enter-owner)
- **어떻게 동작하는지 보려면:** [동작 명세](SPEC.md), [실행기 설정](config/executors.json), [역할별 모델 선택](config/role-bindings.json), [팀 구성](config/registry.json)
- **명세를 작성하거나 검증하려면:** [Outline·Cycle 실행 절차](.agents/skills/productforge-spec/SKILL.md). 승인된 범위에서 기능 간 수정은 한 Work 안에서 이어지며, 사용자 판단이 필요하면 멈춘다.
- **승인된 명세를 구현하려면:** [BUILD 실행·결과 수집 절차](.agents/skills/productforge-build/SKILL.md)
- **개발하거나 운영하려면:** [작업 지침과 문서 지도](AGENTS.md), [런타임 운영 절차](.agents/skills/productforge-runtime/SKILL.md), [명세 저장소 Git 절차](.agents/skills/spec-git/SKILL.md)
- **Experience 전송을 알아보려면:** [비공개 메일박스 운영 안내](docs/experience-mailbox.md). 검증된 일부 BUILD 결과만 보내며, 기존 Work 시작·수집 명령에서 전송을 시도한다. 별도 예약 실행은 없으며, 운영자 승인 전에는 활성화하지 않는다.
- **지금 어디까지 확인됐는지 보려면:** [진행 상태와 검증 근거](PROJECT_STATE.md)
