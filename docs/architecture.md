# 아키텍처 (Architecture)

## 1. 설계 원칙

1. **실제 하네스 바이너리 충실도 (Offline Host ELF Mount)**: Harbor 기본 어댑터는 컨테이너 실행마다 공개 인터넷에서 CLI를 설치하려 해 폐쇄망에서 실패하고 로컬 버전과 어긋납니다. `ez-bench`의 `EzBenchOfflineAgent`([harbor_agent.py](../src/ez_bench/adapters/harbor_agent.py))는 호스트의 단일 ELF 바이너리(`opencode`·`pi`·`omp`, 모두 `GLIBC_2.17` 확인)를 컨테이너 `/opt/ez-bench/bin/`으로 오프라인 주입합니다.
2. **하네스 공정성 통제**:
   - `stock` 모드: 사용자 스킬·확장·플러그인·MCP·컨텍스트 파일을 배제하고 모델·인증 정의 파일만 `/tmp/ez-bench-profile`에 최소 스테이징합니다(`opencode.json`은 `plugin`/`mcp`/`instructions` 키 제거, `pi`는 `--no-extensions --no-mcp --no-skills --no-context-files`, `omp`는 `--no-extensions`).
   - `pin_single_model=true`(기본): `omp`가 내부적으로 보조 모델(`smol`·`slow`·`plan`)이나 judge/spotlight로 다른 모델을 호출하지 못하도록 `--smol <model> --slow <model> --plan <model> --offline --no-prewalk --no-judge --no-spotlight`를 강제합니다.
   - `user` 모드: 호스트 프로필을 컨테이너 내부 임시 디렉터리로 복사해 실사용 체감 성능을 측정하며 호스트 원본 파일은 절대 수정하지 않습니다.
3. **데이터·비밀값 격리**: SQLite WAL DB(`ez-bench.sqlite3`), 마스킹된 JSONL 트레이스, Harbor 트라이얼 로그, 데이터셋 캐시는 모두 소스 저장소 밖(`~/.local/share/ez-bench` 또는 `EZ_BENCH_DATA_DIR`)에 저장합니다.

## 2. 호스트 투명 계측·인증 브리지 프록시 (`proxy.py`)

일반 실행은 Docker에 `host.docker.internal:host-gateway`를 주입합니다. 폐쇄망 실행은 별도의 Unix 소켓과 루프백으로 프록시에 연결합니다. 명시된 `base_url` 또는 선택한 네이티브 Provider의 URL을 해석할 수 있고 `use_metering_proxy=true`이면 트라이얼별 임시 경로를 등록해 다음을 3개 하네스 동일 기준으로 측정합니다.

- **TTFT (`ttft_ms`)**: 업스트림 요청 전송부터 첫 생성 SSE 이벤트까지의 시간. 역할 전용 이벤트와 keepalive는 제외하며 JSON 응답은 전체 시간만 기록한다.
- **생성 속도 (`tokens_per_sec`)**: 첫 생성 이벤트 이후 측정한 스트리밍 구간 대비 해당 구간의 출력 토큰 수.
- **하네스 세금 (`system_prompt_bytes`)**: 매 요청 JSON의 `system`/`developer` 메시지·`instructions`·`tools` 스키마 바이트 합계.
- **토큰 및 HTTP 신뢰성**: OpenAI Chat/Responses·Anthropic Messages JSON 및 SSE 스트림에서 `input`/`output`/`cached` 토큰과 429·5xx·재시도 횟수를 수집합니다.
- **사내 CA·프록시 승계**: 호스트의 `SSL_CERT_FILE`·`REQUESTS_CA_BUNDLE`·`NODE_EXTRA_CA_CERTS`·시스템 CA 번들과 `HTTP(S)_PROXY`를 자동 감지해 `ssl.create_default_context(cafile=...)` 및 컨테이너 환경에 전달합니다.

프록시를 거치지 않는 네이티브 직접 통신 시에는 각 하네스의 JSONL 스트림 파서(`parse_harness_jsonl`)로 자동 폴백해 턴·툴콜·편집 오류·토큰을 수집합니다.

