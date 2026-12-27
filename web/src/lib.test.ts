import { describe, expect, it } from "vitest";
import { qs } from "./api";
import {
  duration,
  hashRun,
  launchUrl,
  launchError,
  list,
  pct,
  ratio,
  route,
  targetModels,
  timer,
  toggle,
} from "./lib";
import type { TargetSpec } from "./types";
import { freeIds } from "./components/TargetsCatalogView";

describe("계측 표시", () => {
  it("관측되지 않은 값과 0을 구분한다", () => {
    expect(pct(ratio(0, 0))).toBe("—");
    expect(pct(ratio(0, 4))).toBe("0%");
    expect(pct(ratio(1, 3))).toBe("33.3%");
    expect(duration(null)).toBe("—");
  });
  it("오차로 인한 음수를 막고 하루 이상 시간을 표시한다", () => {
    expect(timer(-1200)).toBe("00:00:00");
    expect(timer(25 * 3600000 + 23011)).toBe("25:00:23");
    expect(duration(7261)).toBe("2시간 1분");
  });
});
describe("실행 설정", () => {
  it("모델의 공백과 과제 ID를 보존한다", () => {
    const params = qs({
      model: "pics/PICS LLM",
      target: ["a", "b"],
      offset: 0,
      empty: "",
    });
    const parsed = route("#/new?" + params);
    expect(parsed.params.get("model")).toBe("pics/PICS LLM");
    expect(parsed.params.getAll("target")).toEqual(["a", "b"]);
    expect(parsed.params.has("empty")).toBe(false);
    expect(parsed.params.get("offset")).toBe("0");
    expect(list("abc, abc \n def, ")).toEqual(["abc", "def"]);
    expect(toggle(["a", "b"], "b")).toEqual(["a"]);
  });
  it("기본값과 중복 모델을 제외한다", () => {
    const t = {
      harness: "opencode",
      model: "default",
      available_models: [
        "opencode/demo-free",
        "open/demo",
        "opencode/demo-free",
      ],
    } as TargetSpec;
    expect(targetModels(t)).toEqual(["opencode/demo-free", "open/demo"]);
    expect(freeIds([t])).toEqual(["opencode/demo-free"]);
  });
  it("실행 탭 주소를 복원하고 알 수 없는 경로는 개요로 연다", () => {
    expect(route(hashRun("run-123", "trials"))).toMatchObject({
      page: "runs",
      id: "run-123",
      tab: "trials",
    });
    expect(route("#/constructor").page).toBe("overview");
  });
});

describe("실행 링크 검증", () => {
  const model = "lab/테스트 모델/A+#";
  const t = {
    id: "ezcode:lab-pi",
    ez_code_provider_id: "lab-pi",
    linked: true,
    model,
    available_models: [model],
    variants: { [model]: ["high"] },
    catalog_state: "ready",
  };
  it("식별자를 원문으로 복원하고 기본 강도는 생략한다", () => {
    const params = route(launchUrl(t.id, model, "high")).params;
    expect(params.get("model")).toBe(model);
    expect(launchError(params, [t])).toBeNull();
    expect(launchUrl(t.id, model)).not.toContain("thinking");
    expect(launchError(params, [t, t])).toBeTruthy();
    expect(launchError(params, [{ ...t, linked: false }])).toBeTruthy();
  });
  it("알 수 없는 대상과 강도, 중복·비정상 입력을 거부한다", () => {
    for (const url of [
      launchUrl("missing", model),
      launchUrl(t.id),
      launchUrl(t.id, "wrong"),
      launchUrl(t.id, model, "bad"),
      launchUrl(t.id, model) + "&model=other",
      launchUrl(t.id, model) + "&target=other",
      launchUrl(t.id, model) + "&thinking=high&thinking=high",
      launchUrl(t.id, model) + "&run=true",
      "#/new?target=%GG",
      "#/new?model=x",
    ]) {
      expect(launchError(route(url).params, [t])).toBeTruthy();
    }
  });
  it("기존 독립·등록 타깃 링크를 유지한다", () => {
    for (const id of ["local:pi", "saved"]) {
      const independent = {
        ...t,
        id,
        linked: false,
        ez_code_provider_id: null,
      };
      expect(
        launchError(route(launchUrl(id, model)).params, [independent]),
      ).toBeNull();
      expect(
        launchError(route(launchUrl(id, "unregistered")).params, [independent]),
      ).toBeTruthy();
    }
  });
});

it("loads a recipe from one unambiguous source", () => {
  for (const url of ["source=old", "template=weekly"]) {
    expect(launchError(new URLSearchParams(url), [])).toBeNull();
    expect(
      launchError(new URLSearchParams(url + "&target=other"), []),
    ).toBeTruthy();
  }
});
