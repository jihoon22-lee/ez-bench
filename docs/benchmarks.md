# 벤치마크 카탈로그 및 프리셋 (Benchmarks)

## 1. 7종 벤치마크 + 내장 Sanity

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
| `precision` | 도입 의사결정용 정밀 검증 (7종 벤치 층화) | 7종 벤치 합계 ~120문제 | 1회 |
| `deep` | 야간·주말 초정밀 검증 (분산·과제별 짝비교) | 7종 벤치 대형/전수 ~480문제 | 3회 |
| `custom` | 개별 벤치 풀셋 · 특정 태스크 집중 재현 | 사용자 지정 | 1~10회 |

## 3. 결정적 층화 샘플링 (`sampling.py`)

부분 실행(`balanced`, `precision`, `custom --max-tasks`) 시 단순 앞부분 자르기를 쓰면 특정 언어나 카테고리에 편향됩니다. `ez-bench`는 각 태스크의 `task.toml` `[metadata]`(`language`, `category`, `difficulty`, `repo`) 또는 태스크 이름 접두사로부터 층화 버킷을 생성한 뒤 고정 시드(`seed=42`) SHA-256 정렬 + 라운드 로빈으로 추출합니다.

- 예: `aider-polyglot@1.0`에서 12문제를 추출하면 C++·Go·Java·JavaScript·Python·Rust 각 2문제씩 항상 동일한 12문제가 선택되어 서로 다른 시점의 실행 간에도 공정한 쌍대 비교가 가능합니다.

## 4. 실행 계획과 시간 예산

`ez-bench run --dry-run`과 `POST /api/runs/preview`는 실행과 같은 선택 규칙을 사용하며 Run과 트라이얼을 생성하지 않는다. `--max-tasks`는 벤치마크별 상한이고 `--task-id`는 반복해서 지정한다. 존재하지 않거나 제한에 의해 빠진 명시적 과제는 오류로 알린다. 시간 예상은 같은 타깃·모델·프로필·백엔드에서 각 벤치마크별 3개 이상 원본 표본의 중앙값과 동시 실행 슬롯을 이용한다. 표본이 부족하면 에이전트 예산의 합계만 표시한다.

- 기본 `task_default`는 `task.toml`의 에이전트 제한을 따르며 값이 없으면 카탈로그 기본값을 사용한다.
- `--timeout-policy multiplier --timeout-multiplier 1.5`는 과제별 제한에 배수를 적용한다.
- `--timeout-policy hard_cap --timeout-sec 600`은 과제별 제한과 지정한 초 중 작은 값을 사용한다. 기존 `--timeout-sec` 단독 옵션도 상한으로 해석한다.
- 환경 준비와 채점은 Harbor가 정한 별도 제한을 사용한다. 턴·토큰 기준은 관측 경고다. 같은 계측 프록시에서 동일 업스트림의 생성 요청은 설정된 RPM 간격을 따르고 최근 60초의 관측 토큰이 TPM 이상이면 다음 요청을 대기시킨다. 진행 중인 요청과 미보고 사용량까지 제한하지는 못한다.

```bash
uv run ez-bench run -t my-pi -p custom -b terminal-bench --max-tasks 10 --dry-run
uv run ez-bench run -t my-pi -p custom -b aider-polyglot --task-id polyglot_cpp_spiral-matrix --timeout-policy multiplier --timeout-multiplier 1.5 --dry-run
```

## 5. 폐쇄망 반입과 검증

기본 네트워크는 Harbor의 태스크 정책을 따른다. 컨테이너 안에서 하네스를 설치하지 않는 오프라인 ELF 주입과, 컨테이너 외부 연결을 차단하는 `--offline`을 구분한다.

온라인 준비 호스트에서 데이터셋과 태스크 이미지를 함께 준비한다. 경로는 소스 저장소 밖에 둔다. 전체 외부 스위트의 패키지를 자동 설치하는 작업은 수행하지 않는다.

```bash
uv run ez-bench prefetch aider-polyglot
uv run ez-bench bundle export /tmp/sanity.tar.gz -b ez-sanity --prepare-images
uv run ez-bench bundle export /tmp/cpp.tar.gz -b aider-polyglot --task-id polyglot_cpp_spiral-matrix --prepare-images
```

반입 호스트에서는 신뢰할 수 있는 출처에서 받은 v2 번들을 사용한다. 내보낼 때 출력된 SHA-256을 별도로 전달받아 `--sha256`으로 지정할 수 있다. 압축파일 전체와 매니페스트, 항목별 체크섬, 데이터셋 버전과 이미지 ID를 확인한다. v1 번들은 항목별 무결성 정보가 없어 원본 캐시에서 다시 내보내야 한다.

```bash
uv run ez-bench bundle import /tmp/sanity.tar.gz --sha256 "$SANITY_SHA256"
uv run ez-bench bundle import /tmp/cpp.tar.gz --sha256 "$CPP_SHA256"
uv run ez-bench doctor --offline -b ez-sanity
uv run ez-bench doctor --offline -b aider-polyglot --task-id polyglot_cpp_spiral-matrix
uv run ez-bench run -t my-pi -p sanity --offline --dry-run
```

폐쇄망 실행은 사전 준비한 이미지와 Docker의 `network_mode: none`, `pull_policy: never`를 사용한다. 컨테이너에서는 루프백의 모델 API 주소를 시도별 Unix 소켓에 연결한다. 호스트 프록시가 선택한 모델 서버에 요청하므로 사내망에서 접근하도록 허가된 모델 경로를 사용한다. 실행 이미지에 Bash·Python 3·GNU find·base64가 필요하다. 다중 서비스·단계, 분리 채점, 외부 패키지나 영상 의존성이 확인된 과제는 준비 보류로 표시한다. 정적 의존성 진단만으로 모든 과제의 완전한 폐쇄망 호환성을 보장하지 않는다.

## 6. 조건 복제와 실험 템플릿

실행 상세에서 **조건 복제**를 열면 원본 실행의 과제 순서가 고정된다. 다음 예시는 실제 평가 없이 조합과 실행량만 확인한다.

```bash
ez-bench rerun RUN_ID --dry-run
ez-bench rerun RUN_ID --target local:pi --model demo/model --thinking low --thinking high --dry-run
ez-bench rerun RUN_ID --benchmark terminal-bench --task-id TASK_ID --dry-run
ez-bench templates save weekly RUN_ID
ez-bench templates list
ez-bench templates show weekly
ez-bench rerun --template weekly --dry-run
```

- 기존 실행의 과제 내용 지문 또는 데이터셋 버전이 달라지면 복제 실행을 차단한다. 과거 기록에서 순서가 없으면 벤치마크와 과제 ID로 정렬한다. 타깃을 바꾸면 선택한 타깃 설정을 사용하므로 유지하려는 모델과 추론 강도를 직접 지정한다.
- 새 실행에서 추론 강도를 쉼표로 구분하거나 CLI의 `--target-thinking TARGET=LEVEL`을 반복하면 선택한 모델과 강도의 모든 조합을 별도로 평가한다. `default`는 하네스 기본값이다. 지원하지 않는 조합은 미리보기에서 확인한다.
- 템플릿은 설정 디렉터리의 `templates/`에 YAML로 저장한다. CLI로 기존 실행을 저장하면 과제 목록이 원본 ID에 연결된다. 원본을 삭제하기 전에 웹에서 과제 고정을 풀고 독립 템플릿으로 저장할 수 있다. `templates delete NAME`은 해당 파일만 지운다.