## 3. 자동 실패 분류기 (`failure_classifier.py`)

인프라 장애와 모델 실력 실패가 뒤섞이지 않도록 인프라 우선 규칙으로 분류합니다.

| 분류 코드 | 구분 | 트리거 조건 | `retry --infra-only` 대상 |
|---|---|---|---|
| `infra_auth` | 인프라 | 401/403, API 키 오류, OAuth/SSO 만료, TLS/CA 검증 실패 | 예 |
| `infra_rate_limit` | 인프라 | HTTP 429, rate limit / quota exceeded | 예 |
| `infra_upstream` | 인프라 | 채점기 미실행 상태의 HTTP 5xx / overloaded | 예 |
| `infra_proxy` | 인프라 | 프록시/DNS/연결 거부 오류 | 예 |
| `infra_container` | 인프라 | Docker·이미지·GLIBC·환경 설정 실패 | 예 |
| `infra_verifier` | 인프라 | 채점 환경 오류 또는 무효한 채점 결과 | 예 |
| `infra_unknown` | 인프라 | 채점 결과와 종료 증거가 없음 | 예 |
| `model_runtime_error` | 모델/하네스 | 다른 오류 분류에 해당하지 않는 하네스 실행 오류 | 아니오 |
| `model_timeout` | 모델/하네스 | 유효한 통과와 인프라 장애가 없고 에이전트 시간 한도 초과 | 아니오 |
| `model_loop` | 모델/하네스 | `max_turns` 관측 기준 도달 후 채점 미실행 | 아니오 |
| `model_edit_error` | 모델/하네스 | 편집 호출 실패율 ≥ 40% 또는 패치 적용 오류 | 아니오 |
| `model_tool_error` | 모델/하네스 | 전체 툴 호출 오류율 ≥ 50% | 아니오 |
| `model_test_fail` | 모델/하네스 | 채점기 정상 실행 후 테스트 불통과 | 아니오 |

## 4. 통계 엔진 (`stats.py`)

평가 통과율 계산 시 `infra_*` 트라이얼은 분모에서 분리해 별도 카운트로 노출합니다.

- 통과율은 채점 대상 트라이얼 중 통과 비율이다. Wilson 95% 구간은 트라이얼이 독립이라고 가정한 요약이며 같은 과제의 반복 관측 사이 상관을 보정하지 않는다.
- `mean_at_k`는 과제별 평균 통과율의 산술평균이다. `pass_at_1`은 각 과제에서 1회 추출한 성공 확률의 추정치를 평균한다. 반복 수가 다른 과제에 같은 가중치를 주며, `task_std`는 과제 평균의 표본 표준편차다.
- 짝비교는 공통 과제의 반복 평균 차이(A−B)를 계산한다. 과제 단위로 고정 시드 42에서 2,000번 복원추출한다. 같은 차이를 갖는 과제는 다항분포의 조건부 이항 추출을 사용한다. 과제가 하나면 구간을 생략한다.
- 양쪽 모두 한 번씩 평가한 경우에만 불일치 쌍(A만 통과, B만 통과)에 정확한 양측 McNemar 검정을 적용한다. 여러 쌍에 대한 검정 보정은 적용하지 않는다.
- 계측 누락은 API에서 `null`로 표현한다. TTFT와 속도는 관측된 각 트라이얼의 값을 평균한다. 하네스 세금은 트라이얼별 생성 요청당 평균 바이트를 다시 평균한다. 1 KB는 1,024바이트다. 도구·편집 오류율은 해당 오류 합계를 호출 합계로 나눈 값이다. 호출이 없으면 비율을 계산하지 않는다.
- `tokens_per_solved`는 효율 비교 대상 트라이얼의 전체 토큰을 그중 통과한 건수로 나눈 값이다. 실패한 과제의 토큰도 포함한다. 사용량이 빠진 트라이얼이 있거나 통과한 과제가 없으면 표시하지 않는다. 가격 정보를 확인하지 못한 비용도 미계측으로 처리한다.

## 5. 계측 규격 v2와 이전 실행

