# 로드맵

진행 중인 릴리스의 계획, Phase별 검증 결과, 결정과 한계를 이 문서에 기록합니다. 남은 작업은 [이슈](https://github.com/jihoon22-lee/ez-bench/issues)로 관리하며, 일부러 남긴 한계는 각 릴리스 절의 '한계'에 그대로 기록합니다.

## v0.2.0 · 실측 신뢰성, ez-code 연계, 분석 대시보드

ez-code에서 선택한 모델과 하네스를 재현하고 독립 설치에서도 같은 평가 경로를 사용한다. 운영 인스턴스는 읽기 전용이다.

### Phase 1 · 계측과 복구

- OpenCode 단계 중복, Pi·OMP 메시지/턴 사용량 중복을 제거했다. 중간 이벤트를 집약하고 확정 응답별 사용량과 미완료 단계, 도구 결과, 마지막 출력을 보존한다.
- Harbor 로그 동기화 뒤 메타데이터를 복구한다. 통과 여부와 에이전트 종료 사유, 채점기 유효성, 계측 범위를 분리한다. 시도별 결과와 파일 잠금으로 이중 실행과 재시작 오판을 방지한다.
- 마스킹된 결과만 영구 보존한다. 종료된 v0.1.0 기록은 `ez-bench reanalyze RUN_ID`로 원본을 유지한 채 별도 분석본을 만든다.
- 검증 결과는 격리 단위·API 25건 통과, 기존 sanity 로그의 임시 DB 재분석 9/9 유지, 타입·빌드·문서 검사 통과다. Harbor Docker CI에서 정상·비정상 종료·타임아웃 뒤의 채점과 메트릭 회수를 확인했다. 일반 로그 문구를 종료 오류로 잘못 해석한 사례를 수정해 회귀 테스트에 추가했다.
- 한계로 이전 버전에서 저장하지 않은 TTFT·Diff와 덮어쓴 시도는 복원할 수 없다. v0.1.0에 기록된 턴과 토큰의 비교에는 재분석이 필요하다.

### Phase 2A · ez-code 연동과 계측 프록시

- Unix 소켓과 설정한 HTTP 주소에서 읽기 전용 상태·모델 및 실사용 통계를 제공한다. 독립 설치와 정적 가져오기를 유지하며 운영 Daemon 세션 생성은 제거했다.
- 연결된 YAML 타깃은 Provider별 모델·추론 옵션을 보존한다. 새 실행에서 하네스와 설정 지문을 기록하고 변경 시 재현 불가 사유를 알린다.
- 세 하네스의 네이티브 설정 복사본을 트라이얼 전용 프록시로 연결한다. 첫 실제 생성 이벤트, 사용량, 재시도와 누락 범위를 구분한다.
- 격리 단위·API 33건과 Docker 6가지 시나리오를 검증했다. Docker에서 세 설정 형식의 모의 모델 연결, 호스트 인증 주입, 원본 불변 및 비밀값 제거를 확인했다. 1440×900·390×844에서 콘솔 오류와 외부 요청 각 0건, 가로 넘침 0px를 확인했다.
- 실제 OpenCode·Pi·OMP ELF와 모의 SSE 업스트림에서 첫 생성 이벤트·속도·사용량을 관측했다. OMP의 메타데이터 GET을 생성 표본에서 분리했다.
- 기존 30건의 로그를 임시 DB로 재집계해 30건의 턴과 9건의 에이전트 시간 초과를 확인했다. 채점 통과 18건은 유지됐고 1건을 채점기 준비 오류로 분리했다.
- 한계로 스냅샷은 원본 바이너리를 보관하지 않으며, 실사용 집계는 Provider와 모델을 각각 제공한다. 실시간 서비스의 최근 7일 표본이 비어 성능 필드는 합성 응답으로 검증했다.

### Phase 2B · 실행 예산, Diff, 폐쇄망

- 실행 미리보기와 생성이 선택 규칙, 태스크 체크섬, 에이전트 제한, 타깃별 동시성 및 네트워크 진단을 공유한다. 시간은 기본 과제 예산·배수·상한으로 구분한다.
- Git·비Git 작업공간의 실행 전후를 비교한다. 신규·삭제·수정·바이너리와 크기 제한을 구분하고 채점 시 생기는 파일은 제외한다.
- 파일 및 이미지 무결성 정보를 포함하는 v2 번들을 추가했다. 기존 v1은 재수출이 필요하다. 폐쇄망 컨테이너는 루프백과 시도 전용 Unix 소켓을 사용한다.
- 린트, 44개 테스트(Docker 6건 포함), 타입·프로덕션 빌드 및 문서 검사 통과를 확인했다. 번들에 포함한 이미지 4개와 파일 37개를 별도 데이터 디렉터리로 반입했다. 외부 네트워크 인터페이스가 없는 Docker에서 합성 응답과 검증용 코드로 ez-sanity 3문제 및 Aider Polyglot C++ spiral-matrix 표본을 모두 채점했다. 4건 모두 통과하고 일반 디렉터리의 Diff가 수집됐다.
- C++ 표본에서 공식 빌드와 채점기가 실행한 검사는 1건이다. 전체 Aider 또는 외부 데이터가 필요한 Terminal-Bench의 망 분리 실행은 검증하지 않았다.

### Phase 3 · 실행과 ez-code 대시보드

- 개요, 실행 기록, 트라이얼 상세, 타깃, 데이터셋, ez-code 실사용 화면을 구성했다. 다크·라이트 테마, 로컬 Pretendard와 SVG 아이콘, 접이식 사이드바와 모바일 탐색을 제공한다.
- 과제·타깃·모델을 미리 점검하고 실행 시 설정 지문을 다시 대조한다. 실제 모델 실행은 확인 후에 시작한다. 모의 실행과 이전 계측, 재분석본은 별도로 표시한다.
- 진행 중인 트라이얼의 Harbor 단계와 경과 시간, 각 시도 결과 및 최근 이벤트를 조회한다. SSE 재접속은 마지막 이벤트부터 SQLite를 다시 읽는다. 이름 수정과 검색·필터, 종료된 DB 기록 삭제 및 서버에 제출한 작업 제어를 CLI에도 추가했다.
- Ruff·TypeScript·빌드·문서 검사를 통과했다. Python 테스트 47건에 Harbor 오프라인 Docker 6건이 포함된다. Harbor 0.31.0 내부의 Task.checksum 사용 중단 예고가 각 Docker 사례에서 1건씩 발생했다.
- Playwright는 임시 프로필·데이터 경로와 합성 ez-code 응답을 사용했다. 1440×900과 390×844에서 브라우저 시나리오 12건, 화면 캡처 33건, 콘솔 오류 0건, 외부 요청 0건, 페이지 가로 넘침 0px를 확인했다. Vitest 5건과 브라우저 검증을 CI에 추가했다.
- 한계로 실사용 집계는 Daemon의 수집 범위에 따라 비어 있을 수 있다. 무료 모델 목록은 설치된 하네스와 카탈로그에 의존한다. CLI 단독 실행의 대기열은 실행한 프로세스에서 소유하며 서버 제어는 `--server`로 제출한 실행에 제공한다.

### Phase 4 · 비교·진단과 v0.2.0 배포본

- 여러 실행의 전체 결과와 공통 과제 결과를 분리하고 같은 ID의 시계열 또는 실행별로 지정한 타깃을 비교한다. 짝비교는 과제 내용 지문과 버전을 검사한다. 반복 관측을 과제별로 평균하고 반복 실험에는 McNemar 검정을 적용하지 않는다.
- 미계측과 실제 0을 구분한다. 기본 정책은 부분 계측을 허용하고 엄격 정책은 완전한 계측만 효율 비교에 반영한다. 통과율과 HTTP 오류는 계속 확인할 수 있다.
- 웹과 단일 HTML이 Wilson 구간, 효율성 파레토, 하네스 세금, 토큰 구성, 도구·편집 오류율, 실패 분류와 추세 차트의 좌표를 공유한다. 과제별 결과표와 턴 타임라인, 오류 표시, 통합·분할 Diff를 연결했다.
- 기존 두 실행의 39건을 임시 DB에서 재분석해 통과 9/9, 18/30을 유지했다. 30건 중 시간 초과 종료 9건에 채점 통과 1건이 포함됐다. 실패는 시간 초과 8건, 테스트 실패 3건과 채점기 준비 오류 1건으로 분리됐다. 원본의 과제 지문 39건 모두 현재 캐시와 일치했다.
- 설치된 세 하네스와 합성 스트리밍 응답으로 엄격 계측을 확인했다. Pi의 자체 버전 보고가 등록 버전과 다른 경우가 있어 두 값과 ELF 지문을 구분한다.
- 모바일과 데스크톱의 16개 Playwright 시나리오에서 47개 화면을 캡처했다. 외부 요청 0건, 콘솔 오류 0건, 페이지 가로 넘침 0px를 확인했다. 네트워크가 꺼진 브라우저에서 단일 실행 리포트의 SVG 7개를 확인했다.
- 최종 로컬 검증에서 Ruff, TypeScript, 빌드, 문서, Python 57건(Docker 6건 포함), Vitest 8건을 통과했다. Python 3.12 환경에서 비Docker 테스트 51건도 별도로 통과했다.
- 릴리스 wheel과 소스 배포본의 번들을 빌드 결과와 대조했다. 별도 가상환경에 wheel을 설치해 대시보드, 모든 정적 자산과 API를 확인했다.
- 한계로 일부 생성 응답에는 스트리밍 이벤트나 사용량이 없어 TTFT·속도를 계산할 수 없다. 공통 표본이 작거나 시간·네트워크·프로필 조건도 바뀐 비교는 해석에 주의한다. 브라우저 자동 검증은 Chromium 기준이다.

### 후속 단계

- Codex·Claude·Raw API 기준선, 전용 격리 Daemon 및 전체 외부 벤치 폐쇄망 지원은 이후에 검증한다.

## v0.1.0 · Harbor 오프라인 멀티하네스 벤치마크 플랫폼 초기 릴리스

### Phase 1 · 핵심 엔진, `ez-code` 하이브리드 연동, 오프라인 ELF 어댑터 및 계측 프록시

- **독립 아키텍처 및 데이터 격리 (`config.py`, `storage.py`, `redaction.py`)**: `ez-code`와 저장소·릴리스·CI를 분리하고 모든 런타임 SQLite WAL DB·JSONL 트레이스·데이터셋 캐시를 소스 저장소 밖(`~/.local/share/ez-bench` 또는 `EZ_BENCH_DATA_DIR`)에 보관한다. Authorization·Cookie 헤더, Bearer/API 키, JWT, URL 자격증명을 자동 마스킹한다.
- **`ez-code` 하이브리드 타깃 로더 (`ez_code_loader.py`)**: `$EZ_CODE_INSTANCE_ROOT/providers.json` 읽기 전용 정적 임포트(실제 OS 홈 폴백 포함), 실행 중 `ez-code` Daemon 실시간 조회, 독립 `targets.yaml` 오버라이드, 로컬 ELF 바이너리 최대 GLIBC 버전(`readelf -V`) 자동 검사를 구현했다.
- **Harbor 0.31.0 오프라인 ELF 어댑터 (`adapters/harness.py`, `adapters/harbor_agent.py`)**: 인터넷 패키지 설치 없이 호스트의 `opencode`·`pi`·`omp` 단일 ELF 바이너리(`GLIBC_2.17`)를 컨테이너에 주입한다. `stock`(순정 격리: 모델/인증 최소 스테이징, OpenCode 사용자 플러그인·MCP 키 제거, Pi `--no-extensions --no-mcp --no-skills --no-context-files`, OMP `--no-extensions`)과 `user`(실사용 스냅샷) 프로필을 분리하고, `pin_single_model=true` 시 OMP의 `--smol`/`--slow`/`--plan`/`--offline`/`--no-prewalk`/`--no-judge`/`--no-spotlight`를 강제 고정한다.
- **호스트 투명 계측·인증 브리지 프록시 (`proxy.py`)**: `/t/<trial_id>` 경로별 역프록시로 SSE 스트리밍·비스트리밍 요청의 TTFT, tok/s, 입출력·캐시 토큰, 턴당 시스템 프롬프트·도구 스키마 크기(harness tax), 429·5xx·재시도를 3개 하네스 공통 기준으로 계측한다.
- **스케줄러·가드레일·자동 오류 분리 (`scheduler.py`, `failure_classifier.py`, `server.py`, `cli.py`)**: 타깃별 동시성·RPM 제한·지수 백오프, 일시정지·재개·중단·서버 재시작 복구, `infra_*` vs `model_*` 자동 분류 및 `retry --infra-only`를 구현하고 웹 REST/SSE API와 100% 동등한 Typer CLI를 제공한다.

### Phase 2 · 6대 벤치마크 공식 레지스트리 정렬, 층화 통계, 나란히 Diff 뷰어 및 에어갭 번들

- **Harbor 공식 레지스트리 정렬 및 층화 샘플링 (`catalog.py`, `sampling.py`)**: Harbor 공식 `registry.json`에서 확인한 6대 벤치마크(`terminal-bench@2.0`, `aider-polyglot@1.0`, `swebench-verified@1.0`, `swebench_multilingual@1.0`, `swebenchpro@1.0`, `featurebench@1.0`, `livecodebench@6.0`)와 내장 `ez-sanity`를 정렬하고, 중첩 `--export` 디렉터리 탐색과 `task.toml` 메타데이터·언어·레포 기반 결정적 시드(42) 층화 샘플링을 구현했다.
- **확장 통계 엔진 및 단일 HTML 리포트 (`stats.py`, `report.py`)**: Wilson 95% 신뢰구간, unbiased `pass@k`, `mean@k`, 태스크 표준편차, Paired Bootstrap 95% Delta CI(2,000 리샘플), exact McNemar p-value, `p50`/`p95` 소요 시간·TTFT, `tokens/solved`를 계산하고 외부 CDN 0의 단일 정적 HTML 리포트로 내보낸다.
- **`ez-code` Daemon 경유 모드 & 에어갭 번들 (`runner.py`, `server.py`)**: 살아있는 `ez-code` Daemon을 통해 세션을 생성·실행·채점하는 `ExecutionMode.EZ_CODE_DAEMON`과 오프라인 `.tar.gz` 데이터셋·Docker 이미지 번들 Export/Import CLI·API를 구현했다.
- **CDN 0 React/TypeScript 웹 콕핏 (`web/`)**: 타깃·프리셋 런처, 실시간 SSE 모니터, 벤치마크 필터 탭, Wilson 95% CI 시각화 바, Paired Bootstrap/McNemar 표, 태스크별 타깃 나란히 Diff·채점기·트레이스 비교 뷰어(`SideBySideCompare.tsx`), 에어갭 번들 관리 UI를 구축했다.

### 검증 결과 (`v0.1.0`)

- **자동화 테스트·린트·빌드**: `ruff check` 오류 0건, `pytest` **17/17 통과**(실제 Harbor 0.31.0 + Docker `EzBenchOfflineAgent` E2E, 투명 계측 프록시 SSE/JSON/429 테스트, 모의 `ez-code` Daemon E2E, 층화 샘플링, Bootstrap/McNemar 통계, 비밀값 마스킹, 에어갭 번들 왕복 포함), `tsc --noEmit` 오류 0건, Vite 프로덕션 번들(`web/dist`, CDN 요청 0건) 통과.
- **Harbor 공식 데이터셋 Prefetch 실검증**: `terminal-bench@2.0`(89문제) 및 `aider-polyglot@1.0`(225문제) 로컬 캐시 다운로드·층화 추출(6개 언어 각 2문제 균형 추출) 확인.
- **실모델 검증 (`pics/PICS LLM` · `ez-sanity` 3문제 × 3하네스 = 9트라이얼, `stock` 순정 격리, OMP 단일 모델 고정)**:
  - **전량 통과 (9/9 · 인프라 오류 0건, 총 2분 30초)**:
    - `OpenCode · pics/PICS LLM`: 3/3 통과, 평균 44.6s, 평균 14.0턴, 평균 12,622 토큰, 툴 오류율 13.0%, 편집 오류율 0.0%.
    - `OMP · pics/PICS LLM`: 3/3 통과, 평균 49.1s, 평균 18.7턴, 평균 19,510 토큰(높은 캐시 적중), 툴 오류율 0.0%, 편집 오류율 0.0%.
    - `Pi · pics/PICS LLM`: 3/3 통과, 평균 48.4s, 평균 25.3턴, 평균 28,416 토큰, 툴 오류율 20.8%, 편집 오류율 0.0%.
- **격리 웹 UI 실화면 검증 (Playwright headless Chromium)**: 데스크톱(`1440×900`) 3개 화면(런처·매트릭스·나란히 Diff) 및 모바일(`390×844`) 화면에서 가로 넘침 `0px`, 콘솔 오류 `0건`, 외부 CDN 요청 `0건` 확인.

### 알려진 한계 (`v0.1.0`)

- **Alpine/musl 컨테이너**: 호스트 `opencode`·`pi`·`omp` ELF 바이너리는 `GLIBC_2.17` 기반이므로 musl 전용 이미지에서는 실행 전 경고(`libc_warning`)를 남기며 `gcompat` 또는 별도 호환 레이어가 필요하다(현재 검증된 `terminal-bench@2.0` 및 `aider-polyglot@1.0` 주요 이미지는 모두 Ubuntu/Debian glibc 기반).
- **네이티브 설정 직접 통신 시 프록시 지표**: `opencode.json`/`models.json`/`models.yml`에 하드코딩된 업스트림 URL을 그대로 사용할 때는 호스트 계측 프록시를 우회해 하네스 JSON 로그 지표(`metering_source="harness_json"`)로 수집된다. 3개 하네스 공통 TTFT·하네스 세금까지 프록시로 잡으려면 타깃의 `base_url`을 지정하거나 스테이징 시 업스트림 URL을 호스트 프록시로 리라이트하는 기능(v0.2.0 예정)이 필요하다.
- **본게임 대형 스위트 검증**: `terminal-bench@2.0` 10문제 중간 실행(13/30 완료 시점 `Pi 5/6`, `OpenCode 1/4`, `OMP 0/3`, 인프라 오류 0)까지 동작을 확인했으며, 전체 10문제·`aider-polyglot` 12문제 완주 및 SWE-bench/FeatureBench 실모델 벤치마크는 후속 검증으로 이어간다.
