---
paths:
  - "src/**/*.py"
  - "tests/**/*.py"
  - "migrations/**"
---

# Compute 코드를 다룰 때

규칙 본문은 AGENTS.md와 아래 문서에 있다. 여기에 규칙을 복제하지 않는다.

- 계산 원칙(Determinism·Point-in-Time·No Silent Correction·Explicit Primary Signal Asset): AGENTS.md 3~9절
- 의존 방향·패키지 경계: `docs/ARCHITECTURE.md`, `docs/ARCHITECTURE_DEPENDENCIES.md`
- 의미론 변경: `docs/DOMAIN.md`와 관련 `docs/ADR-*.md`. 스펙 공백이 결과를 바꾸면 코드보다 ADR 초안을 먼저 제안한다.
- 커밋·PR 분할: AGENTS.md 11절
- 편집 후 `/verify-change`(ruff·pyright·대상 pytest, Temporal/Execution 변경은 결정론·cross-calendar 회귀 포함)
