# 아키텍처 (Architecture)

## 1. 설계 원칙

1. **실제 하네스 바이너리 충실도 (Offline Host ELF Mount)**: Harbor 기본 어댑터는 컨테이너 실행마다 공개 인터넷에서 CLI를 설치하려 해 폐쇄망에서 실패하고 로컬 버전과 어긋납니다. `ez-bench`의 `EzBenchOfflineAgent`([harbor_agent.py](../src/ez_bench/adapters/harbor_agent.py))는 호스트의 단일 ELF 바이너리(`opencode`·`pi`·`omp`, 모두 `GLIBC_2.17` 확인)를 컨테이너 `/opt/ez-bench/bin/`으로 오프라인 주입합니다.
2. **하네스 공정성 통제**:
   - `stock` 모드: 사용자 스킬·확장·플러그인·MCP·컨텍스트 파일을 배제하고 모델·인증 정의 파일만 `/tmp/ez-bench-profile`에 최소 스테이징합니다(`opencode.json`은 `plugin`/`mcp`/`instructions` 키 제거, `pi`는 `--no-extensions --no-mcp --no-skills --no-context-files`, `omp`는 `--no-extensions`).
   - `pin_single_model=true`(기본): `omp`가 내부적으로 보조 모델(`smol`·`slow`·`plan`)이나 judge/spotlight로 다른 모델을 호출하지 못하도록 `--smol <model> --slow <model> --plan <model> --offline --no-prewalk --no-judge --no-spotlight`를 강제합니다.
   - `user` 모드: 호스트 프로필을 컨테이너 내부 임시 디렉터리로 복사해 실사용 체감 성능을 측정하며 호스트 원본 파일은 절대 수정하지 않습니다.
3. **데이터·비밀값 격리**: SQLite WAL DB(`ez-bench.sqlite3`), 마스킹된 JSONL 트레이스, Harbor 트라이얼 로그, 데이터셋 캐시는 모두 소스 저장소 밖(`~/.local/share/ez-bench` 또는 `EZ_BENCH_DATA_DIR`)에 저장합니다.

## 2. 호스트 투명 계측·인증 브리지 프록시 (`proxy.py`)

Docker 컨테이너에는 `host.docker.internal:host-gateway` 컴포즈 오버레이가 자동 주입됩니다. 명시된 `base_url` 또는 선택한 네이티브 Provider의 URL을 해석할 수 있고 `use_metering_proxy=true`이면 트라이얼별 임시 경로를 등록해 다음을 3개 하네스 동일 기준으로 측정합니다.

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
| `model_timeout` | 모델/하네스 | 인프라 오류 없이 `task_timeout_sec` 초과 | 아니오 |
| `model_loop` | 모델/하네스 | `max_turns` 상한 도달 | 아니오 |
| `model_edit_error` | 모델/하네스 | 편집 호출 실패율 ≥ 40% 또는 패치 적용 오류 | 아니오 |
| `model_tool_error` | 모델/하네스 | 전체 툴 호출 오류율 ≥ 50% | 아니오 |
| `model_test_fail` | 모델/하네스 | 채점기 정상 실행 후 테스트 불통과 | 아니오 |

## 4. 통계 엔진 (`stats.py`)

평가 통과율 계산 시 `infra_*` 트라이얼은 분모에서 분리해 별도 카운트로 노출합니다.

- **Wilson 95% 신뢰구간**: 소표본(10~30문제)에서도 정규근사 왜곡 없이 통과율 신뢰구간을 계산합니다.
- **Unbiased `pass@k` & `mean@k`**: 다회 반복(`repeats >= 2`) 시 태스크별 편향 없는 `pass@1` 추정치와 태스크 평균·표준편차(`task_std`)를 산출합니다.
- **Paired Bootstrap 95% Delta CI**: 두 타깃이 공통으로 평가한 태스크의 승패 차이(`A - B`)를 고정 시드(`seed=42`) 2,000회 리샘플링해 95% 신뢰구간을 계산합니다.
- **Exact McNemar p-value**: 불일치 쌍(`A만 통과`, `B만 통과`)에 대해 정확한 양측 이항 검정을 수행해 `p < 0.05` 유의성을 판정합니다.
- **효율성 요약**: `p50`/`p95` 소요 시간·TTFT, 해결당 토큰(`tokens_per_solved = total_evaluated_tokens / passed_trials`)을 함께 산출합니다.

## 5. 계측 규격 v2와 이전 실행

`metrics_version=2`의 `turns`는 시작한 단계, `completed_turns`는 완료한 단계, `usage_samples`는 사용량이 확인된 응답 수다. OpenCode의 step 이벤트와 Pi·OMP의 turn 이벤트를 기준으로 센다. 동일한 응답의 usage를 중복 합산하지 않는다. 입력은 비캐시 부분, 캐시 읽기·쓰기는 별도이며 출력은 추론을 포함한다. 전체 토큰은 비캐시 입력 + 캐시 읽기 + 캐시 쓰기 + 출력이다. 하네스별 과금 단가는 포함하지 않는다.

Harbor가 채점한 결과와 에이전트 종료 사유는 서로 독립적이다. 예를 들어 타임아웃이라도 그 전에 작성한 답안이 채점을 통과하면 통과로 기록한다. 채점기 자체가 준비되지 않았으면 `infra_verifier`로 분리한다. 임시 Harbor 실행 공간에서 동기화한 뒤 마스킹한 결과, 채점 요약, Diff와 정규화한 트레이스만 시도별로 저장한다.

종료한 이전 버전의 실행은 `ez-bench reanalyze RUN_ID` 또는 `POST /api/runs/{id}/reanalyze`로 다시 집계한다. 새 모델 호출이 없는 읽기 전용 분석본이며 원본은 유지된다. `GET /api/runs/{id}/trials/{trial_id}/trace`의 `attempt`, `offset`, `limit`으로 개별 시도의 전체 타임라인을 읽는다.

## 6. ez-code와의 독립적 연계

- 로컬 `daemon.sock` 또는 명시한 `EZ_CODE_DAEMON_URL`을 통해 `GET /ipc/health`, `GET /api/state`, `GET /api/usage/summary`만 사용한다. 상태 응답에서 Provider 필드와 지원 기능만 추출한다. 세션·프로젝트·워크스페이스 정보는 저장하거나 클라이언트에 반환하지 않는다.
- `/api/ez-code/status`, `/api/ez-code/providers`, `/api/ez-code/usage?by=provider&days=7`이 CLI의 같은 명령에 대응한다. `by=model`, `from`, `to`, `tz`도 지원한다. 실사용 통계의 추정 속도와 실측 속도를 분리한다. 이 자료는 공식 과제 평가 분모에 넣지 않는다.
- 연결 타깃은 `ez_code_provider_id`로 참조한다. 정적 등록과 실행 중인 카탈로그를 합치며 `defaultModel`이 없으면 사용자가 직접 모델을 정한다. 동일한 타깃에 `--model TARGET=PROVIDER/MODEL`을 여러 번 지정하면 별개의 비교 열로 펼친다. 모델별 지원 추론 옵션을 검사한다.
- v0.1.0의 `ez_code_daemon` 결과는 조회만 가능하다. 운영 환경의 쓰기 동작과 호스트 채점을 제거하고 현재 버전에서는 Harbor와 모의 실행만 신규 생성한다.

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
