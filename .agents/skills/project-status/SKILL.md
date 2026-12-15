---
name: project-status
description: compute-api의 최근 merge와 아키텍처 감사·runtime·baseline 기록으로 Compute 진행 상황(구현·검증·운영 gate)을 요약하고 문서 drift를 찾는다. 진행 상황 질문이나 다음 작업 범위를 고르기 전에 사용한다.
---

# 진행 상황 파악

## 1. git 증거

```sh
git fetch -q origin
git log origin/main --merges --date=short --format='%ad %s' -25
git status --short
```

## 2. 기록

- `README.md`: 문서 진입점
- `docs/ARCHITECTURE_FINAL_AUDIT.md`·`docs/ARCHITECTURE_REFACTORING_PLAN.md`: 구조 개선 완료 범위·남은 gate
- `docs/TRADING_ANALYTICS_RUNTIME.md`·`docs/TRADING_REVIEW_JOB_RUNTIME.md`: Trading Review runtime
- `docs/*_BASELINE*.md`·`docs/BENCHMARKING.md`: 측정 증적
- 제품 채택 여부는 `../../context/AGENTS.md`의 정책 색인으로 확인한다.

## 3. 보고 형식

| 영역 | 구현 | 검증(테스트·baseline) | 통합 E2E | 운영 gate | 근거 |
|---|---|---|---|---|---|

계산 정확성 근거(고정 vector·회귀)와 성능 측정을 구분한다. 범위 확대는 사용자가 정한다.
