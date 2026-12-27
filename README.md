# ez-bench

**ez-bench**는 실제 서빙되는 사내·로컬·무료/상용 모델과 코딩 에이전트 하네스(`opencode`, `pi`, `omp`)의 **결합 성능(실전 코딩·에이전트 수행력 + 하네스 효율성)**을 격리된 Harbor Docker 샌드박스에서 공정하고 재현 가능하게 비교·측정하는 독립 벤치마크 플랫폼입니다.

[v0.4.0 릴리스 노트](release-notes/v0.4.0.md) · [로드맵 및 검증 기록](ROADMAP.md) · [아키텍처](docs/architecture.md) · [벤치마크 카탈로그](docs/benchmarks.md) · [개발 지침](AGENTS.md)

## 왜 ez-bench인가?

같은 LLM이라도 **서빙 환경(양자화·컨텍스트·툴콜 파서) + 에이전트 하네스(시스템 프롬프트·편집 도구·서브에이전트 루프)** 조합에 따라 실전 통과율·턴 수·토큰 소모·도구 오류율이 크게 달라집니다. `ez-bench`는 외부 벤치마크 점수에 의존하지 않고, **내가 실제로 쓰는 하네스 바이너리와 서빙 모델 조합**을 표준 벤치마크 위에서 직접 측정합니다.

## v0.4.0에서 달라진 점

- **다시 실행해도 남는 원본** · 인프라 장애만 재시도할 수 있습니다. 모든 실패를 다시 평가하면 별도 실행이 생성됩니다. 중단된 실행은 완료한 과제와 이전 시도를 보존한 채 재개합니다.
- **같은 조건으로 비교** · 원본 실행을 복제하거나 템플릿으로 저장하고 모델과 추론 강도를 여러 개 지정합니다. 반복 수를 모두 충족한 공통 과제만 비교하거나 개선·회귀 과제를 찾아볼 수 있습니다.
- **점수의 근거** · 실행 명세, 요청별 첫 토큰 지연, 이전 시도·실패에 사용한 토큰, 최초 도구 오류와 편집 복구를 확인합니다. 관측하지 못한 수치는 비워 둡니다.
- **개인 작업 관리** · 실행에 태그, 메모, 즐겨찾기와 비교 기준을 붙입니다. 실시간 화면에서 진행 중인 요청과 종료된 과제의 토큰 수를 구분합니다. 완료 결과를 캐시하고 트라이얼 목록을 100건씩 읽습니다.

