# 기여 가이드 (Contributing)

`ez-bench`는 실전 코딩·에이전트 벤치마크를 공정하고 재현 가능하게 비교하기 위한 오픈소스 도구입니다. PR을 올리기 전에 [AGENTS.md](AGENTS.md)의 개발 지침을 먼저 확인해 주세요.

## 로컬 개발 환경

개발에는 Python 3.12+, `uv`, Bun, Node.js 22.12+ 및 Docker가 필요합니다.

```bash
make setup
make build
make lint
make test
make check-docs
(cd web && bunx playwright install --only-shell chromium)
make test-ui
```

`make test`는 Docker E2E와 Vitest를 포함합니다. `make test-ui`는 별도 임시 데이터·프로필과 모의 서버로 1440×900, 390×844 화면을 점검합니다. `EZ_BENCH_TEST_PORT`로 테스트 전용 포트(기본 19875)를, `EZ_BENCH_SCREENSHOTS`로 캡처 저장 위치(기본 `web/screenshots/`)를 지정합니다. 실행 중인 서버를 재사용하지 않습니다.

## PR 체크리스트

1. **사용자 프로필 불변**: 테스트는 `tmp_path` 또는 격리된 `EZ_BENCH_DATA_DIR`/`EZ_BENCH_CONFIG_DIR`에서 실행합니다.
2. **하네스 공정성 유지**: 새 하네스 어댑터(`src/ez_bench/adapters/harness.py`)를 추가할 때는 `stock` 순정 격리 플래그와 단일 모델 고정 정책을 명시하고 단위 테스트를 추가합니다.
3. **비밀값 마스킹**: 트레이스·로그·오류 경로에 자격증명이 노출되지 않도록 `redaction.py`를 거치는지 테스트로 검증합니다.
4. **CDN 0 유지**: `web/` 프런트엔드나 `report.py` 정적 HTML 리포트에 외부 CDN 링크를 추가하지 않습니다.
5. **검증 기록**: 기능 마일스톤이나 프로토콜 변경 시 `ROADMAP.md`에 검증 결과와 한계를 함께 기록합니다.