`metrics_version=2`의 `turns`는 시작한 단계, `completed_turns`는 완료한 단계, `usage_samples`는 사용량이 확인된 응답 수다. OpenCode의 step 이벤트와 Pi·OMP의 turn 이벤트를 기준으로 센다. 동일한 응답의 usage를 중복 합산하지 않는다. 입력은 비캐시 부분, 캐시 읽기·쓰기는 별도이며 출력은 추론을 포함한다. 전체 토큰은 비캐시 입력 + 캐시 읽기 + 캐시 쓰기 + 출력이다. 하네스별 과금 단가는 포함하지 않는다.

Harbor가 채점한 결과와 에이전트 종료 사유는 서로 독립적이다. 예를 들어 타임아웃이라도 그 전에 작성한 답안이 채점을 통과하면 통과로 기록한다. 채점기 자체가 준비되지 않았으면 `infra_verifier`로 분리한다. 임시 Harbor 실행 공간에서 동기화한 뒤 마스킹한 결과, 채점 요약, Diff와 정규화한 트레이스만 시도별로 저장한다.

종료한 이전 버전의 실행은 `ez-bench reanalyze RUN_ID` 또는 `POST /api/runs/{id}/reanalyze`로 다시 집계한다. 새 모델 호출이 없는 읽기 전용 분석본이며 원본은 유지된다. `GET /api/runs/{id}/trials/{trial_id}/trace`의 `attempt`, `offset`, `limit`으로 개별 시도의 전체 타임라인을 읽는다.

### 트라이얼 진단 (B1)

신규 시도와 명시적 재분석 사본에만 선택 필드 `diagnostics`를 저장한다. 계측 규격은 v2를 유지한다. 조회할 때 이전 기록을 보정하거나 DB와 로그를 다시 쓰지 않는다. v1 재분석은 기존 Harbor 로그 복구 절차를 따른다. v2 재분석은 저장된 시도별 판정·계측·과제 제한을 복사하고 정규화된 트레이스를 다시 마스킹해 별도 파일로 쓴다. 원본에서 사라진 로그나 시도는 추정하지 않는다. 분석본을 다시 분석하거나 재시도할 수 없다.

- `score`는 채점이 유효할 때만 숫자다. 기존 `metrics.reward`의 기본값 0과 구별한다. `RewardFileNotFoundError`는 `verifier_error`이며 채점은 무효, 실패 분류는 `infra_verifier`다. 이 예외만으로 에이전트의 종료 사유를 알 수 없어 `agent_termination`은 `unknown`이다. 호환용 `termination_reason`은 Harbor 예외를 그대로 보존한다.
- 채점 stdout과 stderr 순으로 파일·행 번호와 오류 메시지가 있는 C/C++ 컴파일 진단을 찾는다. ANSI 색상 제거와 비밀값 마스킹 후 첫 진단 500자를 `first_diagnostic`에, 끝부분은 각각 16,000자와 4,000자까지 `verifier_output`에 보관한다. 64 KiB를 넘는 단일 행은 전체를 생략한다. `submission_issue=compile_error`는 로그에서 발견한 증거다. 빌드 실패 문구만 남으면 `build_failed=true`로 기록하고 원인 미상으로 표시한다. 경고 코드에는 이때만 `build_failed`를 쓰며, 구체적인 진단이 있으면 `compile_error`를 쓴다. HTML에는 원문·경로 대신 코드와 행·열만 남긴다.
- 채점 통과와 `nonzero_exit`·`input_required` 경고가 공존할 수 있다. `provider_version`은 실행 시점의 등록 값, `harness_version`은 실행 파일의 보고 값이다. 둘 중 하나라도 미확인(예: `0.0.0`)이면 `version_status=unknown`이다.
- `finished_trials`는 통과·실패·인프라 오류의 마지막 시도 수다. 취소·건너뜀·진행 중·대기 중은 제외한다. `proxy_complete_trials`와 `harness_complete_trials`의 분모는 모두 이 종료 건수다. 진단 없는 과거 기록이 섞이면 두 값은 `null`이다. 프록시는 생성 요청별 TTFT와 프록시 사용량, 속도, 모델 고정을 확인한다. 하네스는 시작한 턴이 모두 끝났는지, 이벤트가 깨지거나 실행 오류가 있었는지 확인한다. 채점 파일 누락만으로 하네스 기록이 불완전해지지 않는다. 모의 실행의 지표는 시뮬레이션이다.
- 기존 `complete_trials`와 통과율의 분모는 인프라 오류를 제외한 `evaluated_trials`다. 엄격 계측의 효율 비교는 기존의 종합 계측 조건을 그대로 사용한다. 진단 필드와 경고는 점수, 실패 분류, 재시도 정책에 관여하지 않는다.

