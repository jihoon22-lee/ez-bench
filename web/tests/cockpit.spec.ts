import { test as base, expect, type Page } from "@playwright/test";
import { join } from "node:path";

const out = process.env.EZ_BENCH_SCREENSHOTS || "screenshots";
const test = base.extend<{ monitor: void }>({
  monitor: [
    async ({ page, baseURL, context }, use) => {
      const violations: string[] = [];
      function listen(p: Page) {
        p.on("console", (msg) => {
          if (msg.type() === "error") violations.push(msg.text());
        });
        p.on("pageerror", (err) => violations.push(err.message));
      }
      listen(page);
      context.on("page", listen);
      await context.route("**/*", (route) => {
        const url = new URL(route.request().url());
        if (
          !["data:", "blob:"].includes(url.protocol) &&
          url.origin !== baseURL
        ) {
          violations.push("external " + url.origin);
          return route.abort();
        }
        return route.continue();
      });
      await use();
      expect(violations).toEqual([]);
    },
    { auto: true },
  ],
});

async function capture(page: Page, view: string) {
  await page.evaluate(() => document.fonts.ready);
  const overflow = await page.evaluate(
    () =>
      Math.max(
        document.body.scrollWidth,
        document.documentElement.scrollWidth,
      ) - window.innerWidth,
  );
  expect(overflow, "가로 넘침 · " + view).toBe(0);
  await page.screenshot({
    path: join(out, view + "-" + page.viewportSize()!.width + ".png"),
    animations: "disabled",
  });
}

test("실시간 개요, 다크·라이트 테마, 이벤트와 실행 설정", async ({
  page,
  isMobile,
}) => {
  await page.goto("/");
  await expect(page.getByText("진행 중인 트라이얼")).toBeVisible();
  await expect(page.locator(".score-row")).toHaveCount(3);
  const elapsed = page.locator(".live-row time").first();
  const t = await elapsed.innerText();
  await expect(elapsed).not.toHaveText(t);
  await capture(page, "overview");
  await page.getByRole("button", { name: "라이트 모드" }).click();
  if (isMobile) {
    await page.getByRole("button", { name: "메뉴 열기" }).click();
    await expect(page.locator("aside")).toBeVisible();
    await capture(page, "drawer");
    await page.keyboard.press("Escape");
  } else {
    await page.getByRole("button", { name: "메뉴 접기" }).click();
    await expect(
      page.getByRole("button", { name: "메뉴 펼치기" }),
    ).toBeVisible();
  }
  await capture(page, "light");
  await page.getByRole("link", { name: "상세 보기" }).click();
  await expect(page.getByText("실시간 연결")).toBeVisible();
  await page.getByRole("link", { name: "이벤트", exact: true }).click();
  await expect(page.locator(".event").first()).toBeVisible();
  await page.getByRole("link", { name: "실행 설정", exact: true }).click();
  await expect(page.getByText("실행에 고정된 타깃")).toBeVisible();
  await capture(page, "settings");
});

test("실행 검색, 트라이얼 필터, 시도와 나란히 보기", async ({ page }) => {
  await page.goto("/#/runs");
  await page.getByLabel("실행 검색").fill("코드 편집");
  await expect(page.locator(".run-row")).toHaveCount(1);
  await capture(page, "runs");
  await page.locator(".run-link").first().click();
  await expect(page.getByText("모델 × 하네스")).toBeVisible();
  await capture(page, "metrics");
  const coverage = page.getByRole("columnheader", {
    name: "프록시 완전 / 종료",
  });
  await coverage.evaluate((el) =>
    el.scrollIntoView({ block: "center", inline: "center" }),
  );
  await capture(page, "diagnostics-coverage");
  await page.getByRole("link", { name: "트라이얼", exact: true }).click();
  await page.getByLabel("타깃 필터").selectOption("example-pi");
  await expect(page.locator("tbody tr")).toHaveCount(10);
  await capture(page, "trials");
  await page.getByRole("button", { name: "나란히 보기" }).first().click();
  await expect(page.locator("dialog .inspect")).toHaveCount(3);
  await capture(page, "inspect");
  await page.getByLabel("닫기", { exact: true }).click();
});

