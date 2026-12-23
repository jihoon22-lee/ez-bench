# 보안 정책 (Security Policy)

## 지원 버전

| 버전 | 보안 업데이트 지원 |
|---|---|
| `v0.2.x` | 지원 |
| `v0.1.x` | 지원 |

## 설계상 보안 원칙

1. **비밀값 비저장 및 자동 마스킹**: `ez-bench`는 `targets.yaml`에 API 키 원문을 저장하지 않으며(`api_key_env`·`allow_env` 이름만 기록), SQLite DB·JSONL 트레이스·SSE 이벤트·프록시 로그 저장 시 `src/ez_bench/redaction.py`가 Authorization/Cookie 헤더, Bearer/API 키 패턴, JWT, URL 자격증명을 마스킹합니다.
2. **사용자 프로필 및 `ez-code` 읽기 전용 접근**: 호스트의 OpenCode·Pi·OMP 프로필과 `ez-code` `providers.json`은 읽기 전용으로만 참조하고, 컨테이너 내부의 임시 경로(`/tmp/ez-bench-profile`)로 복사한 뒤 실행 종료 시 폐기합니다.
3. **컨테이너 격리 및 CDN 0**: 벤치마크 태스크는 Docker 컨테이너 안에서 실행되며, 웹 대시보드와 단일 정적 HTML 리포트는 외부 CDN 리소스를 불러오지 않습니다.
4. **네트워크 노출 주의**: 기본 바인딩은 `127.0.0.1`입니다. 모바일 접속 등을 위해 `--host 0.0.0.0`을 사용할 때는 신뢰된 Tailnet/사설망 내부에서만 노출하거나 `tailscale serve`(tailnet only)를 사용하세요.

## 취약점 제보

보안 취약점이나 비밀값 마스킹 누락을 발견한 경우 공개 이슈에 민감한 로그·키를 첨부하지 마시고 GitHub Security Advisory(Private Vulnerability Reporting)를 통해 제보해 주세요.
