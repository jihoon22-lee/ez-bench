# 사용자 단위 운영 배포

[서비스 예시](../examples/ez-bench.service)는 Linux 사용자 systemd에서 동작한다. 기본 주소는 `127.0.0.1:8785`다. 이 애플리케이션에는 사용자 인증 계층이 없으며 실행 API가 로컬 Docker와 데이터에 접근한다. 다른 장치에서 접속할 때는 신뢰하는 사설망으로 접근 범위를 제한한다.

## 디렉터리

- `~/.local/share/ez-bench/releases/v0.2.0/`에 전체 릴리스 아카이브의 내용을 풀고 해당 버전의 `.venv`를 둔다.
- `~/.local/share/ez-bench/current`는 활성 버전 디렉터리를 가리키는 심볼릭 링크다.
- DB, 캐시, 트레이스와 설정은 기존 경로를 유지한다. 버전 디렉터리를 바꿔도 그대로 사용할 수 있다.

## 설치와 확인

GitHub 릴리스에서 전체 아카이브와 `SHA256SUMS`를 내려받는다. 아카이브에 포함된 wheel도 릴리스의 체크섬과 대조한다. 새 버전의 디렉터리에서 다음 명령으로 잠긴 의존성과 배포본을 설치한다.

```bash
uv sync --frozen --no-dev --no-install-project
uv pip install --python .venv/bin/python --no-deps dist/ez_bench-0.2.0-py3-none-any.whl
.venv/bin/ez-bench --help
```

실행 중인 서버와 다른 포트에서 임시 `EZ_BENCH_DATA_DIR`과 `EZ_BENCH_CONFIG_DIR`을 사용해 `/api/health`와 웹 자산을 확인한다. 운영 DB에 두 서버를 동시에 연결하지 않는다.

## 전환과 복구

- `ez-bench status`로 실행 중·대기 중·일시정지 상태의 작업을 확인한다. 실행 중인 작업이 있으면 정상 종료를 기다린다. 배포 직전에 포트와 프로세스 소유자를 다시 확인한다.
- 이전 서버를 내린 뒤 SQLite의 온라인 백업 기능이나 `.backup`으로 DB를 별도 보존한다. WAL이 활성화된 파일은 DB 본체만 복사하면 최신 쓰기가 누락될 수 있다.
- `current`를 새 버전으로 전환하고 사용자 서비스 파일을 `~/.config/systemd/user/ez-bench.service`에 둔다. ez-code 인스턴스를 선택할 때는 해당 서비스에만 `Environment=EZ_CODE_INSTANCE_ROOT=%h/.local/share/ez-code-dev`와 같이 설정한다. 키와 토큰은 유닛에 기록하지 않는다.
- 처음 설치할 때는 `systemctl --user daemon-reload`와 `systemctl --user enable --now ez-bench.service`를 사용한다. 기존 서비스는 작업이 끝난 것을 확인한 뒤 재시작한다. `systemctl --user status ez-bench.service`, `/api/health`, `/api/runs`, `/api/ez-code/status`로 버전과 기록을 검증한다.
- 문제가 있으면 새 실행을 시작하기 전에 서버를 내리고 `current`를 검증한 이전 버전으로 되돌린다. DB는 새 버전에서 쌓인 데이터까지 따로 보존하고 호환성을 확인한 뒤에만 복구한다. 프로필, 캐시와 트라이얼 원본은 그대로 둔다.