test("ez-code 집계, Provider 연결, 데이터셋과 폐쇄망 도구", async ({
  page,
}) => {
  await page.goto("/#/usage");
  await expect(page.getByText("Provider별 사용량")).toBeVisible();
  await page.getByRole("button", { name: "모델별" }).click();
  await page.getByLabel("집계 기간").selectOption("30");
  await expect(page.getByText("모델별 사용량")).toBeVisible();
  await expect(page.getByText("Orion 32B", { exact: true })).toBeVisible();
  await capture(page, "usage");
  await page.getByText("타깃 찾기", { exact: true }).click();
  await expect(page.locator(".target-row")).toHaveCount(6);
  await capture(page, "targets");
  await page.getByRole("button", { name: "연결", exact: true }).first().click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await capture(page, "connect");
  await page.getByText("실행 파일과 처리량").click();
  await page.getByLabel("분당 시작·요청 한도").fill("30");
  await page.getByLabel("분당 토큰 한도").fill("20000");
  await page
    .getByLabel("분당 토큰 한도")
    .evaluate((el) => el.scrollIntoView({ block: "center" }));
  await expect(
    page.getByRole("dialog").getByLabel("닫기", { exact: true }),
  ).toBeInViewport({ ratio: 1 });
  await capture(page, "limits");
  await page.keyboard.press("Escape");
  await page.goto("/#/datasets");
  await expect(page.locator(".dataset").first()).toBeVisible();
  await capture(page, "datasets");
  await page.getByRole("button", { name: "폐쇄망 · 번들" }).click();
  await expect(page.getByText("폐쇄망 도구")).toBeVisible();
  await capture(page, "offline");
});

test("미리보기와 모의 실행, 이름 수정과 삭제", async ({ page }) => {
  await page.goto("/#/new");
  await page.getByLabel("실행 방식").selectOption("mock");
  await page.getByRole("button", { name: "등록 타깃 전체" }).click();
  await expect(page.locator(".plan-total strong")).toHaveText("9");
  await page.getByLabel("OpenCode 모델 선택").selectOption("demo/Nova 14B");
  await expect(page.locator(".plan-total strong")).toHaveText("12");
  await page.getByLabel("타임아웃 정책").selectOption("multiplier");
  await page.getByLabel("배수", { exact: true }).fill("1.25");
  await page.getByLabel("벤치마크별 최대 과제 수").fill("1");
  await expect(page.locator(".plan-total strong")).toHaveText("4");
  await page.getByLabel("실행 이름").fill("임시 브라우저 테스트");
  await page.evaluate(() => window.scrollTo(0, 0));
  await capture(page, "launcher");
  await page.getByRole("button", { name: "모의 실행 시작" }).click();
  await expect(
    page.getByRole("heading", { name: "임시 브라우저 테스트" }),
  ).toBeVisible();
  await expect(page.locator("main .badge.completed")).toBeVisible({
    timeout: 15000,
  });
  await page
    .getByRole("button", { name: "임시 브라우저 테스트 이름 수정" })
    .click();
  await page
    .getByRole("dialog")
    .getByLabel("실행 이름")
    .fill("완료된 임시 검증");
  await page.getByRole("button", { name: "저장", exact: true }).click();
  await page
    .getByRole("button", { name: "완료된 임시 검증 기록 삭제" })
    .click();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "기록 삭제" })
    .click();
  await expect(page).toHaveURL(/#\/runs$/);
  await expect(page.getByText("완료된 임시 검증")).toHaveCount(0);
});

test("긴 실행 이름, 일시정지·재개·취소", async ({ page }) => {
  const created = await page.request.post("/api/runs", {
    data: {
      name: "long-" + "UI".repeat(65),
      target_ids: ["example-pi"],
      preset: "custom",
      benchmarks: ["terminal-bench"],
      execution_mode: "mock",
      repeats: 8,
      max_tasks_per_benchmark: 20,
      guardrails: { default_concurrency: 1 },
    },
  });
  expect(created.ok()).toBeTruthy();
  const { run } = await created.json();
  try {
    await page.goto("/#/runs/" + run.id);
    await page.getByRole("button", { name: "일시정지", exact: true }).click();
    await expect(page.locator("main .badge.paused")).toBeVisible();
    await capture(page, "paused");
    await page.getByRole("button", { name: "재개", exact: true }).click();
    await page
      .getByRole("dialog")
      .getByRole("button", { name: "확인" })
      .click();
    await expect(page.locator("main .badge.running")).toBeVisible();
    await page.getByRole("button", { name: "실행 취소", exact: true }).click();
    await page
      .getByRole("dialog")
      .getByRole("button", { name: "확인" })
      .click();
    await expect(page.locator("main .badge.cancelled")).toBeVisible();
  } finally {
    const current = (
      await (await page.request.get("/api/runs/" + run.id)).json()
    ).run;
    if (["running", "paused", "queued"].includes(current.status))
      await page.request.post("/api/runs/" + run.id + "/cancel");
    await expect
      .poll(async () =>
        (await page.request.delete("/api/runs/" + run.id)).status(),
      )
      .toBe(200);
  }
});