### 실행 계획과 어댑터 기록

v0.3.0부터 Harbor 실행의 생성 시점 계획과 각 시도의 `adapter_snapshot`을 분리한다. [허용된 기본 옵션과 시도별 대조](adapter-evidence.md)는 실행 파일 지문과 별개로 확인한다. 재개 시 과거 계획을 새 값으로 바꾸지 않는다. 완전한 프록시 사용량이 있으면 하네스의 상위 이벤트나 위임 도구가 돌려준 사용량을 더하지 않는다. 두 표본 수는 별도 진단 값이다.

## 6. ez-code와의 독립적 연계

`EZ_BENCH_EZ_CODE=off`를 설정하면 인스턴스 루트 탐색과 URL 해석을 생략한다. 연결 타깃을 로컬 바이너리로 대체하지 않으며 이전 연결 실행의 재시도와 재개도 차단한다. 독립 목록은 `GET /api/targets?independent=true` 또는 `ez-bench targets list --independent`로 조회한다. 웹 실행 설정은 연동 응답이 지연돼도 로컬 선택지를 먼저 제공한다. 독립 타깃만 지정하면 미리보기와 생성 시 연동 설정을 조회하지 않는다. [최신 실측 v1](results-v1.md)은 연동 여부와 무관하게 로컬 이력에서만 계산한다.

- 로컬 `daemon.sock` 또는 명시한 `EZ_CODE_DAEMON_URL`을 통해 `GET /api/providers/catalog`를 먼저 요청한다. 404·405에만 `GET /api/state`를 사용하고 사용량은 `GET /api/usage/summary`에서 조회한다. 상태 응답에서 Provider 필드와 지원 기능만 추출한다. 세션·프로젝트·워크스페이스 정보는 저장하거나 클라이언트에 반환하지 않는다.
- `/api/ez-code/status`, `/api/ez-code/providers`, `/api/ez-code/usage?by=provider&days=7`이 CLI의 같은 명령에 대응한다. `by=model`, `from`, `to`, `tz`와 기능이 지원되는 경우 `by=provider_model`도 지원한다. [조합별 사용량과 과거 Provider 수동 매핑](usage-launch.md)에 계약과 예시를 기록한다. 실사용 통계의 추정 속도와 실측 속도를 분리한다. 이 자료는 공식 과제 평가 분모에 넣지 않는다.
- 연결 타깃은 `ez_code_provider_id`로 참조한다. 정적 등록과 실행 중인 카탈로그를 합치며 `defaultModel`이 없으면 사용자가 직접 모델을 정한다. 동일한 타깃에 `--model TARGET=PROVIDER/MODEL`을 여러 번 지정하면 별개의 비교 열로 펼친다. 모델별 지원 추론 옵션을 검사한다.
- v0.1.0의 `ez_code_daemon` 결과는 조회만 가능하다. 운영 환경의 쓰기 동작과 호스트 채점을 제거하고 현재 버전에서는 Harbor와 모의 실행만 신규 생성한다.

### 외부 조회와 이전 버전

`GET /api/v1/results/latest`와 `ez-bench results latest`는 같은 읽기 전용 조회를 사용한다. 완료된 Harbor 원본을 조건·버전별로 묶어 최신 실행의 단일 타깃만 집계한다. v0.2.0의 v2 기록에 진단이 없으면 DB에 남은 근거로 경고를 계산한다. 진단 사본을 만들거나 기존 점수를 바꾸지 않는다. 구버전에서 확인할 수 없는 조건과 잘려 나간 오류 원문을 복원하지 않는다.

