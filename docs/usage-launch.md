# 조합별 실사용 통계와 실행 설정

## 조회 흐름

대시보드 **실사용 통계 → 조합별** 또는 CLI로 선택한 기간의 사용량을 조회한다. 이 화면은 [조합별 최신 실측](results-v1.md)의 로컬 집계를 함께 표시한다. 아래는 합성 ID로 만든 예시다.

```bash
ez-bench ez-code usage --by provider_model --days 30
ez-bench ez-code usage --by provider_model --provider-id lab-pi --model-id 'lab/테스트 모델/A+#' --thinking high --profile stock --benchmark-id ez-sanity
```

`GET /api/ez-code/usage`는 `by`, `days` 또는 `from`·`to`, `tz`를 받는다. 조합의 `provider_id`와 `model_id`는 둘 다 지정하거나 둘 다 생략한다. 이 필터는 Daemon의 `providerId`, `modelId`에 대응한다. `thinking`·`profile`·`benchmark_id`는 로컬 벤치에만 적용한다. 기본값은 네이티브 추론 강도와 순정 프로필이다. 모델과 강도 문자열은 분해하지 않는다.

- 실사용 열은 기간 합계, 시간 계측 표본과 실시간 턴, 첫 토큰 시간, 생성 속도를 표시한다. 실측 생성 속도가 없으면 추정값에 표시를 붙인다.
- 벤치 열은 일치하는 원본 실행의 날짜·조건·평가 표본·통과율·효율 지표·경고를 표시한다. 사용 기간의 총 토큰과 과제 해결당 토큰은 단위가 다르다. 미측정은 — 로 표시한다.
- 한 번의 조합 조회에서 실사용 집계를 한 번 받고 최신 결과도 한 묶음으로 조회한다. 같은 모델이라도 Provider ID가 다른 표본은 합치지 않는다. 현재 Provider의 하네스가 확인되면 해당 하네스만 표시한다. 사라진 Provider의 벤치는 원래 ID와 모델을 유지한다.

## 읽기 전용 Daemon 규격

`GET /api/providers/catalog`를 먼저 호출하고 HTTP 404 또는 405일 때만 `GET /api/state`를 사용한다. 다른 오류에서는 정적 등록과 독립 타깃을 유지한다. 연결 상태와 기능 목록을 확인한 뒤 `usage-provider-model-v1`이 있을 때만 조합별 조회를 제공한다. 구형 서비스에서는 Provider별·모델별 조회를 사용한다.

```json
{
  "features": ["provider-catalog-v1", "usage-provider-model-v1", "usage-ledger", "usage-performance-v1"],
  "providers": [{
    "id": "lab-pi", "name": "Lab Pi", "protocol": "pi-rpc", "version": "1.10.0",
    "management": "external", "executable": "/opt/example/pi", "profile": "/profiles/lab-pi",
    "nativeConfig": "models.json", "env": {"PI_CODING_AGENT_DIR": "/profiles/lab-pi"},
    "allowEnv": ["LAB_API_KEY"], "models": ["lab/테스트 모델/A"],
    "defaultModel": "lab/테스트 모델/A", "variants": {"lab/테스트 모델/A": ["low", "high"]},
    "catalogState": "ready", "lifecycle": "running", "distribution": {"verified": true}
  }]
}
```

`GET /api/usage/summary?by=provider_model`의 `breakdowns.provider_model`과 `buckets[].groups`에서 같은 형식의 행을 읽는다. 날짜·시간대와 일 단위 버킷을 유지한다.

```json
{
  "key": "[\"lab-pi\",\"lab/테스트 모델/A\"]",
  "label": "Lab Pi · lab/테스트 모델/A",
  "providerId": "lab-pi", "modelId": "lab/테스트 모델/A",
  "sessions": 1, "turns": 2, "input": 70, "output": 30, "total": 100,
  "performance": {"timedTurns": 2, "liveTurns": 2, "avgTtftMs": 700, "genTokPerSec": 12.5}
}
```

`key`는 불투명 값이다. Provider와 모델은 별도 필드로 식별한다. `modelId=""`인 행은 알 수 없는 모델로 표시하고 사용량에 포함하되 실행 링크나 점수를 붙이지 않는다. 응답에는 선택한 집계·허용한 지표·수집 범위만 남긴다. 세션 내용, 프로젝트, 다른 집계 차원과 인증 값은 전달하지 않는다. 최상위 `groups`의 `benchmarks`에는 결과 v1 행을, `launch`에는 이동 가능 여부와 조건을 넣는다.

## 과거 Provider 수동 매핑

**실사용 통계 → 과거 Provider 수동 매핑**에서 이전 ID를 입력하고 현재 타깃을 직접 선택한다. CLI에서도 추가·조회·해제할 수 있다.

```bash
ez-bench ez-code mappings add previous-pi ezcode:lab-pi
ez-bench ez-code mappings list
ez-bench ez-code mappings remove previous-pi
```

로컬 API `GET /api/ez-code/mappings`, `POST /api/ez-code/mappings`(본문 `{"provider_id":"previous-pi","target_id":"ezcode:lab-pi"}`), `DELETE /api/ez-code/mappings?provider_id=previous-pi`는 ez-bench 설정 디렉터리의 `provider-mappings.json`만 관리한다. 변경 시 기존 연결을 먼저 해제한다. Daemon과 실행 이력에는 쓰지 않는다.

- 과거 ID와 표시 이름은 그대로 둔다. 매핑은 현재 타깃에 같은 모델이 있고 강도를 지원할 때만 실행 설정 링크에 사용한다. 타깃이 사라졌거나 모델이 다르면 실행 설정 링크를 제공하지 않는다.
- 이전 Provider가 다시 나타나면 원래 ID가 우선한다. 이때도 사용량과 벤치 결과를 매핑 대상에 합산하지 않는다.

## 링크

`#/new?target=ezcode%3Alab-pi&model=lab%2F%ED%85%8C%EC%8A%A4%ED%8A%B8+%EB%AA%A8%EB%8D%B8%2FA&thinking=high`처럼 URLSearchParams로 인코딩한다. 기본 강도는 생략한다. 결과 링크는 `#/runs/{run_id}`다. 프로필이나 실행 명령을 외부 링크로 전달하지 않는다.

카탈로그가 도착한 뒤 타깃·모델·추론 강도를 대조한다. 미등록·중복·불일치·연결 불가·잘못된 인코딩은 오류로 표시한다. 독립 타깃의 사용자 직접 입력은 기존대로 가능하다. 해시 변경은 새 설정을 다시 검증한다. 실행은 자동으로 시작하지 않으며 순정 프로필과 실모델 실행 확인 단계를 유지한다.