test("독립 모드와 빈 실행 목록", async ({ page }) => {
  await page.route("**/api/targets?*", (r) =>
    r.fulfill({
      json: {
        targets: [],
        ez_code_daemon: {
          connected: false,
          provider_count: 0,
          transport: "standalone",
          features: [],
        },
      },
    }),
  );
  await page.route("**/api/runs?*", (r) =>
    r.fulfill({ json: { runs: [], total: 0 } }),
  );
  await page.goto("/");
  await expect(page.getByText(/아직 실행 기록/)).toBeVisible();
  await capture(page, "empty");
  await page.goto("/#/usage");
  await expect(page.getByText(/실사용 통계는 ez-code/)).toBeVisible();
  await capture(page, "standalone");
});

test("SVG, 분할 Diff, 턴 타임라인과 실패 필터", async ({ page }) => {
  await page.goto("/#/runs?q=" + encodeURIComponent("코드 편집"));
  await page.locator(".run-link").first().click();
  await expect(page.locator("svg.plot")).toHaveCount(6);
  const forest = page.getByRole("img", { name: "통과율과 95% 신뢰구간" });
  await forest.evaluate((s) => s.scrollIntoView({ block: "center" }));
  await capture(page, "forest");
  await page.getByRole("button", { name: "해결당 토큰" }).click();
  await expect(
    page
      .locator(".plot-card small")
      .filter({ hasText: "가로축은 해결당 토큰" }),
  ).toBeVisible();
  await page
    .getByRole("heading", { name: "하네스 세금" })
    .scrollIntoViewIfNeeded();
  await capture(page, "bars");
  await page.getByLabel("실패 포함").check();
  expect(
    await page.locator(".heatmap .failed, .heatmap .infra_error").count(),
  ).toBeGreaterThan(0);
  await page.locator(".heatmap .link").first().click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("button", { name: "변경 Diff" }).click();
  await expect(dialog.locator(".diff-line.add").first()).toBeVisible();
  await dialog.getByRole("button", { name: "분할" }).click();
  await expect(dialog.locator(".diff-pair").first()).toBeVisible();
  await capture(page, "split");
  await dialog.getByRole("button", { name: "턴 타임라인" }).click();
  await dialog.locator(".turn summary").first().click();
  await expect(dialog.locator(".trace-event").first()).toBeVisible();
  await capture(page, "timeline");
  await dialog.getByRole("button", { name: "채점 로그" }).click();
  await expect(dialog.locator("pre").first()).toBeVisible();
});