`usage-provider-model-v1`을 지원할 때만 실사용과 벤치를 조합별로 대조한다. 과거 ID 매핑은 이동에만 쓰며, 원래 Provider가 다시 보이면 원래 ID를 우선한다. 카탈로그 로딩 중이거나 링크 검증에 실패하면 임의 타깃을 선택해 실행하지 않는다. 두 서비스는 빌드·저장소·배포 단위가 독립적이다.

## 7. 네이티브 프로필과 계측 범위

OpenCode V2의 `providers.<id>.settings.baseURL`과 Pi·OMP의 `providers.<id>.baseUrl`을 해석한다. 선택한 Provider의 설정만 임시로 변경하고, 호스트가 처리할 수 있는 API 키는 프록시가 전달한다. 원본 파일과 세션 DB를 변경하지 않는다. `stock`은 선택한 모델의 Provider 정의만 사용하고 `user`는 허용된 확장·스킬·설정 파일을 추가한다.

프록시 경로는 각 시도 종료 시 폐기한다. 대화가 일치하는 오류 후 재요청만 재시도 수에 포함한다. 사용량이 빠진 요청이 있으면 하네스의 확정 사용량을 사용하고 출처를 표시한다. `--strict-metering`은 알 수 없는 업스트림을 사전에 거절한다. 실행 중 관측되지 않은 네트워크 지표는 비교에 포함하지 않는다.

## 8. 작업공간 변경 수집

설치 직후와 채점 직전에 작업 디렉터리의 변경을 비교한다. Git 저장소와 일반 디렉터리 모두 신규·수정·삭제 파일을 포함한다. 사용자 인증 자료와 일반적인 캐시 디렉터리를 제외한다. 원문 비교는 파일당 128 KiB와 시점당 2 MiB, 최대 1,500개 파일로 제한한다. 대형 파일과 바이너리는 크기와 수정 시각을 바탕으로 요약한다. Diff는 최대 64,000자로 제한하며 부분 수집·수집 불가·변경 없음 상태를 구분한다. 준비·채점 시간은 에이전트 실행 시간과 따로 기록한다.

## 9. 웹과 CLI의 실행 제어

- 새 실행은 `POST /api/runs/preview`와 `POST /api/runs`의 계획 계산을 공유한다. 웹은 과제 내용·순서, 선택한 타깃, 실행 형식, 반복 수와 제한 설정의 지문(`preview_digest`)을 확인한다. 미리보기 이후 변경이 감지되면 실행을 만들지 않고 재확인을 요청한다.
- `GET /api/runs`에서 `q`, `status`, `limit`, `offset`으로 조회하고 `PATCH /api/runs/{id}`로 이름만 바꿀 수 있다. 완료·실패·취소된 기록만 삭제할 수 있다. 삭제 범위는 실행과 연결된 DB 레코드이며 트레이스·리포트 파일은 유지한다.
- `GET /api/runs/{id}/history`는 최근 이벤트를 시간순으로 제공한다. 상세 화면은 해당 커서부터 SSE를 연결하고 재접속 시 `Last-Event-ID` 이후의 이벤트를 조회한다. 알림 큐가 가득 차거나 별도 CLI에서 이벤트가 생성되어도 SQLite에 저장된 이벤트를 다시 읽는다.
- Harbor 단계 이벤트에서 시작 시각과 상태만 가져온다. 실행 중 경과 시간은 브라우저가 갱신한다. 트라이얼 전체 시간에는 환경 준비·채점도 포함된다. 과제의 에이전트 제한은 에이전트 단계에만 적용된다.
- CLI 단독 실행은 로컬 프로세스가 담당한다. 작업 중 웹에서 일시정지하거나 취소하려면 `run --server http://127.0.0.1:8785`로 웹 서버에 제출한다. `pause`, `resume`, `cancel`은 해당 서버에서 실행 중인 대기열을 제어한다. 일시정지 시 진행 중인 트라이얼은 마무리한다.
- 테마 및 메뉴 너비만 브라우저에 저장한다. ez-code 실사용 통계는 별도 조회하고 벤치마크 통계와 섞지 않는다. 화면의 가로 스크롤은 넓은 지표 표와 코드 영역 안으로 제한한다.

