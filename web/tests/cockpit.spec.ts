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
