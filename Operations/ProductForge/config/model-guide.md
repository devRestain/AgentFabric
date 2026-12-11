# ProductForge 모델 가이드

소유자가 가진 모델 이미지입니다. 작업 특성과, 각 실행기가 어떤 특성의 작업에
맞는지만 적습니다.

## Traits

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

## 모델별 메모

표로 담기 어려운 인상, 겪어 본 강점과 약점, 피하고 싶은 상황을 적습니다.

### antigravity:hydrogen:high

### antigravity:neon:medium / xhigh

### pi:gpt-6.2-sol:high / xhigh

### claude:sonnet-5.5:high / xhigh
