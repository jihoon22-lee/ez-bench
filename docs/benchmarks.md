# 벤치마크 카탈로그 및 프리셋 (Benchmarks)

## 1. 6대 벤치마크 + 내장 Sanity

모든 외부 데이터셋 식별자는 Harbor 0.31.0 공식 `registry.json`에서 확인된 고정 버전을 사용합니다.

| ID | 이름 | Harbor 공식 데이터셋 | 추정 태스크 수 | 핵심 측정 영역 |
|---|---|---|---:|---|
| `ez-sanity` | ez-bench Local Sanity (내장) | `local:ez-sanity` | 3 | 어댑터·사내 인증·프록시·채점기 2~5분 사전 검증 |
| `terminal-bench` | Terminal-Bench 2.0 | `terminal-bench@2.0` | 89 | 셸·빌드·디버깅·환경 복구 자율 에이전트 핵심 변별력 |
| `aider-polyglot` | Aider Polyglot | `aider-polyglot@1.0` | 225 | 6개 언어(C++·Go·Java·JS·Python·Rust) 구현 및 편집 정확도 |
| `swebench-verified` | SWE-bench Verified | `swebench-verified@1.0` | 500 | Python 대형 오픈소스 저장소 버그 수정·회귀 검증 |
| `swebench-multilingual` | SWE-bench Multilingual | `swebench_multilingual@1.0` | 300 | Go·TS·Rust·Java·C++·Ruby·PHP 다언어 저장소 버그 수정 |
| `swebench-pro` | SWE-bench Pro | `swebenchpro@1.0` | 731 | 데이터 오염 내성이 강한 최신·고난도 엔터프라이즈 이슈 |
| `featurebench` | FeatureBench | `featurebench@1.0` | 200 | 스펙 기반 신규 기능 설계·멀티파일 구현 |
| `livecodebench` | LiveCodeBench v6 | `livecodebench@6.0` | 100 | 오염 방지 최신 알고리즘 문제(원천 코딩력 기준선) |

## 2. 5단 실행 프리셋

| 프리셋 | 목적 | 기본 구성 | 반복 |
|---|---|---|---:|
| `sanity` | 새 모델·하네스 연결 점검 | `ez-sanity` (3문제) | 1회 |
| `balanced` | 주간/릴리스별 실전 비교 (변동성 포함) | `terminal-bench` 30 + `aider-polyglot` 40 | 2회 |
| `precision` | 도입 의사결정용 정밀 검증 (6대 벤치 층화) | 6대 벤치 합계 ~120문제 | 1회 |
| `deep` | 야간·주말 초정밀 검증 (분산·McNemar 유의성) | 6대 벤치 대형/전수 ~480문제 | 3회 |
| `custom` | 개별 벤치 풀셋 · 특정 태스크 집중 재현 | 사용자 지정 | 1~10회 |

## 3. 결정적 층화 샘플링 (`sampling.py`)

부분 실행(`balanced`, `precision`, `custom --max-tasks`) 시 단순 앞부분 자르기를 쓰면 특정 언어나 카테고리에 편향됩니다. `ez-bench`는 각 태스크의 `task.toml` `[metadata]`(`language`, `category`, `difficulty`, `repo`) 또는 태스크 이름 접두사로부터 층화 버킷을 생성한 뒤 고정 시드(`seed=42`) SHA-256 정렬 + 라운드 로빈으로 추출합니다.

- 예: `aider-polyglot@1.0`에서 12문제를 추출하면 C++·Go·Java·JavaScript·Python·Rust 각 2문제씩 항상 동일한 12문제가 선택되어 서로 다른 시점의 실행 간에도 공정한 쌍대 비교가 가능합니다.

## 4. 폐쇄망 사전 캐싱 및 에어갭 반입

```bash
# 온라인 / 프록시 머신에서 데이터셋(및 선택적 Docker 이미지) 사전 캐싱
uv run ez-bench prefetch terminal-bench
uv run ez-bench prefetch aider-polyglot --pull-images

# 에어갭 반입용 단일 .tar.gz 번들 생성 (SHA-256 매니페스트 포함)
uv run ez-bench bundle export /tmp/ez-bench-bundle.tar.gz \
  -b ez-sanity -b terminal-bench -b aider-polyglot

# 폐쇄망 머신에서 가져오기
uv run ez-bench bundle import /tmp/ez-bench-bundle.tar.gz
```