## 10. 실행 간 비교와 리포트

`GET /api/compare-runs`는 반복된 `run_id` 또는 쉼표로 구분한 `run_ids`를 받아 시작 시각 순으로 정렬한다. `benchmark_id`로 벤치마크 범위를, `target_id`로 타깃을 한정한다. `pick=RUN_ID:TARGET_ID`를 실행마다 지정하면 타깃 ID가 달라진 경우도 직접 비교한다. 각 시리즈의 첫 실행을 기준으로 이후 실행에서 기준값을 뺀다.

전체 결과와 모든 선택 타깃이 평가한 공통 과제 결과를 나눠 제공한다. 벤치마크·과제 ID 외에 내용 지문이 일치해야 한다. 기록된 데이터셋 버전이 다르거나, 지문이 없거나, 일부 타깃에서 평가가 누락된 과제는 제외 사유를 표시한다. 버전이 없는 이전 분석본은 과제 지문 일치 여부로 판단한다. 같은 시도를 재분석한 기록과 그 원본을 함께 선택하거나 모의 실행과 실모델 실행을 섞으면 짝비교를 생략한다. 프로필·하네스·추론 강도·시간 제한 등 변경된 조건을 표시한다. 여러 조건이 달라지면 하나의 변경으로 차이를 설명할 수 없다.

기본 정책에서 네트워크 계측이 일부 누락되어도 남은 지표를 제공한다. 엄격 정책은 프록시 관측, 생성별 TTFT와 사용량, 속도, 정상 트레이스가 모두 확인된 트라이얼을 효율 비교에 포함한다. 채점 결과는 별도로 유지한다. HTTP 오류와 재시도 수는 인프라 장애를 포함한 각 트라이얼의 최신 시도 기준이다. 이전 시도의 상세 내용은 시도 선택으로 확인한다.

벡터 차트의 좌표와 레이블은 [analysis/charts.py](../src/ez_bench/analysis/charts.py)에서 생성한다. 대시보드는 허용한 SVG 요소만 구성하고 HTML 리포트는 같은 요소를 정적으로 렌더링한다. 리포트에는 공개용 집계와 실행 조건만 포함하고 호스트 경로, 프로필, 트레이스 원문은 포함하지 않는다.

### 반복 표본과 재현 명세

행렬의 기본 짝비교는 유효한 과제 평균을 사용한다. `balanced_pairwise`와 실행 간 비교의 `require_complete=true`는 모든 회차가 한 번씩 유효하고 계획 반복 수가 동일한 과제만 선택한다. CLI에서는 `compare --require-complete`, `report --compare … --require-complete`를 사용한다. `pass_at_k`는 k회 중 한 번 이상 통과한 과제 비율, `pass_all_k`는 모든 회차 통과 비율이다. 일관성은 k가 2 이상일 때 모든 회차의 결과가 같은 과제 비율이다. 세 값의 분모는 반복을 충족한 과제 수다.

짝비교 A−B에서 우세율은 전체 공통 과제 중 평균이 높아진 비율이다. 회귀율은 B에서 한 번 이상 성공한 과제 중 하락한 비율이며 회복률은 B에서 한 번 이상 실패한 과제 중 개선된 비율이다. 분모가 없으면 값이 없다. Holm 보정은 각 비교 목록에서 계산 가능한 McNemar 검정 전체에 적용한다. 반복 측정에 McNemar 검정을 적용하지 않는다.

`ez-bench manifest RUN_ID`와 `GET /api/runs/{id}/manifest`로 생성 당시 버전, 시드, 계획 순서와 실제 시작 시각, 관측한 컨테이너 이미지와 자원 제한을 대조한다. CPU·메모리 0은 해당 Docker 한도 미설정, null은 미측정이다. 과거 기록에 없는 값은 추측하지 않는다. 실행 시 `--environment-notes`에 직접 입력한 환경 메모는 실측값과 구분한다.
