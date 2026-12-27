"""Chronological run comparison with an explicit, content-matched task cohort."""

from collections import defaultdict
from dataclasses import dataclass

from pydantic import BaseModel, Field

from ez_bench.models import (
    AdapterSnapshot,
    CellStats,
    PairwiseComparison,
    RunRecord,
    RunStatus,
    TargetSpec,
    TrialRecord,
)
from ez_bench.stats import (
    TaskKey,
    aggregate_cell,
    complete_outcomes,
    correct_multiple_tests,
    is_evaluated,
    outcomes,
    paired_result,
    task_key,
)
from ez_bench.storage import BenchStore


class Observation(BaseModel):
    """Only public run and target attributes. No profile paths or credentials."""

    run_id: str
    run_name: str
    captured_at: str
    position: int
    target_id: str
    target_name: str
    series: str
    profile: str
    pin_single_model: bool
    thinking: str | None
    source: str
    metrics_version: int
    reanalysis_of: str | None
    harness_versions: list[str]
    adapter_snapshot: AdapterSnapshot | None = None
    provider_version: str | None
    binary_digest: str | None
    config_digest: str | None
    timeout_policy: str
    min_timeout_sec: float | None
    max_timeout_sec: float | None
    networks: list[str]
    datasets: list[str]
    repeats: int
    strict_metering: bool
    overall: CellStats
    common: CellStats | None = None
    delta: PairwiseComparison | None = None
    reference: str | None = None


class RunComparison(BaseModel):
    run_ids: list[str]
    benchmark_id: str
    balanced_tasks: int = 0
    require_complete: bool = False
    common_tasks: int
    union_tasks: int
    exclusions: dict[str, int]
    warnings: list[str]
    points: list[Observation]
    changes: list[str] = Field(default_factory=list)


@dataclass
class _Group:
    run: RunRecord
    target: TargetSpec
    trials: list[TrialRecord]
    position: int

    def cell(self, rows: list[TrialRecord], scope: str) -> CellStats:
        return aggregate_cell(
            target_id=self.target.id,
            target_name=self.target.name,
            benchmark_id=scope,
            trials=rows,
            strict_metering=self.run.guardrails.strict_metering,
            repeats=self.run.repeats,
        )


def _groups(
    store: BenchStore, run_ids: list[str], target_ids: list[str], picks: list[str], scope: str
) -> list[_Group]:
    if len(set(run_ids)) < 2 or len(set(run_ids)) != len(run_ids):
        raise ValueError("서로 다른 실행을 두 개 이상 선택하세요.")
    runs = []
    for rid in run_ids:
        run = store.get_run(rid)
        if not run:
            raise ValueError("선택한 실행 기록이 없습니다.")
        runs.append(run)
    selected = {}
    for value in picks:
        rid, sep, target = value.partition(":")
        if not sep or not target or rid not in run_ids or rid in selected:
            raise ValueError("실행별 타깃은 RUN_ID:TARGET_ID 형식으로 하나씩 선택하세요.")
        selected[rid] = target
    if selected and (target_ids or set(selected) != set(run_ids)):
        raise ValueError("타깃 직접 비교 시 각 실행에서 하나씩 선택하세요.")
    result = []
    for pos, run in enumerate(
        sorted(runs, key=lambda r: (r.started_at or r.created_at, r.created_at, r.id)), 1
    ):
        snapshots = {t.id: t for t in run.targets_snapshot}
        groups: dict[str, list[TrialRecord]] = defaultdict(list)
        for t in store.list_trials(
            run.id, benchmark_id=None if scope == "ALL" else scope, include_blobs=False
        ):
            if selected and t.target_id != selected[run.id]:
                continue
            if target_ids and t.target_id not in target_ids:
                continue
            groups[t.target_id].append(t)
        if not groups:
            raise ValueError(f"{run.id} · 선택한 타깃 또는 벤치마크 결과가 없습니다.")
        for tid, rows in sorted(groups.items()):
            target = snapshots.get(tid) or TargetSpec(
                id=tid, name=tid, harness=rows[0].harness, model=rows[0].model
            )
            result.append(_Group(run, target, rows, pos))
    if set(target_ids) - {g.target.id for g in result}:
        raise ValueError("선택한 타깃이 없습니다.")
    return result


