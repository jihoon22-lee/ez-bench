## 변경 요약

- 무엇을 왜 변경했는지 핵심을 1~3줄로 정리합니다.

## 검증 내역

- [ ] `uv run ruff check src tests scripts` 통과
- [ ] `uv run pytest -v` (Harbor Docker E2E 포함) 통과
- [ ] `cd web && bun run build` 통과 (외부 CDN 요청 0건)
- [ ] `python3 scripts/check-release-docs.py` 통과
- [ ] 사용자 프로필(`~/.config/opencode`, `~/.pi/agent`, `~/.omp/agent`) 및 `ez-code` 인스턴스 미변경 확인
- [ ] 로그·트레이스·예제에 비밀값/토큰 미포함 확인
- [ ] (UI 변경 시) 데스크톱·모바일 스크린샷 및 가로 넘침 `0px` 확인
- [ ] (릴리스/마일스톤 변경 시) `ROADMAP.md`에 검증 결과와 한계 기록