test("실행 간 공통 과제, 조건별 추이와 오프라인 리포트", async ({ page }) => {
  await page.goto("/#/compare");
  await expect(
    page.getByRole("heading", { name: /공통 과제 10 \/ 10/ }),
  ).toBeVisible();
  await page.getByRole("button", { name: "직접 매칭" }).click();
  await page.getByLabel("코드 편집 성능 비교 타깃").selectOption("example-pi");
  await page.getByLabel("비교 지표").selectOption("avg_duration_sec");
  await expect(page.getByRole("img", { name: "평균 시간 추이" })).toBeVisible();
  await capture(page, "compare");
  await page.getByRole("button", { name: "전체 과제", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "전체 과제 지표" }),
  ).toBeVisible();
  const report = await page
    .getByRole("link", { name: "비교 리포트" })
    .getAttribute("href");
  const run = await page
    .locator(".timeline-list a")
    .first()
    .getAttribute("href");
  await page.goto(report!);
  await expect(page.locator("svg.plot")).toHaveCount(6);
  await capture(page, "comparison-report");
  const path = "/api/runs/" + run!.split("/")[2] + "/report.html";
  const response = await page.request.get(path);
  expect(response.ok()).toBeTruthy();
  const document = await response.text();
  expect(document).not.toMatch(/(?:src|href)\s*=\s*['"]https?:/i);
  await page.goto("about:blank");
  await page.context().setOffline(true);
  await page.setContent(document);
  await expect(page.locator("svg.plot")).toHaveCount(7);
  await expect(page.getByText("실패 분류", { exact: true })).toBeVisible();
  await capture(page, "offline-report");
});

test("채점 무효와 제출 오류, 통과 경고, 버전 미확인", async ({ page }) => {
  await page.goto("/#/runs");
  await page.getByLabel("실행 검색").fill("어댑터 연결 점검");
  await expect(page.locator(".run-row")).toHaveCount(1);
  await page.locator(".run-link").first().click();
  await expect(
    page.getByRole("button", { name: "재분석본 만들기" }),
  ).toBeVisible();
  await page.getByRole("link", { name: "트라이얼", exact: true }).click();
  const dialog = page.getByRole("dialog");
  for (const target of ["omp", "opencode", "pi"]) {
    await page.getByLabel("타깃 필터").selectOption("example-" + target);
    const first = page.locator("tbody tr").first();
    await expect(first).toContainText("경고");
    await first.locator("button.link").press("Enter");
    await expect(dialog.getByText("유효 점수")).toBeVisible();
    if (target === "omp") {
      await expect(dialog).toContainText("RewardFileNotFoundError");
      await expect(dialog).toContainText("solution.cpp:17:9");
      await dialog.getByRole("button", { name: "채점 로그" }).click();
      await expect(dialog).toContainText("make: build stopped");
    } else if (target === "opencode") {
      await expect(dialog.locator(".badge.passed")).toBeVisible();
      await expect(dialog).toContainText("Web Search 승인 필요");
      await expect(dialog).toContainText("nonzero_exit");
    } else {
      await expect(dialog).toContainText("0.0.0 · 미확인");
      await expect(dialog).toContainText("1.2.0");
    }
    await capture(page, "diagnostics-" + target);
    await page.keyboard.press("Escape");
  }
  await page.getByRole("button", { name: "재분석본 만들기" }).click();
  await expect(page.getByRole("link", { name: "원본 열기" })).toBeVisible();
  const id = new URL(page.url()).hash.split("/")[2];
  expect(id).toMatch(/^analysis-/);
  try {
    await page.getByRole("link", { name: "트라이얼", exact: true }).click();
    await page.getByLabel("타깃 필터").selectOption("example-omp");
    await page.locator("tbody tr").nth(1).locator("button.link").click();
    await expect(dialog).toContainText("빌드 실패 · 원인 미상");
    await expect(dialog).not.toContainText("컴파일 오류");
    await capture(page, "diagnostics-replay");
  } finally {
    await page.goto("about:blank");
    expect((await page.request.delete("/api/runs/" + id)).ok()).toBeTruthy();
  }
});

test("최신 실측의 정확한 필터와 무효 점수", async ({ page }) => {
  const model = "lab/테스트 모델/A+#";
  const params = {
    profile: "stock",
    provider_id: "lab-pi",
    harness: "pi",
    model,
    thinking: "high",
    benchmark_id: "ez-sanity",
  };
  await page.route("**/api/v1/results/latest?*", async (route) => {
    const req = new URL(route.request().url());
    const selected = Object.fromEntries(req.searchParams);
    if (!selected.model) {
      expect(selected).toEqual({ profile: "stock" });
      return route.fulfill({ json: { api_version: 1, results: [] } });
    }
    expect(selected).toEqual(params);
    const sample = {
      ...params,
      run_id: "run-abc",
      finished_at: "2026-01-01T00:00:00+00:00",
      dataset_version: "1.0",
      task_count: 1,
      repeats: 1,
      pin_single_model: true,
      timeout_policy: "task_default",
      strict_metering: true,
      provider_version: "1.2.3",
      harness_versions: ["0.0.0"],
      version_status: "unknown",
      passed_trials: 0,
      evaluated_trials: 0,
      infra_error_trials: 1,
      pass_rate: null,
      wilson_low: null,
      wilson_high: null,
      avg_ttft_ms: null,
      avg_tokens_per_sec: null,
      tokens_per_solved: null,
      avg_duration_sec: null,
      tool_error_rate: null,
      edit_error_rate: null,
      complete_trials: 0,
      proxy_complete_trials: 1,
      harness_complete_trials: 1,
      termination_counts: { unknown: 1 },
      warnings: [
        "build_failed",
        "small_sample",
        "verifier_invalid",
        "version_unknown",
      ],
    };
    const zero = {
      ...sample,
      run_id: "run-def",
      provider_version: "1.2.2",
      harness_versions: ["1.2.2"],
      version_status: "match",
      task_count: 5,
      evaluated_trials: 5,
      infra_error_trials: 0,
      pass_rate: 0,
      wilson_low: 0,
      wilson_high: 0.4345,
      avg_ttft_ms: 224,
      avg_duration_sec: 24,
      avg_tokens_per_sec: 12.5,
      tool_error_rate: 0,
      edit_error_rate: 0,
      complete_trials: 5,
      proxy_complete_trials: 5,
      harness_complete_trials: 5,
      termination_counts: { completed: 5 },
      warnings: [],
    };
    return route.fulfill({ json: { api_version: 1, results: [sample, zero] } });
  });
  await page.goto("/#/runs");
  await page.getByRole("button", { name: "최신 실측" }).click();
  await expect(page.getByText("조건에 맞는 실측이 없습니다.")).toBeVisible();
  const form = page.locator("form").filter({ hasText: "결과 조회" });
  await form.getByLabel("Provider ID").fill(params.provider_id);
  await form.getByLabel("하네스").selectOption("pi");
  await form.getByLabel("모델 ID").fill(model);
  await form.getByLabel("추론 강도").fill(params.thinking);
  await form.getByLabel("벤치마크 ID").fill(params.benchmark_id);
  await form.getByRole("button").press("Enter");
  await expect(page.getByText("통과율 —", { exact: true })).toBeVisible();
  await expect(page.getByText(/빌드 실패 · 원인 미상/)).toBeVisible();
  await expect(page.getByText("통과율 0%", { exact: true })).toBeVisible();
  await expect(page.locator(".latest-cards")).not.toContainText("small_sample");
  await page
    .getByRole("heading", { name: "조합별 최신 실측" })
    .evaluate((el) => el.scrollIntoView({ block: "start" }));
  await capture(page, "latest-search");
  for (const summary of await page.getByText("조건과 계측").all())
    await summary.click();
  await page
    .getByText("조건과 계측")
    .first()
    .evaluate((el) => el.scrollIntoView({ block: "center" }));
  await capture(page, "latest-results");
  await expect(
    page.getByRole("link", { name: "실행 열기", exact: true }).first(),
  ).toHaveAttribute("href", "#/runs/run-abc");
});

test("느린 연동 목록이 독립 실행 설정을 막지 않음", async ({ page }) => {
  let resume!: () => void;
  const waiting = new Promise<void>((resolve) => {
    resume = resolve;
  });
  await page.route("**/api/targets?*", async (route) => {
    if (
      new URL(route.request().url()).searchParams.get("independent") !== "true"
    )
      await waiting;
    return route.fulfill({
      json: {
        targets: [
          {
            id: "local:pi",
            name: "Pi (local CLI)",
            model: "demo/local",
            harness: "pi",
            available_models: ["demo/local"],
            variants: {},
            source: "cli",
            linked: false,
          },
        ],
        ez_code_daemon: {
          transport: "disabled",
          connected: false,
          provider_count: 0,
          features: [],
        },
      },
    });
  });
  try {
    await page.goto("/#/new");
    await expect(page.getByText(/로컬 CLI · local:pi/)).toBeVisible();
    await capture(page, "standalone-launch");
  } finally {
    resume();
  }
});

test("조합별 실사용·벤치와 수동 매핑, 쌍 필터", async ({ page }) => {
  const model = "lab/테스트 모델/A+#";
  const seen: string[] = [];
  await page.route("**/api/ez-code/usage?*", async (route) => {
    const url = new URL(route.request().url());
    const response = await route.fetch();
    const data = await response.json();
    if (url.searchParams.get("by") === "provider_model") {
      seen.push(url.search);
      for (const g of data.groups)
        if (g.providerId === "pi" && g.modelId === model)
          g.benchmarks = [
            {
              run_id: "run-sample",
              finished_at: "2026-01-01T00:00:00+00:00",
              harness: "pi",
              profile: "stock",
              thinking: data.benchmark_filter.thinking,
              benchmark_id: "ez-sanity",
              dataset_version: "1.0",
              provider_version: "1.2.0",
              harness_versions: ["0.0.0"],
              version_status: "unknown",
              task_count: 3,
              repeats: 1,
              evaluated_trials: 3,
              infra_error_trials: 0,
              pass_rate: 0,
              avg_tokens_per_sec: 15.5,
              avg_ttft_ms: 572,
              tokens_per_solved: null,
              warnings: ["small_sample", "version_unknown"],
            },
          ];
    }
    await route.fulfill({ json: data });
  });
  await page.goto("/#/usage");
  await page.getByRole("button", { name: "조합별" }).press("Enter");
  await expect(page.locator(".usage-pair")).toHaveCount(3);
  await expect(
    page.getByText("알 수 없는 모델", { exact: true }),
  ).toBeVisible();
  await expect(page.getByText("27 추정", { exact: true })).toBeVisible();
  await expect(page.getByText("통과율 0%", { exact: true })).toBeVisible();
  await page
    .locator(".usage-pair")
    .first()
    .evaluate((el) => el.scrollIntoView({ block: "center" }));
  await capture(page, "usage-pairs");
  expect(seen.length).toBe(1);
  await page.getByText(/과거 Provider 수동 매핑/).click();
  await page.getByLabel("과거 Provider ID").fill("previous-pi");
  await page.getByLabel("이동할 타깃").selectOption("ezcode:pi");
  await page.getByRole("button", { name: "매핑 추가" }).press("Enter");
  const remove = page.getByRole("button", { name: "previous-pi 매핑 해제" });
  await expect(remove).toBeVisible();
  await capture(page, "usage-mapping");
  await expect(page.getByText(/수동 매핑 → ezcode:pi/)).toBeVisible();
  await remove.click();
  await expect(remove).toHaveCount(0);
  const form = page.locator("form").filter({ hasText: "조건 적용" });
  await form.getByLabel("Provider ID").fill("pi");
  const apply = form.getByRole("button", { name: "조건 적용" });
  await expect(apply).toBeDisabled();
  await form.getByLabel("모델 ID").fill(model);
  await form.getByLabel("벤치 추론 강도").fill("high");
  await apply.click();
  await expect(page.locator(".usage-pair")).toHaveCount(1);
  const link = page.getByRole("link", { name: "실행 설정", exact: true });
  await expect(link).toHaveAttribute(
    "href",
    "#/new?" +
      new URLSearchParams({ target: "ezcode:pi", model, thinking: "high" }),
  );
  await form.evaluate((el) => el.scrollIntoView({ block: "center" }));
  await capture(page, "usage-filter");
  await link.click();
  await expect(page.getByLabel("추론 강도", { exact: true })).toHaveValue(
    "high",
  );
});

test("실행 링크는 카탈로그를 기다리고 해시 변경을 다시 검증한다", async ({
  page,
}) => {
  const model = "lab/테스트 모델/A+#";
  const link =
    "#/new?" +
    new URLSearchParams({ target: "ezcode:pi", model, thinking: "high" });
  let starts = 0;
  page.on("request", (r) => {
    if (new URL(r.url()).pathname === "/api/runs" && r.method() === "POST")
      starts++;
  });
  await page.route("**/api/targets?*", async (route) => {
    if (
      new URL(route.request().url()).searchParams.get("independent") !== "true"
    )
      await new Promise((resolve) => setTimeout(resolve, 350));
    return route.continue();
  });
  await page.goto("/" + link);
  await expect(page.locator(".pick.selected")).toHaveCount(1);
  await expect(page.locator(".pick.selected")).toContainText(model);
  await expect(page.getByLabel("추론 강도", { exact: true })).toHaveValue(
    "high",
  );
  await expect(
    page.getByRole("combobox", { name: "프로필", exact: true }),
  ).toHaveValue("stock");
  await page
    .locator(".pick.selected")
    .evaluate((el) => el.scrollIntoView({ block: "center" }));
  await capture(page, "launch-link");
  await page.getByRole("button", { name: "실행 확인", exact: true }).click();
  await expect(page.getByRole("dialog")).toContainText("실모델 실행 확인");
  await page.keyboard.press("Escape");
  await page.goto("/" + link.replace("high", "low"));
  await expect(page.getByLabel("추론 강도", { exact: true })).toHaveValue(
    "low",
  );
  await page.goto("/" + link + "&model=wrong");
  await expect(page.getByRole("alert")).toContainText("중복");
  await expect(
    page.getByRole("button", { name: "실행 확인", exact: true }),
  ).toHaveCount(0);
  await capture(page, "launch-rejected");
  await page.goto("/" + link.replace("high", "unsupported"));
  await expect(page.getByRole("alert")).toContainText("추론 강도");
  expect(starts).toBe(0);
});

test("구형 사용량에서는 기존 두 차원만 제공하고 독립 모델 직접 입력 유지", async ({
  page,
}) => {
  await page.route("**/api/targets?*", async (route) => {
    const response = await route.fetch();
    const data = await response.json();
    data.ez_code_daemon.features = ["usage-ledger", "usage-performance-v1"];
    await route.fulfill({ json: data });
  });
  const id = "synthetic-independent";
  const response = await page.request.post("/api/targets", {
    data: {
      id,
      name: "독립 예제",
      model: "demo/base",
      harness: "pi",
      executable: "/bin/true",
    },
  });
  expect(response.ok()).toBeTruthy();
  try {
    await page.goto("/#/usage");
    await expect(page.getByText("Provider별 사용량")).toBeVisible();
    await expect(page.getByRole("button", { name: "조합별" })).toHaveCount(0);
    await page.getByRole("button", { name: "모델별" }).click();
    await expect(page.getByText("모델별 사용량")).toBeVisible();
    await page.goto("/#/new?target=" + id + "&model=demo%2Fcustom");
    await expect(page.getByRole("alert")).toContainText(
      "등록되어 있지 않습니다",
    );
    await page.goto("/#/new?target=" + id + "&model=demo%2Fbase");
    const input = page.getByLabel("모델 직접 입력");
    await input.fill("demo/custom");
    await input.press("Enter");
    await expect(page.locator(".pick.selected")).toContainText("demo/custom");
  } finally {
    await page.goto("about:blank");
    expect((await page.request.delete("/api/targets/" + id)).ok()).toBeTruthy();
  }
});

test("어댑터 기본 옵션과 재개 시도 상태", async ({ page }) => {
  await page.goto(
    "/#/new?" +
      new URLSearchParams({
        target: "ezcode:omp",
        model: "demo/Orion 32B",
        thinking: "high",
      }),
  );
  const adapter = page.locator(".preview .adapter-options");
  await adapter.locator("summary").press("Enter");
  await expect(adapter).toContainText("--offline");
  await expect(adapter).toContainText(
    "--smol <target> --slow <target> --plan <target>",
  );
  await expect(adapter).not.toContainText("/tmp");
  await adapter.evaluate((el) => el.scrollIntoView({ block: "center" }));
  await capture(page, "adapter-preview");
  await page.route("**/api/runs/*/trials/*/trace?*", async (route) => {
    const response = await route.fetch();
    const data = await response.json();
    data.trial.adapter_status = "changed";
    data.trial.metrics.tool_errors = 1;
    data.trial.adapter_snapshot = {
      version: 1,
      profile: "stock",
      pin_single_model: true,
      proxy: true,
      offline: true,
      has_extra_args: true,
      options: [
        "--print",
        "--mode",
        "json",
        "--no-session",
        "--agent-dir",
        "<isolated>",
        "--model",
        "<target>",
        "--no-extensions",
      ],
    };
    Object.assign(data.trial.diagnostics, {
      repeated_tool_name_errors: 1,
      delegation_calls: 0,
      harness_usage_samples: 2,
      proxy_usage_samples: 2,
    });
    await route.fulfill({ json: data });
  });
  await page.goto("/#/runs");
  await page.getByLabel("실행 검색").fill("코드 편집");
  await expect(page.locator(".run-row")).toHaveCount(1);
  await page.locator(".run-link").first().click();
  await page.getByRole("link", { name: "트라이얼", exact: true }).click();
  await page.getByLabel("타깃 필터").selectOption("example-pi");
  await page.locator("tbody tr").first().locator("button.link").press("Enter");
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("이름이 중복된 도구 호출 오류");
  await expect(dialog).toContainText("계획과 다름");
  await dialog.locator(".adapter-options summary").press("Enter");
  await expect(dialog).toContainText("추가 인수 사용");
  await dialog
    .locator(".adapter-options")
    .evaluate((el) => el.scrollIntoView({ block: "center" }));
  await capture(page, "adapter-attempt");
  await page.keyboard.press("Escape");
});

test("다중 강도 템플릿과 원본 과제 복제", async ({ page }, info) => {
  const title = "회귀 검증 " + info.project.name;
  await page.goto("/#/new");
  await page.getByLabel("실행 방식").selectOption("mock");
  await page.getByRole("button", { name: "등록 타깃 전체" }).click();
  await page.getByLabel("추론 강도", { exact: true }).first().fill("low, high");
  await expect(page.locator(".plan-total strong")).toHaveText("12");
  await page.locator("summary").filter({ hasText: "실험 템플릿" }).click();
  await page.getByLabel("템플릿 이름").fill(title);
  await page.getByRole("button", { name: "템플릿 저장" }).click();
  await page.getByRole("link", { name: title, exact: true }).click();
  await expect(page.locator(".plan-total strong")).toHaveText("12");
  await expect(
    page.getByRole("button", { name: "템플릿 덮어쓰기" }),
  ).toBeVisible();
  await expect(
    page.getByLabel("추론 강도", { exact: true }).first(),
  ).toHaveValue("low, high");
  await capture(page, "template");
  await page.getByRole("button", { name: "모의 실행 시작" }).click();
  await expect(page.locator("main .badge.completed")).toBeVisible({
    timeout: 15000,
  });
  const runId = new URL(page.url()).hash.split("/")[2];
  expect(runId).toMatch(/^run-[a-f0-9]+$/);
  try {
    await page.getByRole("link", { name: "조건 복제" }).click();
    await expect(page.getByText(/과제와 순서 고정/)).toBeVisible();
    await expect(page.locator(".plan-total strong")).toHaveText("12");
    await capture(page, "clone");
  } finally {
    expect((await page.request.delete("/api/runs/" + runId)).ok()).toBe(true);
    expect(
      (
        await page.request.delete("/api/templates/" + encodeURIComponent(title))
      ).ok(),
    ).toBe(true);
  }
});

test("즐겨찾기와 기준, 태그 필터를 실행 기록에 반영", async ({ page }) => {
  await page.goto("/#/runs");
  await page.getByLabel("실행 검색").fill("코드 편집 성능 비교");
  await expect(page.locator(".run-row")).toHaveCount(1);
  const edit = page.getByRole("button", {
    name: "코드 편집 성능 비교 이름 수정",
  });
  await edit.click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("태그").fill("workstation, cli");
  await dialog.getByLabel("즐겨찾기").check();
  await dialog.getByLabel("비교 기준으로 고정").check();
  await capture(page, "organize-run");
  await dialog.getByRole("button", { name: "저장" }).click();
  await page.getByLabel("즐겨찾기만").check();
  await page.getByLabel("태그 필터").fill("workstation");
  await expect(page.locator(".run-row")).toContainText("#workstation");
  await expect(page.locator(".run-row")).toContainText("기준");
  await capture(page, "favorites");
  await edit.click();
  await dialog.getByLabel("태그").clear();
  await dialog.getByLabel("즐겨찾기").uncheck();
  await dialog.getByLabel("비교 기준으로 고정").uncheck();
  await dialog.getByRole("button", { name: "저장" }).click();
  await expect(page.locator(".run-row")).toHaveCount(0);
});

test("100건씩 조회하고 필터를 바꾸면 첫 페이지로 돌아갑니다", async ({
  page,
}) => {
  const request = page.request;
  const created = await request.post("/api/runs?autostart=false", {
    data: {
      name: "목록 페이지 테스트",
      target_ids: ["example-pi"],
      preset: "custom",
      benchmarks: ["terminal-bench"],
      execution_mode: "mock",
      repeats: 8,
      max_tasks_per_benchmark: 20,
    },
  });
  expect(created.ok()).toBe(true);
  const id = (await created.json()).run.id;
  const path = "/api/runs/" + id;
  const calls: URL[] = [];
  page.on("request", (req) => {
    const url = new URL(req.url());
    if (url.pathname === path + "/trials") calls.push(url);
  });
  try {
    await page.goto("/#/runs/" + id + "/trials");
    const rows = page.locator("tbody tr");
    await expect(rows).toHaveCount(100);
    await expect(page.getByText("1 / 2", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: "다음", exact: true }).click();
    await expect(rows).toHaveCount(60);
    await expect(page.getByText("2 / 2", { exact: true })).toBeVisible();
    await page.getByLabel("트라이얼 정렬").selectOption("duration");
    await expect(page.getByText("1 / 2", { exact: true })).toBeVisible();
    await expect(rows).toHaveCount(100);
    await page.getByLabel("과제 검색", { exact: true }).fill("task-001");
    await expect(rows).toHaveCount(8);
    await expect(
      page.getByRole("button", { name: "다음", exact: true }),
    ).toHaveCount(0);
    expect(calls.some((url) => url.searchParams.get("offset") === "100")).toBe(
      true,
    );
    expect(calls.every((url) => url.searchParams.get("limit") === "100")).toBe(
      true,
    );
    await capture(page, "page-filter");
  } finally {
    await page.goto("about:blank");
    expect((await request.post(path + "/cancel")).ok()).toBeTruthy();
    expect((await request.delete(path)).ok()).toBeTruthy();
  }
});