def _cohort(groups: list[_Group]) -> tuple[set[TaskKey], dict[str, int]]:
    """Reject ambiguous identities even when the human-readable name is the same."""
    rows: dict[tuple[str, str], list[TrialRecord]] = defaultdict(list)
    counts = defaultdict(int)
    for group in groups:
        seen = set()
        for t in group.trials:
            name = t.benchmark_id, t.task_id
            rows[name].append(t)
            if is_evaluated(t):
                seen.add(name)
        for name in seen:
            counts[name] += 1
    included = set()
    exclusions = defaultdict(int)
    for name, trials in rows.items():
        ids = {task_key(t) for t in trials}
        versions = {t.dataset_version for t in trials if t.dataset_version}
        if counts[name] != len(groups):
            exclusions["not_evaluated"] += 1
        elif any(not t.task_checksum for t in trials):
            exclusions["unknown_checksum"] += 1
        elif len(ids) != 1 or len(versions) > 1:
            exclusions["data_mismatch"] += 1
        else:
            included.update(ids)
    return included, dict(exclusions)


def _changed(points: list[Observation], groups: list[_Group], common: set[TaskKey]) -> list[str]:
    labels = {
        "profile": "프로필",
        "pin_single_model": "보조 모델 고정",
        "thinking": "추론 강도",
        "source": "실행 방식",
        "metrics_version": "계측 버전",
        "harness_versions": "하네스 버전",
        "provider_version": "Provider 버전",
        "binary_digest": "실행 파일",
        "config_digest": "설정 지문",
        "timeout_policy": "시간 정책",
        "networks": "네트워크",
        "datasets": "데이터셋 버전",
        "repeats": "반복 횟수",
        "strict_metering": "계측 정책",
    }
    # Compare longitudinal changes within a series. Two stable but different
    # harnesses in every run do not constitute a version change.
    labels.update(model="모델", harness="하네스")
    changes = []
    for field, label in labels.items():
        values = defaultdict(set)
        for point in points:
            owner = point.overall if field in ("model", "harness") else point
            values[point.series].add(str(getattr(owner, field)))
        if any(len(v) > 1 for v in values.values()):
            changes.append(label)
    snapshots = defaultdict(list)
    for point in points:
        snapshots[point.series].append(point.adapter_snapshot)
    for records in snapshots.values():
        present = [a for a in records if a]
        if present and len(present) != len(records):
            changes.append("어댑터 기록 유무")
        if len({a.version for a in present}) > 1:
            changes.append("어댑터 버전")
        if len({a.model_dump_json(exclude={"version"}) for a in present}) > 1:
            changes.append("어댑터 옵션")
    budgets = defaultdict(set)
    images = defaultdict(set)
    resources = defaultdict(set)
    for point, group in zip(points, groups, strict=True):
        for t in group.trials:
            if task_key(t) in common:
                budgets[point.series, task_key(t)].add(t.effective_timeout_sec)
                images[point.series, task_key(t)].add(t.observed_image or t.image_digest)
                resources[point.series, task_key(t)].add((t.cpu_limit, t.memory_limit_bytes))
    if any(len(v) > 1 for v in budgets.values()):
        changes.append("과제별 시간 한도")
    if any(len(v) > 1 for v in resources.values()):
        changes.append("컨테이너 CPU·메모리 제한")
    if any(len(v) > 1 for v in images.values()):
        changes.append("이미지 지문")
    return list(dict.fromkeys(changes))


