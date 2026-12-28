# Analytics 결과 V2와 정확한 분수의 자릿수

2026-12-26. 정본은 Context ADR-107의
[결과 크기 정책](../../../context/docs/trading-review/analysis/TRADING_REVIEW_ANALYSIS_RESULT_SIZE_POLICY.md)과
[Result V2](../../../context/docs/trading-review/compute-protocol/TRADING_ANALYTICS_RESULT_INTEGRITY.md#result-v2-adr-107)다.
이 문서는 Compute의 구현 위치와 검증 근거만 기록한다.

## 1. 결과 V2

Analytics Job은 `TRADING_ANALYTICS_RESULT_SCHEMA_V2`와 `TRADING_ANALYTICS_RESULT_HASH_V2`만 받는다.
V1 또는 섞인 쌍의 생성 요청은 거절하며 두 버전을 함께 지원하지 않는다. 입력 hash 규격과 지표 정의
버전은 그대로다. 코드가 바뀌므로 배포 artifact의 `implementationDigest`는 새 값이다.

| 바뀐 점 | 구현 |
|---|---|
| 손실 종료 후 30분이 지난 진입은 그 손실의 후보가 아니다 | `trading_review/analytics/engine.py` `_build_reentry` |
| pair의 이전 거래 목록을 `baselineGroups`에 한 번만 적고, pair는 그룹 ID와 앞에서부터의 개수를 가진다 | `application/analytics_result.py` `_baseline_groups` |
| 두 버전 이름 | `contracts/analytics/identity.py`, `api/schemas/trading_analytics_jobs.py` |

- 30분이 지난 진입은 `ENTRY_AFTER_WINDOW` 이유의 `SELECTION_BOUNDARY` membership으로 남는다.
  후보에 딸렸던 `RELATION_CANDIDATE` membership과 후보용 `openedAt` scalar는 함께 없어진다.
  지표 값과 상태는 바뀌지 않는다.
- 그룹의 `episodeIds`는 ID 순서가 아니라 Engine의 baseline 순서
  `(closedAt, openedAt, instrumentId, episodeId)`다. 한 pair의 목록이 그룹 목록의 앞부분이 아니면
  잘못된 결과를 만들지 않고 `RESULT_INTEGRITY_FAILURE`로 끝낸다.

이미 만들어진 V1 결과를 V2로 바꾸거나 다시 계산하지 않는다. 배포 시점에 남아 있는 V1 Job의 처리는
배포 절차에서 정한다. 이 변경은 Job을 옮기지 않는다.

## 2. 정확한 분수의 자릿수

분포의 `mean`은 비율의 정확한 분수다. 비율의 분모가 서로 다르면 통분한 자릿수가 pair 수에 따라
늘어난다. Python은 4,300자리를 넘는 정수와 문자열 사이의 `int`/`str` 변환을 거부하므로, pair가 대략
800~2,600개를 넘는 정상 입력이 `ValueError`로 끝나고 Job은 재시도할 수 없는
`ENGINE_INVARIANT_VIOLATION`이 됐다.

`ExactRational`이 `Decimal`을 거쳐 정수를 쓰고 읽는다. `Decimal` 생성과 문자열 변환은 정확하며
decimal context의 정밀도에 영향받지 않는다. 값을 반올림하거나 근사하지 않는다. 프로세스 전체의
제한(`sys.set_int_max_str_digits`)은 외부 입력을 읽을 때의 보호이므로 풀지 않았다.
4,300자리 이하의 결과 문자열은 이전과 같다.

## 3. 검증

- Context 고정 vector `result-integrity-v2.json`의 metric·section·evidence·result hash를 다시 계산해 비교한다.
- 별도 확인으로 vector의 합성 입력을 이 Engine과 projection으로 계산했고 vector 파일 전체와 byte가 같았다.
- 같은 합성 입력의 V1 결과와 비교해, 위 표와 후보에 딸린 membership·scalar 외에는 차이가 없었다.
- 비율 1,500개의 분포가 4,300자리를 넘고 직접 계산한 분수와 같은지, 입력 순서와 무관한지 검사한다.
- 고친 코드로 pair 1,499개(가장 긴 정수 4,755자리, 결과 23.1 MB)의 Engine·projection·hash·직렬화가
  제한값 4,300을 그대로 둔 채 끝났다. 고치기 전 코드는 같은 입력에서 `ValueError`로 끝났다.
- Trading Review Go Worker의 실제 연결 테스트(중단 후 재시도, 삭제, ACK)와 거래 200건의
  수신·검증·발행이 통과했다. 합성 거래이며 운영 E2E가 아니다.

Determinism impact: 같은 입력의 결과 bytes와 hash가 V2로 바뀐다. V2 안에서는 결정론을 유지한다.
Point-in-Time impact: none.
