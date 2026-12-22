# 개발 지침

## 제품 방향과 범위

- `ez-bench`는 실제 서빙 모델(사내 모델·로컬 모델·무료/상용 모델)과 코딩 에이전트 하네스(`opencode`, `pi`, `omp` 등)의 결합 성능을 **공정하고 재현 가능하게** 측정하는 독립 벤치마크 플랫폼이다.
- `ez-code`와는 저장소·릴리스·보안 경계를 분리한다. `ez-code`의 `providers.json`과 실행 중인 Daemon API는 **읽기 전용**으로만 참조하며, `ez-code` 인스턴스 파일과 사용자의 OpenCode·Pi·OMP·Codex 프로필, 전역 도구 설치, 셸 설정은 개발·실행·테스트 과정에서 절대 수정하지 않는다.
- 벤치마크 실행은 Harbor(`harbor-framework/harbor`) Docker 격리 샌드박스를 기본으로 사용한다. 컨테이너 내부에서는 외부 인터넷으로 CLI 패키지를 내려받지 않고, 호스트의 검증된 ELF 바이너리를 오프라인 주입해 "실제로 사용하는 하네스 버전 그대로" 측정한다.
- 하네스 공정성을 최우선 원칙으로 삼는다.
  - 기본 프로필은 `stock`(순정 격리: 사용자 스킬·플러그인·확장·MCP 제외, 모델/인증 정의만 최소 스테이징)이며, 체감 성능 비교를 위한 `user`(실사용 스냅샷) 프로필은 명시적 옵션으로만 선택한다.
  - `omp`의 보조 역할 모델(`--smol`, `--slow`, `--plan`)과 보조 서비스(`--offline`, `--no-prewalk`, `--no-judge`, `--no-spotlight`)는 `pin_single_model=true` 기본값으로 대상 모델에 고정해 다른 모델 혼입을 차단한다.
  - 각 하네스의 고유 기본 도구(편집기·서브에이전트 등)는 유지해 하네스 자체의 실력을 정직하게 비교하고, `thinking` 강도는 실행 설정에 명시적으로 기록한다.
- 인프라 장애(`infra_*`: 429, 5xx, 인증/TLS, 프록시, 컨테이너 오류)와 모델/하네스 실패(`model_*`: 테스트 불통과, 편집 오류, 턴 루프, 타임아웃)는 반드시 분리 집계하며, 인프라 오류만 선택 재실행(`retry --infra-only`)할 수 있어야 한다.
- 웹 대시보드와 정적 HTML 리포트는 **외부 CDN에 의존하지 않으며(CDN 0)**, 모든 UI·통계·실행 제어 기능은 CLI와 100% 동등하게 동작해야 한다.

## 보안과 데이터 격리

- 런타임 SQLite DB, JSONL 트레이스, Harbor 트라이얼 로그, 데이터셋 캐시, 에어갭 번들, API 키·토큰·인증서·계정명은 **소스 저장소 밖에**(`~/.local/share/ez-bench` 또는 `EZ_BENCH_DATA_DIR`) 둔다.
- `targets.yaml`에는 API 키나 비밀 토큰 원문을 저장하지 않고 환경변수 이름(`api_key_env`, `allow_env`)만 기록한다.
- 저장소·DB·SSE 이벤트·JSONL 트레이스·오류 메시지에 기록되는 모든 문자열과 헤더는 `redaction.py`를 거쳐 Bearer/Basic 토큰, API 키, JWT, 쿠키, URL 자격증명을 자동 마스킹한다.
- 사내 모델이나 비용·인증이 필요한 실모델 벤치마크 실행은 사용자의 명시적 요청 또는 승인 하에만 수행한다. 자동 테스트는 격리된 임시 디렉터리(`tmp_path`)와 모의 서버/로컬 오프라인 태스크로 실행한다.

## 개발과 검증

- 변경 후 반드시 Python 린트(`ruff check`), 전체 테스트(`pytest`, Docker 환경에서는 Harbor 오프라인 E2E 포함), 웹 타입 검사·프로덕션 빌드(`tsc --noEmit && vite build`), 문서·버전·CDN-0 검증(`scripts/check-release-docs.py`)을 실행한다.
- Harbor 공식 데이터셋 ID와 버전은 추측하지 않고 공식 레지스트리에서 확인된 값으로 고정한다(`catalog.py`, `docs/benchmarks.md`).
- 프런트엔드 경험이나 대시보드 레이아웃을 바꾸는 마일스톤은 격리된 실행 환경에서 데스크톱·모바일 스크린샷과 콘솔 오류 0건·외부 CDN 요청 0건·가로 넘침 0px를 확인한 뒤 다음 단계로 진행한다.
- 백그라운드 서버나 컨테이너를 정리할 때는 대상 PID·컨테이너 ID를 확인해 관련 프로세스만 안전하게 종료한다.

## Phase별 PR과 릴리스

- 기능 추가·구조 변경은 최신 `main`에서 브랜치를 만들어 구현, 테스트, `ROADMAP.md` 검증 기록을 하나의 PR로 검토한다.
- 버전을 올릴 때는 `pyproject.toml`, `src/ez_bench/__init__.py`, `web/package.json`, `release-notes/vX.Y.Z.md`, `ROADMAP.md`의 버전을 일치시키고 `scripts/check-release-docs.py` 통과를 확인한다.
- 릴리스 태그(`vX.Y.Z`)는 최신 `main` 커밋의 CI(Python 테스트, Harbor Docker E2E, 웹 빌드·CDN 0 검증)가 모두 성공한 뒤 게시한다.
