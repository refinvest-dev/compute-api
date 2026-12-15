---
name: verify-change
description: compute-api 변경을 마무리하거나 커밋·PR 전에 AGENTS.md 12절 완료 전 검증(ruff·pyright·pytest·결정론/cross-calendar 회귀·PostgreSQL 통합)과 계약 동기화·문서 링크 검사를 실행하고 통과·실패·미실행을 구분해 보고한다.
---

# 변경 검증

AGENTS.md 12절 "완료 전 검증"의 실행 절차다. 도구 설정 정본은 `pyproject.toml`이다.

## 1. 범위 확인

```sh
git status --short
git diff --stat origin/main...HEAD
```

`PR_BODY.md`는 stage하지 않는다.

## 2. Python 검사

```sh
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest -q                      # 변경 범위로 좁힐 때는 대상 test 파일 지정
```

- Temporal/Execution 변경은 결정론 및 cross-calendar regression test를 반드시 포함한다(AGENTS.md 12절).
- `tests/integration/test_postgres_*.py`는 `REFINVEST_TEST_DATABASE_URL`이 integration 전용 DB일 때만 실행된다.
  없으면 skip되므로 "미실행(DB 없음)"으로 보고한다. 사용자 데이터 DB를 지정하지 않는다.

## 3. 계약·교차 저장소

Core↔Compute 호출이나 OpenAPI snapshot에 영향이 있으면 PowerShell에서
`..\..\integration\scripts\verify-contract-sync.ps1`을 구현 전후로 실행한다(AGENTS.md 13절).

## 4. 문서 링크

```sh
python -B scripts/check-doc-links.py --changed   # 전체 검사는 인수 없이 실행
```

## 5. 보고

명령마다 통과·실패(핵심 출력)·미실행(이유)을 구분한다. 실행하지 않은 검사를 통과로 쓰지 않으며
fixture·격리 테스트 결과를 운영 수용으로 표현하지 않는다.