def compare_runs(
    store: BenchStore,
    run_ids: list[str],
    target_ids: list[str] | None = None,
    benchmark_id: str | None = None,
    picks: list[str] | None = None,
    require_complete: bool = False,
) -> RunComparison:
    """Show all aggregates, then pair only evaluated tasks with a matching digest."""
    scope = benchmark_id or "ALL"
    groups = _groups(store, run_ids, target_ids or [], picks or [], scope)
    runs = {g.run.id: g.run for g in groups}
    common, exclusions = _cohort(groups)
    total = len(common) + sum(exclusions.values())
    warnings = []
    if any(r.diagnostic_of for r in runs.values()):
        warnings.append("실패 과제만 선택한 재평가가 있어 짝비교를 생략합니다.")
        exclusions["diagnostic"] = len(common)
        common = set()
    if len({r.execution_mode for r in runs.values()}) > 1:
        warnings.append("실행 방식이 달라 공통 과제 통계와 짝비교를 생략했습니다.")
        exclusions["mixed_execution"] = len(common)
        common = set()
    if len({r.reanalysis_of or r.id for r in runs.values()}) < len(runs):
        warnings.append("같은 실행에서 나온 기록이 포함돼 독립된 측정으로 비교할 수 없습니다.")
        exclusions["same_origin"] = len(common)
        common = set()
    if any(r.status != RunStatus.COMPLETED for r in runs.values()):
        warnings.append("완료되지 않은 실행이 포함됩니다. 평가가 끝난 과제만 반영합니다.")
    if any(g.target.adapter_snapshot and g.target.adapter_snapshot.has_extra_args for g in groups):
        warnings.append("추가 인수의 내용은 비교하지 않습니다. 기록된 옵션만으로 완전한 재현이 어렵습니다.")
    if any(t.adapter_status == "changed" for g in groups for t in g.trials):
        warnings.append("계획과 다른 어댑터로 실행한 시도가 있습니다. 트라이얼별 옵션을 확인하세요.")
    if any(g.run.metrics_version < 2 or any(t.metrics_version < 2 for t in g.trials) for g in groups):
        warnings.append("v1 계측이 포함됩니다. 턴과 토큰을 비교하기 전에 원본을 재분석하세요.")
    if any(not t.dataset_version for g in groups for t in g.trials):
        warnings.append("데이터셋 버전 미기록 과제는 내용 지문으로 일치 여부를 확인합니다.")
    if any(not g.target.binary_digest or not g.target.config_digest for g in groups):
        warnings.append("실행 파일 또는 설정 지문을 확인할 수 없는 타깃이 있습니다.")
    full = set(common)
    if len({g.run.repeats for g in groups}) > 1:
        full.clear()
    for g in groups:
        full.intersection_update(complete_outcomes(g.trials, g.run.repeats))
    if full != common:
        warnings.append(f"반복 횟수 또는 유효 표본이 다릅니다. 동일 반복 충족 {len(full)}/{len(common)}개")
        if require_complete:
            exclusions["incomplete_repeats"] = len(common) - len(full)
            common = full
    if 0 < len(common) < 5:
        warnings.append("공통 과제 표본이 작아 관측한 차이를 일반화하기 어렵습니다.")
    if not common:
        warnings.append("비교 가능한 공통 과제가 없어 각 실행의 전체 수치만 표시합니다.")
    if not picks and len({frozenset(g.target.id for g in groups if g.run.id == rid) for rid in runs}) > 1:
        warnings.append("실행마다 타깃 구성이 다릅니다. 서로 다른 타깃 ID는 직접 선택해서 비교하세요.")
    pinned = next((g.run for g in groups if g.run.baseline), None)
    if pinned:
        warnings.append("고정한 기준 실행과 비교합니다. 기준 실행이 없는 시리즈는 첫 실행을 사용합니다.")
    baseline = {}
    points = []
    for group in sorted(groups, key=lambda g: bool(pinned and g.run.id != pinned.id)):
        r, t = group.run, group.target
        samples = [tr for tr in group.trials if task_key(tr) in common]
        limits = [tr.effective_timeout_sec for tr in group.trials if tr.effective_timeout_sec is not None]
        point = Observation(
            run_id=r.id,
            run_name=r.name,
            position=group.position,
            captured_at=r.started_at or r.created_at,
            target_id=t.id,
            target_name=t.name,
            series="선택 타깃" if picks else t.id,
            profile=r.profile_mode,
            pin_single_model=r.pin_single_model,
            thinking=t.thinking_level or r.thinking_level,
            source=r.execution_mode,
            metrics_version=r.metrics_version,
            reanalysis_of=r.reanalysis_of,
            harness_versions=sorted({tr.harness_version for tr in group.trials if tr.harness_version}),
            provider_version=t.provider_version,
            adapter_snapshot=t.adapter_snapshot,
            binary_digest=t.binary_digest,
            config_digest=t.config_digest,
            timeout_policy=r.guardrails.timeout_policy,
            min_timeout_sec=min(limits, default=None),
            max_timeout_sec=max(limits, default=None),
            networks=sorted({tr.network_policy for tr in group.trials}),
            datasets=sorted({f"{tr.benchmark_id}@{tr.dataset_version or '?'}" for tr in group.trials}),
            repeats=r.repeats,
            strict_metering=r.guardrails.strict_metering,
            overall=group.cell(group.trials, scope),
            common=group.cell(samples, scope) if samples else None,
        )
        if samples:
            if point.series in baseline:
                ref, original = baseline[point.series]
                point.reference = ref.run_id
                point.delta = paired_result(
                    outcomes(samples),
                    original,
                    label_a=f"{r.id}:{t.id}",
                    label_b=f"{ref.run_id}:{ref.target_id}",
                    scope=scope,
                    repeated=r.repeats > 1 or ref.repeats > 1,
                )
            else:
                baseline[point.series] = point, outcomes(samples)
        points.append(point)
    points.sort(key=lambda p: p.position)
    correct_multiple_tests([p.delta for p in points if p.delta])
    return RunComparison(
        balanced_tasks=len(full),
        require_complete=require_complete,
        run_ids=list(runs),
        benchmark_id=scope,
        common_tasks=len(common),
        union_tasks=total,
        exclusions=exclusions,
        warnings=warnings,
        points=points,
        changes=_changed(points, groups, common),
    )
