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

## 로컬 성능과 복구 검사

두 스크립트는 자동으로 임시 데이터 디렉터리를 만들고 ez-code 연동을 끕니다. 실제 공급자와 하네스를 호출하지 않습니다.

```bash
uv run python scripts/check-performance.py --check
uv run python scripts/check-endurance.py --seconds 300 --interval 5
```

성능 검사는 6개 실행과 합성 트라이얼 10,000건에서 조회별 첫 응답 시간과 이후 표본의 p50·p95·p99를 기록합니다. 완료 실행 캐시는 준비 호출 뒤 측정하며 최신 실측의 캐시 미적중 항목만 매회 캐시를 비웁니다. 혼합 부하에서는 4개 작업이 각자 1초 간격으로 상태와 이벤트를 기록합니다. 동시에 클라이언트 3개가 매트릭스·목록·최신 실측을 각각 200번 조회하며 한 응답이 끝난 뒤 40ms를 기다립니다. 측정에는 TestClient와 응답 압축 비용이 포함됩니다.

`--check`는 각 항목의 p95와 100건 요약 페이지 크기를 검사합니다. 개발용 워크스테이션 기준으로 최신 실측의 미적중은 800ms, 혼합 부하의 최신 실측은 150ms, 매트릭스와 목록은 각각 200ms, 상태와 이벤트 쓰기는 50ms 이내입니다. 4,320개 트라이얼 중 첫 100건은 압축 해제 후 128KiB 이하여야 합니다. 세부 기준은 스크립트의 `P95_BUDGET_MS`에 있습니다. 다른 환경에서 수치만 기록하려면 `--check`를 생략하세요.

연속 검사는 동일한 앱과 DB에서 모의 실행, 인프라 재시도, 실패 재평가, 취소, 매트릭스와 리포트 조회를 반복합니다. 별도 프로세스가 트라이얼을 저장한 뒤 커밋되지 않은 작업을 남기고 강제 종료하도록 해 SQLite 복구와 파일 잠금 해제를 검사합니다. 누적 결과, 경과 시간과 메모리 사용량은 JSONL로 출력합니다. 최신 실행 24건만 유지해 디스크 사용량을 제한합니다. 24시간을 검사할 때는 `--seconds 86400`을 지정하세요. 프로세스가 정상 종료되고 마지막 행의 `finished`가 참일 때만 실제 경과 시간을 기록합니다.

## PR 체크리스트

1. **사용자 프로필 불변**: 테스트는 `tmp_path` 또는 격리된 `EZ_BENCH_DATA_DIR`/`EZ_BENCH_CONFIG_DIR`에서 실행합니다.
2. **하네스 공정성 유지**: 새 하네스 명세(`src/ez_bench/harnesses.py`)와 실행 어댑터(`src/ez_bench/adapters/harness.py`)를 추가할 때는 `stock` 순정 격리 플래그와 단일 모델 고정 정책을 명시하고 단위 테스트를 추가합니다.
3. **비밀값 마스킹**: 트레이스·로그·오류 경로에 자격증명이 노출되지 않도록 `redaction.py`를 거치는지 테스트로 검증합니다.
4. **CDN 0 유지**: `web/` 프런트엔드나 `report.py` 정적 HTML 리포트에 외부 CDN 링크를 추가하지 않습니다.
5. **검증 기록**: 기능 마일스톤이나 프로토콜 변경 시 `ROADMAP.md`에 검증 결과와 한계를 함께 기록합니다.
