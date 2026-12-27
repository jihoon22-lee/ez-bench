# 최신 벤치마크 결과 v1

`GET /api/v1/results/latest`, `ez-bench results latest`, 대시보드의 **실행 기록 → 최신 실측**은 같은 집계를 사용한다. API와 CLI는 조회 시점에 SQLite를 읽기 전용으로 열고 한 트랜잭션에서 집계한다. 카탈로그·모델·실행 파일·트레이스는 탐색하지 않는다. 완료된 결과 변경 번호를 기준으로 서버에서 캐시한다. 진행 이벤트는 캐시를 유지하고, CLI 등 다른 프로세스에서 완료·재시도·삭제한 경우에도 다음 조회에 반영한다. 변경 번호가 없는 예전 DB에서는 캐시를 건너뛴다.

## 필터

`provider_id`, `harness`, `model`, `thinking`, `profile`, `benchmark_id`를 선택적으로 지정한다. CLI 옵션은 밑줄을 하이픈으로 바꾼다. 하네스는 `opencode`, `pi`, `omp` 중 하나이고 프로필은 `stock`(기본) 또는 `user`다. 추론 강도를 생략하거나 빈 문자열로 보내면 네이티브 기본값만 조회하며 응답에는 `null`로 표시한다. 나머지는 지정한 필드와 정확히 일치해야 한다. 공백, 한글, 슬래시, 더하기 기호, 해시를 보존하도록 쿼리를 URL 인코딩한다.

```bash
ez-bench results latest --provider-id lab-pi --harness pi --model 'lab/테스트 모델/A' --thinking high --profile stock
curl -G http://127.0.0.1:8785/api/v1/results/latest \
  --data-urlencode 'provider_id=lab-pi' --data-urlencode 'harness=pi' \
  --data-urlencode 'model=lab/테스트 모델/A' --data-urlencode 'thinking=high' --data-urlencode 'profile=stock'
```

## 최신 기록 선택

- 완료된 Harbor 원본 중 계측 v2 기록만 사용한다. 모의 실행, 취소·실패한 실행, 재분석본, 실패 재평가용 실행(`diagnostic_of`), 이전 Daemon 실행, 조건을 확인할 수 없는 기록은 제외한다. 연결 타깃은 실행 시점의 Provider ID를 쓰며 독립 타깃의 `provider_id`는 `null`이다.
- Provider, 하네스, 모델, 추론 강도, 프로필, 등록 버전, 벤치마크, 데이터셋 버전마다 종료 시각과 실행 ID 내림차순으로 한 건을 고른다. 등록 버전이 없으면 관측한 실행 버전 목록으로 구분한다. 동일 실행에 같은 조합이 여러 번 있다면 타깃 ID 오름차순으로 하나만 고른다. 서로 다른 타깃의 표본은 합치지 않는다. 다중 모델 타깃 ID는 분해하지 않고 트라이얼의 ID·모델·하네스를 스냅샷과 대조한다.
- DB에서 그룹의 조건과 실행 버전을 먼저 읽고 선택한 그룹의 트라이얼만 집계한다. Diff와 최종 출력은 제외한다. 이전 v2에는 저장된 채점 로그 끝부분과 경고로 [B1 진단](architecture.md#트라이얼-진단-b1)을 계산하며 원본에는 쓰지 않는다.
- 평가 표본이 없으면 통과율과 Wilson 구간이 `null`인 최신 기록을 유지한다. 해결당 토큰과 오류율의 분모가 없을 때도 `null`이다. 계측된 0은 숫자 0으로 유지한다. `complete_trials`는 평가 표본, 프록시와 하네스 완전 건수는 인프라 오류를 포함한 종료 표본을 기준으로 한다. 효율 지표는 실행의 엄격 계측 설정을 따른다.
- 실행 버전은 알려진 하네스 접두사와 v를 제거해 정규화한다. 유효한 실행 버전이 여럿이거나 등록 값과 다르면 `mismatch`가 우선한다. 미관측·미확인 값(`0.0.0` 포함)이 있으면 `unknown`, 모두 일치하면 `match`다.

## 응답

결과가 없으면 HTTP 200과 `{"api_version":1,"results":[]}`를 반환한다. 아래는 합성 예시다. 모든 키가 존재하고 비율은 0~1이다. 추가 키는 무시할 수 있다.

```json
{
  "api_version": 1,
  "results": [{
    "run_id": "run-0123456789",
    "finished_at": "2026-12-23T02:00:00+00:00",
    "provider_id": "lab-pi",
    "harness": "pi",
    "model": "lab/테스트 모델/A",
    "thinking": "high",
    "profile": "stock",
    "benchmark_id": "ez-sanity",
    "dataset_version": "1.0",
    "task_count": 3,
    "repeats": 1,
    "pin_single_model": true,
    "timeout_policy": "task_default",
    "strict_metering": true,
    "provider_version": "1.10.0",
    "harness_versions": ["0.0.0"],
    "version_status": "unknown",
    "passed_trials": 2,
    "evaluated_trials": 3,
    "infra_error_trials": 0,
    "pass_rate": 0.6667,
    "wilson_low": 0.2077,
    "wilson_high": 0.9385,
    "avg_ttft_ms": 625.5,
    "avg_tokens_per_sec": 16.8,
    "tokens_per_solved": 1450,
    "avg_duration_sec": 42.7,
    "tool_error_rate": 0.02,
    "edit_error_rate": 0,
    "complete_trials": 3,
    "proxy_complete_trials": 3,
    "harness_complete_trials": 3,
    "termination_counts": {"completed": 3},
    "warnings": ["small_sample", "version_unknown"]
  }]
}
```

`warnings`에는 `version_unknown`, `version_mismatch`, `verifier_invalid`, `build_failed`, `compile_error`, `nonzero_exit`, `input_required`, `partial_metering`, `partial_harness`, `small_sample`(서로 다른 과제 5개 미만)만 사용한다. `termination_counts`의 키는 `completed`, `agent_timeout`, `nonzero_exit`, `cancelled`, `runtime_error`, `configuration_error`, `unknown`이다. 임의의 오류 메시지, 실행 이름, 설정 경로, 옵션과 로그는 반환하지 않는다. 이 인터페이스가 포함된 서버도 [기존 배포 지침](deployment.md)의 접근 범위를 따른다.
