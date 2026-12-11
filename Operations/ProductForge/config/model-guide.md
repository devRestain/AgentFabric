# ProductForge 모델 가이드

소유자가 가진 모델 이미지를 적어 둔 문서입니다. build Manager는 이 문서를 근거로
작업마다 실행기를 고르고, 코드는 아래 두 표로 그 선택을 검증합니다.

- **허용 범위는 `config/registry.json`과 `config/executors.json`이 정합니다.**
  이 문서는 그 안에서 "어느 것이 어떤 일에 맞는가"만 설명합니다. 등록부의 후보
  실행기와 아래 Executors 표의 행은 정확히 일치해야 합니다.
- 사용량 판단(Claude 5시간 여유분 5%, Codex·Antigravity는 막지 않음)은 이 문서가
  아니라 사용량 도구가 합니다. 같은 점수라면 비용이 낮은 쪽을 고릅니다.
- 고정 역할(build Manager, 통합자, 평가자)은 Manager가 고르지 않지만, 이미지를 한곳에
  모으기 위해 함께 적습니다.

## Traits

작업 하나를 설명하는 특성입니다. Manager(나중에는 System One)가 작업마다 해당하는
특성을 판정합니다.

| trait | meaning |
|---|---|
| small-edit | 파일 한두 개 안의 작고 경계가 분명한 변경 |
| ordinary-feature | 명세가 충분한 보통 규모의 기능 구현이나 수정 |
| design-judgment | 명세에 없는 설계 판단(구조, 데이터 모델, 경계)이 필요함 |
| cross-cutting | 여러 모듈이나 공개 인터페이스에 걸친 변경 |
| risky-change | 데이터 손실, 보안, 동시성, 마이그레이션처럼 틀리면 비싼 변경 |
| test-heavy | 테스트 설계와 작성이 작업의 큰 부분 |
| docs-text | 문서, 설정, 문구 중심이고 로직 변경이 거의 없음 |
| review-light | 검토 대상이 작고 기준 대조가 주된 일 |
| review-deep | 검토에 설계·위험 판단이 필요하거나 diff가 큼 |

## Executors

| executor | good_for | avoid_for | cost | note |
|---|---|---|---|---|
| antigravity:hydrogen:high | small-edit, docs-text | design-judgment, cross-cutting, risky-change | low | 빠르고 가벼움. 범위가 분명할 때만 |
| antigravity:neon:medium | ordinary-feature, docs-text, test-heavy | risky-change | low | 보통 작업의 기본 선택 |
| pi:gpt-6.2-sol:high | ordinary-feature, test-heavy, small-edit | - | medium | 정확한 코드 수정과 테스트에 강함 |
| antigravity:neon:xhigh | design-judgment, cross-cutting | small-edit | low | 넓은 맥락과 설계가 필요한 큰 작업 |
| pi:gpt-6.2-sol:xhigh | risky-change, cross-cutting, design-judgment | small-edit, docs-text | medium | 틀리면 비싼 변경, 정밀한 추론 |
| claude:sonnet-5.5:high | review-light | review-deep | high | 작업 검토의 기본 |
| claude:sonnet-5.5:xhigh | review-deep | review-light | high | 크거나 위험한 diff 검토 |

## 고정 역할

- **build Manager**: `pi:gpt-6.2-sol:high`. 작업 분해와 배정을 데이터로 냅니다.
- **통합자**: `pi:gpt-6.2-sol:high`. 병합 충돌만 해소합니다.
- **평가자(EvalOfficer)**: `claude:opus-5.5:high`. 그래프 밖에서 기준을 판정합니다.
  그래프 작업의 실행기와 겹치지 않아야 합니다.

## 모델별 메모 (소유자가 채울 부분)

각 모델에 대한 인상, 실제로 겪은 강점과 약점, 피하고 싶은 상황을 자유롭게 적어 주세요.
Manager가 표만으로 정하기 어려울 때 참고합니다.

### antigravity:hydrogen:high

### antigravity:neon:medium / xhigh

### pi:gpt-6.2-sol:high / xhigh

### claude:sonnet-5.5:high / xhigh

### claude:opus-5.5:high
