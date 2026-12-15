# Claude Code 진입점

@AGENTS.md

## Claude Code 전용 보충

위 `AGENTS.md`가 Codex와 공유하는 단일 정본이다. 규칙·읽기 순서·계산 원칙은 `AGENTS.md`·`docs/`에만 쓰고
이 파일이나 `.claude/`에 복제하지 않는다. 이 파일은 Claude Code의 도구 차이만 다룬다. 프로젝트 사실·결정은
Codex가 읽지 못하는 auto memory가 아니라 저장소 문서에 기록한다.

### 문서 탐색

- 작업 절차는 `docs/WORKFLOW.md`, 구조는 `docs/ARCHITECTURE.md`, 의미론은 `docs/DOMAIN.md`, 계약은 `openapi/compute-api.yaml`.
  계산 의미론 변경은 `docs/ADR-*.md`와 `../../context/docs/DECISIONS.md`의 관련 ADR을 확인한다.
- `docs/TRADING_NORMALIZATION_IDENTITY.md`·`openapi/`·`tests/fixtures/trading_review/normalization_identity/`는 context snapshot이다
  (`README-CONTEXT.md`). 여기서 수정하지 않는다.
- 여러 ADR·baseline 기록을 대조하는 넓은 탐색은 Explore subagent에 맡기고 결론과 근거 경로만 받는다.
- `PR_BODY.md`는 로컬 PR 작성 보조 파일이다. stage·commit하지 않는다(AGENTS.md 11절).

### 실행

- Python 도구는 `uv`로 실행한다: `uv run ruff check .`, `uv run pyright`, `uv run pytest`.
- PostgreSQL 통합 테스트는 `REFINVEST_TEST_DATABASE_URL`이 integration 전용 DB일 때만 실행된다.

### 공용 절차(skill)

`.agents/skills/<name>/SKILL.md`가 Codex와 공유하는 절차 정본이고 `.claude/skills/<name>/`은 같은 이름의 얇은 진입점이다.

- `/verify-change`: ruff·pyright·pytest·결정론 회귀와 문서 링크 검사를 실행하고 통과/실패/미실행을 구분해 보고한다.
- `/project-status`: 최근 merge와 아키텍처·runtime 기록으로 Compute 진행 상황과 잔여 gate를 요약한다.

### Windows 셸

- 문서는 BOM 없는 UTF-8이다. Windows PowerShell 5.1의 `Get-Content`/`Set-Content` 기본값은 한국어를 깨뜨린다.
  읽기·검색은 Read/Grep 도구나 Bash를 쓰고, PowerShell로 쓰면 `-Encoding utf8`을 명시한다.
- 작업 트리는 CRLF, index는 LF다(`core.autocrlf=true`). 줄끝만 바뀐 diff를 만들지 않는다.