[설치·전환·원복 절차](docs/deployment.md)와 [반복 통계 및 사용량 해석](docs/architecture.md#반복-표본과-재현-명세)을 확인하세요.

## 주요 기능

- **독립 실행과 최신 결과** · ez-code 없이 설치·실행할 수 있습니다. `EZ_BENCH_EZ_CODE=off`로 연동 탐색을 끌 수 있습니다. [결과 API v1](docs/results-v1.md)과 CLI는 로컬 이력에서 조건별 최신 실측을 조회합니다.
- **실사용과 벤치 비교** · 지원되는 Daemon에서는 Provider와 모델 조합별로 두 지표의 표본·단위·경고를 나란히 볼 수 있습니다. [과거 ID 매핑과 실행 링크](docs/usage-launch.md)는 설정 화면으로 이동하며 실행을 시작하지 않습니다.
- **시도별 진단** · 채점 무효와 제출 코드 오류, 통과와 비정상 종료를 별도로 표시합니다. [어댑터 옵션](docs/adapter-evidence.md), 등록 버전, 실행 버전과 바이너리 지문을 비교할 수 있습니다.
- **`ez-code` 읽기 전용 연계** · `$EZ_CODE_INSTANCE_ROOT/providers.json`과 Daemon의 Unix 소켓에서 모델 및 추론 옵션을 읽고 실사용 통계를 조회합니다. 독립 `targets.yaml`도 같은 Harbor 경로로 실행합니다.
- **Harbor 0.31.0 백엔드 + 오프라인 ELF 어댑터** · 컨테이너 내부에서 외부 인터넷으로 CLI를 설치하지 않고, 호스트의 `opencode` · `pi` · `omp` 단일 ELF 바이너리(`GLIBC_2.17`)를 오프라인 주입합니다.
- **하네스 공정성 통제** · 기본 `stock`(순정 격리: 사용자 스킬·플러그인·확장·MCP 제외, 모델·인증 정의만 최소 스테이징)과 `user`(실사용 프로필 스냅샷) 모드를 분리하고, `omp`의 보조 모델(`--smol`·`--slow`·`--plan`)까지 대상 모델에 강제 고정(`--offline`·`--no-prewalk`·`--no-judge`·`--no-spotlight`)합니다.
- **호스트 투명 계측 프록시 + JSON 이중 수집** · `/t/<trial_id>/<임시 경로>` 기반 역프록시로 3개 하네스 공통 TTFT(평균·p95), tok/s, 입출력·캐시 토큰, 해결당 토큰(`tokens/solved`), 생성 요청당 시스템 프롬프트와 도구 정의의 크기(harness tax), 툴콜·편집 오류율, 429·5xx 재시도를 계측합니다.
- **외부 벤치마크 · 5단 프리셋 · 결정적 층화 샘플링** · Harbor 공식 레지스트리의 외부 벤치마크 7종(`terminal-bench@2.0`, `aider-polyglot@1.0`, `swebench-verified@1.0`, `swebench_multilingual@1.0`, `swebenchpro@1.0`, `featurebench@1.0`, `livecodebench@6.0`)와 내장 오프라인 `ez-sanity`를 `sanity` · `balanced` · `precision` · `deep` · `custom` 프리셋으로 실행합니다.
- **통계 신뢰도 & 자동 오류 분리** · Wilson 95% 신뢰구간, 반복 충족 표본의 `pass@k`와 전회 통과율, 짝 부트스트랩 95% 차이 구간, 단일 반복의 정확 McNemar 검정과 Holm 보정 p값을 계산하며, 인프라 장애(`infra_*`)와 모델 실패(`model_*`)를 자동 분리해 `retry --infra-only`로 인프라 오류만 재시도합니다.
- **폐쇄망 사전 캐싱 · 에어갭 번들 · 풀 컨트롤 웹 콕핏 (CDN 0)** · `prefetch` 사전 캐시와 `bundle export/import` `.tar.gz` 반입, 실시간 SSE 모니터링·나란히 Diff/트레이스 비교가 가능한 CDN 0 React/TypeScript 웹 대시보드, 단일 정적 HTML 리포트 내보내기를 제공합니다.
- **실행 간 분석** · 실행별 전체 표본과 공통 과제 표본을 구분합니다. Wilson 구간, 파레토 산점도, 토큰 구성, 하네스 세금 및 실패 분류, 시계열을 로컬 SVG로 표시합니다.
- **계측과 복구** · 타임아웃 후에도 부분 결과와 마지막 출력을 저장합니다. 각 시도의 로그, Git·일반 작업공간의 변경 내역, 채점 결과를 나란히 볼 수 있습니다.

## 아키텍처 개요

```mermaid
flowchart TB
  subgraph SRC["타깃 소스 (읽기 전용)"]
    EZ["ez-code providers.json / Daemon API"]
    YAML["~/.config/ez-bench/targets.yaml"]
  end
  subgraph CORE["ez-bench (Python uv · FastAPI · SQLite WAL)"]
    API["REST + SSE API & CLI"]
    SCHED["매트릭스 스케줄러 (동시성 · 백오프 · 재개 · 층화 샘플링)"]
    PXY["호스트 투명 계측·인증 브리지 프록시"]
    STAT["통계(Wilson · Bootstrap · McNemar) & infra/model 분류"]
  end
  subgraph SANDBOX["Harbor Docker 격리 샌드박스"]
    AGT["EzBenchOfflineAgent (로컬 ELF 마운트 · stock/user)"]
    VER["외부 벤치마크 + 공식 채점기"]
  end
  UI["React/TS 웹 콕핏 (CDN 0) & 정적 HTML 리포트"]
  SRC --> SCHED
  API <--> UI
  API --> SCHED
  SCHED --> AGT
  AGT <--> VER
  AGT <--> PXY
  PXY --> STAT
  VER --> STAT
  STAT --> API
```

자세한 프로토콜·프록시·실패 분류·통계 공식은 [docs/architecture.md](docs/architecture.md)를 참고하세요.

## 설치 및 빠른 시작

지원 환경은 Linux(x86_64, Ubuntu 24.04 / WSL2 검증)입니다. Python 3.12+와 `uv`를 준비하세요. 실제 평가는 Docker와 대상 하네스가 필요합니다. 설치와 기록 조회에는 ez-code나 모델 접속이 필요하지 않습니다. [릴리스](https://github.com/jihoon22-lee/ez-bench/releases/tag/v0.4.0)에서 받은 wheel에는 웹 번들이 포함되어 있습니다. 다운로드한 파일을 별도 환경에 설치할 수 있습니다.

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python ./ez_bench-0.4.0-py3-none-any.whl
EZ_BENCH_EZ_CODE=off .venv/bin/ez-bench results latest
EZ_BENCH_EZ_CODE=off .venv/bin/ez-bench serve
```

빈 이력에서 `results latest`의 결과는 `{"api_version":1,"results":[]}`입니다. `serve`로 실행한 대시보드는 `http://127.0.0.1:8785`에서 확인합니다. [설치 확인과 이전 버전 복구](docs/deployment.md)를 참고하세요.

소스에서 개발할 때는 Bun과 Node.js도 준비하세요.

```bash
git clone https://github.com/jihoon22-lee/ez-bench.git
cd ez-bench
make setup
make build
```

### 1. 타깃·벤치마크·프리셋 확인

```bash
uv run ez-bench targets list
uv run ez-bench benchmarks list
uv run ez-bench presets
```

커스텀 타깃 정의 예제는 [examples/targets.example.yaml](examples/targets.example.yaml)을 참고해 `~/.config/ez-bench/targets.yaml`에 작성합니다(API 키 원문이 아닌 환경변수 이름만 기록합니다).

#### 독립 탐색

기본값 `EZ_BENCH_EZ_CODE=auto`에서도 독립 타깃만 선택한 미리보기와 실행은 연동 카탈로그를 기다리지 않습니다. 한 번만 독립 목록을 확인하려면 `ez-bench targets list --independent`를 사용하세요.

```bash
EZ_BENCH_EZ_CODE=off ez-bench targets list
EZ_BENCH_EZ_CODE=off ez-bench serve
```

`off`는 해당 프로세스의 ez-code 인스턴스 파일·소켓·HTTP 탐색을 끕니다. 기존 인스턴스 경로와 Daemon URL 설정보다 우선합니다. 서버와 CLI에 각각 적용하세요. 모델 업스트림 통신과 Docker 네트워크는 별도 설정입니다. 연결 타깃은 연동 불가로 남고 독립 YAML 타깃과 로컬 CLI는 사용할 수 있습니다. 이미 저장한 결과는 계속 조회됩니다.

#### ez-code가 있는 환경

기본 인스턴스와 개발 인스턴스를 감지합니다. 여러 인스턴스가 있으면 `EZ_CODE_INSTANCE_ROOT`로 선택합니다. 로컬 Daemon이 꺼져 있어도 읽을 수 있는 네이티브 설정으로 타깃을 구성할 수 있습니다. 지정한 경로가 잘못된 경우 다른 인스턴스로 자동 전환하지 않습니다.

```bash
uv run ez-bench ez-code status
uv run ez-bench ez-code providers
uv run ez-bench ez-code usage --by model --days 7
# 출력에서 확인한 Provider ID와 모델명으로 연결 타깃을 등록합니다.
uv run ez-bench targets link lab-pi 'lab/테스트 모델/A' --id my-pi
```

등록한 타깃은 새 실행에서 현재 Provider의 경로와 모델 카탈로그를 다시 읽습니다. 생성 시점에 모델, 추론 강도, 실행 파일과 비밀값을 제외한 설정 지문을 고정합니다. 실행 직전 지문이 달라지면 새 실행을 구성해야 합니다. 운영 Daemon에는 세션을 생성하지 않습니다.

#### 조합별 실사용 비교

새 카탈로그와 조합별 사용량을 지원하는 Daemon을 연결하면 **실사용 통계 → 조합별**에서 같은 Provider·모델의 실사용과 최신 벤치를 나란히 볼 수 있습니다. CLI는 `ez-bench ez-code usage --by provider_model --days 30`을 사용하세요. 필터를 지정할 때는 `--provider-id`와 `--model-id`를 함께 사용합니다. 구형 서비스는 기존 두 기준을 유지합니다.

**과거 Provider 수동 매핑**은 이전 ID의 실행 설정을 열 때만 사용합니다. 사용량과 벤치 점수는 원래 ID를 유지합니다. [CLI·API 예시와 실행 링크 검증](docs/usage-launch.md)을 참고하세요.

### 2. 데이터셋 사전 캐싱 및 에어갭 번들

```bash
# 온라인/사내 프록시 환경에서 사전 캐싱
uv run ez-bench prefetch terminal-bench
uv run ez-bench prefetch aider-polyglot

# 폐쇄망용 이미지 포함 번들 생성 및 반입
uv run ez-bench bundle export /tmp/ez-bench-bundle.tar.gz -b ez-sanity --prepare-images
uv run ez-bench bundle import /tmp/ez-bench-bundle.tar.gz
uv run ez-bench doctor --offline -b ez-sanity
```

### 3. 벤치마크 실행 및 리포트

실행 전에 `--dry-run`으로 태스크·시간 및 계측 준비 상태를 확인할 수 있습니다. 새 실행은 과제별 공식 시간 제한을 적용합니다. `--offline`은 미리 반입한 이미지와 모델 프록시가 필요합니다. [폐쇄망 검증과 시간 정책](docs/benchmarks.md)에 상세 예시가 있습니다.

```bash
# 합성 ID 예시입니다. --dry-run을 제거하면 모델을 호출하므로 실행 전에 대상과 비용을 확인하세요.
uv run ez-bench run -t local:opencode -t local:pi -t local:omp -p sanity \
  --model 'local:opencode=lab/테스트 모델/A' --model 'local:pi=lab/테스트 모델/A' \
  --model 'local:omp=lab/테스트 모델/A' --mode harbor_offline --dry-run

# LLM 비용 없이 전체 UI/통계/재시도 파이프라인 점검 (Mock 모드)
uv run ez-bench run -t local:opencode -t local:pi -t local:omp -p balanced --mode mock

# 인프라 오류(429/5xx/프록시/컨테이너)만 선택 재실행
uv run ez-bench retry <run_id> --infra-only

# 외부 CDN 없는 단일 HTML 리포트 생성
uv run ez-bench report <run_id> -o /tmp/report.html
```

#### 실행 복제와 기록 정리

`RUN_ID`는 `ez-bench status`에서 확인합니다. `rerun`은 원본 과제 순서와 지문을 확인합니다. 원본 기록을 삭제하면 그 기록에 연결한 템플릿을 다시 사용할 수 없습니다. 실측 설정을 복제할 때는 먼저 `--dry-run`으로 실행 범위와 관측 가능한 예상치를 확인하세요.

```bash
ez-bench annotate RUN_ID --tag weekly --favorite --baseline
ez-bench status --tag weekly --json
ez-bench manifest RUN_ID
ez-bench templates save weekly RUN_ID
ez-bench rerun --template weekly --thinking low --thinking high --dry-run
ez-bench progress RUN_ID --server http://127.0.0.1:8785
ez-bench trials RUN_ID --sort duration --limit 100
```

같은 데이터 디렉터리에서 동시에 최대 4개 트라이얼을 실행합니다. 같은 타깃에서 최종 인프라 오류가 5회 연속 발생하면 새 과제 배정을 보류합니다. 원인을 해결한 후 `resume`으로 남은 과제를 마치고 `retry --infra-only`로 인프라 오류만 재시도하세요. `retry --all-failed`는 모델 실패까지 포함한 진단용 복사본을 실행하며 최신 실측에서 제외됩니다.

#### 트라이얼 진단

대시보드 **트라이얼 → 과제명 → 결과 요약 / 채점 로그**와 CLI에서 같은 시도의 점수, 하네스 종료, 채점 유효성, 제출 코드 진단을 확인합니다. 예를 들어 채점 파일이 없으면 점수는 — 이고 인프라 오류로 집계합니다. 제출 코드의 컴파일 오류가 함께 발견되면 별도 표시합니다. 승인 요청으로 비정상 종료해도 채점에 통과했다면 통과와 경고가 함께 보입니다.

```bash
ez-bench trials RUN_ID
ez-bench trace TRIAL_ID --attempt 1
ez-bench reanalyze RUN_ID
```

신규 실행에 진단이 남습니다. 종료된 v1·v2 원본은 **재분석본 만들기**로 별도 사본을 만들 수 있습니다. 모델 호출은 없습니다. 이전에 잘린 로그는 복원할 수 없습니다. 공유용 HTML에는 진단 코드와 컴파일 오류 행·열만 담고 로그는 제외합니다. [점수와 계측 분모](docs/architecture.md#트라이얼-진단-b1)를 참고하세요.

#### 어댑터 옵션과 실제 시도

새 Harbor 실행의 **미리보기 → 어댑터 기본 옵션**에서 내장 옵션을 펼칠 수 있습니다. **실행 설정**에는 생성 당시 계획이, **트라이얼 → 결과 요약**에는 해당 시도의 옵션과 계획 대조가 표시됩니다. CLI에서는 `ez-bench status --run-id RUN_ID`와 `ez-bench trace TRIAL_ID --attempt 1`의 `adapter_snapshot`을 비교하세요. 과거에 기록이 없으면 비워 둡니다. 추가 인수는 사용 여부만 공개하므로 이 정보만으로 완전한 재현은 어렵습니다.

하네스가 보고한 버전과 배포 바이너리 지문, 등록 버전은 별개입니다. 하네스와 프록시의 사용량 표본도 별도로 표시합니다. [어댑터 기록과 격리 검증](docs/adapter-evidence.md)에서 승인 요청, 도구 오류, 하위 요청과 채점 실패의 해석 방법을 확인하세요.

#### 조합별 최신 실측

**실행 기록 → 최신 실측**, `ez-bench results latest`, `GET /api/v1/results/latest`에서 완료된 Harbor 원본을 조회합니다. 기본 필터는 순정 프로필과 네이티브 기본 추론 강도입니다. 최신 실행에 유효 표본이 없으면 통과율은 `null`(화면의 —)이고 경고가 남습니다. 이전 성공으로 대체하지 않습니다. 등록 버전과 실행 버전이 다르면 불일치, `0.0.0`은 미확인으로 표시합니다. [결과 규격과 합성 예시](docs/results-v1.md)에서 조건·버전·분모를 확인하세요.

### 4. 실행 간 비교

```bash
# 같은 타깃 ID를 실행 시각 순으로 추적
uv run ez-bench compare RUN_A RUN_B --target lab-pi --require-complete
# ID가 바뀌었거나 다른 하네스라면 실행마다 타깃을 지정
uv run ez-bench compare RUN_A RUN_B --pick RUN_A:old-pi --pick RUN_B:new-pi
uv run ez-bench report RUN_A --compare RUN_B -o /tmp/compare.html
```

웹 **실행 비교**에서 공통 과제와 각 실행의 전체 과제를 전환할 수 있습니다. `GET /api/compare-runs?run_id=RUN_A&run_id=RUN_B`는 JSON을, 같은 조건의 `GET /api/compare-runs/report.html`은 단일 HTML을 반환합니다. 여러 타깃 중 하나만 비교할 때는 `target_id`, 실행별로 직접 선택할 때는 `pick=RUN_A:old-pi&pick=RUN_B:new-pi`를 사용합니다.

### 5. 웹 대시보드 실행 (PC & 모바일 Tailnet)

```bash
# 로컬 PC 전용
uv run ez-bench serve --host 127.0.0.1 --port 8785

# 사내망 / Tailnet 모바일 접속 (신뢰된 사설망 내부에서만 사용)
uv run ez-bench serve --host 0.0.0.0 --port 8785

# Tailscale HTTPS 프록시(tailnet only) 선택 등록
sudo tailscale serve --bg --https=8785 http://127.0.0.1:8785
```

대시보드에서 **타깃 관리**를 열면 독립 네이티브 설정, OpenAI 호환 서버, OpenCode 무료 모델과 ez-code Provider 연결을 선택할 수 있습니다. **실사용 통계**에서 집계 기간과 Provider·모델 기준을 바꿀 수 있습니다. **새 실행**에서 타깃별 여러 모델을 추가하고 과제 수, 실행 시간과 사전 진단 결과를 확인하세요. **실행 기록**에서 이전 실행의 별도 재분석본과 시도별 상세 내용을 열 수 있습니다.

서버로 제출한 실행을 CLI에서도 제어할 수 있습니다. 기본 서버 주소는 `http://127.0.0.1:8785`입니다.

```bash
ez-bench run --server http://127.0.0.1:8785 --mode mock -t local:pi -p sanity
ez-bench status --q sanity --json
ez-bench pause RUN_ID
ez-bench resume RUN_ID
ez-bench cancel RUN_ID
ez-bench rename RUN_ID '실행 환경 점검'
ez-bench matrix RUN_ID
ez-bench events RUN_ID --limit 50
ez-bench trials RUN_ID --status failed
ez-bench trace TRIAL_ID --attempt 1 --offset 0 --limit 200
ez-bench reanalyze LEGACY_RUN_ID
```

`ez-bench delete RUN_ID`는 확인 후 완료·실패·취소된 실행의 DB 기록을 삭제합니다. 트레이스 파일과 HTML 리포트는 보존됩니다. 계측, 제어 방식과 복구 절차는 [아키텍처](docs/architecture.md)를 참고하세요.

v0.2.0 실행은 기존 판정으로 조회할 수 있습니다. 진단이 필요한 v1·v2 기록은 별도 사본으로 재분석하세요. 배포본 설치와 전환·복구 절차는 [사용자 단위 운영 배포](docs/deployment.md)를 참고하세요.

## 데이터 저장과 보안

- 모든 런타임 데이터(SQLite DB, 마스킹된 JSONL 트레이스, Harbor 트라이얼 로그, 데이터셋 캐시, HTML 리포트)는 소스 저장소 밖 `~/.local/share/ez-bench`(또는 `EZ_BENCH_DATA_DIR`)에 저장됩니다.
- 설정 파일은 `~/.config/ez-bench/targets.yaml`(또는 `EZ_BENCH_CONFIG_DIR`)을 사용합니다.
- 보안 정책과 비밀값 마스킹 규칙은 [SECURITY.md](SECURITY.md)를 확인하세요.

## 라이선스

[MIT License](LICENSE)

웹 번들에 포함한 Pretendard Variable은 [SIL OFL 1.1](web/public/Pretendard-OFL.txt)을 따릅니다. 라이브러리의 라이선스는 빌드 결과에 `third-party-licenses.txt`로 포함합니다.
