import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import type { CellStats, TaskMatrixRow } from "../types";
import { Alert, Loading, Panel } from "./UI";
import { SideBySideCompare } from "./SideBySideCompare";

export function Heatmap({
  rows,
  cells,
  id,
}: {
  rows: TaskMatrixRow[];
  cells: CellStats[];
  id: string;
}) {
  const [selected, setSelected] = useState<TaskMatrixRow | null>(null);
  const [q, setQ] = useState("");
  const [onlyFailures, setOnlyFailures] = useState(false);
  const [limit, setLimit] = useState(50);
  const query = useQuery({
    queryKey: ["run", id, "compare-task", selected?.benchmark_id, selected?.task_id],
    queryFn: () =>
      api.compareTask(id, selected!.benchmark_id, selected!.task_id),
    enabled: !!id && !!selected,
  });
  const match = useMemo(
    () => (query.data?.entries ?? []).map((entry) => entry.trial),
    [query.data],
  );
  const filtered = useMemo(() => {
    const term = q.toLowerCase();
    return rows.filter(
      (r) =>
        (!term || r.task_id.toLowerCase().includes(term)) &&
        (!onlyFailures ||
          Object.values(r.targets).some((c) =>
            c.statuses.some((s) => s === "failed" || s === "infra_error"),
          )),
    );
  }, [rows, q, onlyFailures]);
  return (
    <Panel
      title={
        <>
          과제별 결과 <span className="count">{filtered.length}</span>
        </>
      }
      meta={
        <div className="row filters">
          <label className="check">
            <input
              type="checkbox"
              checked={onlyFailures}
              onChange={() => setOnlyFailures(!onlyFailures)}
            />
            실패 포함
          </label>
          <input
            type="search"
            placeholder="과제명 검색"
            aria-label="결과표 과제명 검색"
            value={q}
            onChange={(e) => setQ(e.target.value)}
          />
        </div>
      }
    >
      <div className="table-wrap">
        <table className="heatmap">
          <thead>
            <tr>
              <th>과제</th>
              {cells.map((c) => (
                <th key={c.target_id}>{c.target_name}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {filtered.slice(0, limit).map((r) => (
              <tr key={r.benchmark_id + "/" + r.task_id}>
                <td>
                  <button className="link" onClick={() => setSelected(r)}>
                    {r.task_id}
                  </button>
                  <small>{r.benchmark_id}</small>
                </td>
                {cells.map((c) => {
                  const entry = r.targets[c.target_id];
                  if (!entry) return <td key={c.target_id}>—</td>;
                  const evaluated = entry.statuses.filter(
                    (s) => s === "passed" || s === "failed",
                  ).length;
                  const tone = evaluated
                    ? entry.passed === evaluated
                      ? "passed"
                      : entry.passed
                        ? "partial"
                        : "failed"
                    : entry.infra_errors
                      ? "infra_error"
                      : "pending";
                  return (
                    <td key={c.target_id}>
                      <button
                        className={"heat " + tone}
                        title={c.target_name + " · " + r.task_id}
                        onClick={() => setSelected(r)}
                      >
                        {evaluated ? entry.passed + " / " + evaluated : "—"}
                        {entry.infra_errors > 0 && (
                          <span className="warn">
                            인프라 {entry.infra_errors}
                          </span>
                        )}
                      </button>
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {filtered.length > limit && (
        <button onClick={() => setLimit(limit + 50)}>결과 더 보기</button>
      )}
      <small>
        통과 / 평가 건수입니다. 과제명이나 셀을 누르면 같은 과제의 타깃별 Diff와
        트레이스가 열립니다.
      </small>
      {selected &&
        (query.error ? (
          <Alert>{query.error.message}</Alert>
        ) : match.length ? (
          <SideBySideCompare trials={match} close={() => setSelected(null)} />
        ) : (
          <Loading />
        ))}
    </Panel>
  );
}
