import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  Activity,
  ChartNoAxesCombined,
  ArrowUpRight,
  Boxes,
  Box,
  ChevronRight,
  CirclePlus,
  Database,
  History,
  LayoutDashboard,
  Menu,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  Sun,
  X,
} from "lucide-react";
import { api } from "./api";
import { pages, route, type Page } from "./lib";
import { useCatalog } from "./data";
import { Alert } from "./components/UI";
import { Overview, Runs } from "./components/Runs";
import { RunDetail } from "./components/RunDetail";
import { RunLauncher } from "./components/RunLauncher";
import { TargetsCatalogView } from "./components/TargetsCatalogView";
import { Datasets } from "./components/Datasets";
import { CompareRuns } from "./components/CompareRuns";
import { Usage } from "./components/Usage";

const icons = {
  overview: LayoutDashboard,
  runs: History,
  compare: ChartNoAxesCombined,
  new: CirclePlus,
  targets: Boxes,
  datasets: Database,
  usage: Activity,
};

function usePreference(key: string, initial: string) {
  const [value, set] = useState(() => localStorage.getItem(key) ?? initial);
  useEffect(() => {
    localStorage.setItem(key, value);
  }, [key, value]);
  return [value, set] as const;
}

export function App() {
  const [url, setUrl] = useState(window.location.hash);
  const { page, id, tab, params } = route(url);
  const [theme, setTheme] = usePreference("bench.theme", "dark");
  const [size, setSize] = usePreference("bench.nav", "full");
  const [drawer, setDrawer] = useState(false);
  const nav = useRef<HTMLElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const health = useQuery({
    queryKey: ["health"],
    queryFn: api.health,
    refetchInterval: 30000,
  });
  const catalog = useCatalog();
  const daemon = catalog.data?.ez_code_daemon;
  const compact = size === "compact";
  const dark = theme === "dark";
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
  }, [theme]);
  useEffect(() => {
    const onHash = () => {
      setUrl(window.location.hash);
      setDrawer(false);
      window.scrollTo({ top: 0 });
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  useEffect(() => {
    document.title =
      (page === "runs" && id ? "실행 상세" : pages[page]) + " · ez-bench";
  }, [page, id]);
  useEffect(() => {
    if (!drawer) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setDrawer(false);
        trigger.current?.focus();
      }
      if (e.key === "Tab") {
        const options = Array.from(
          nav.current!.querySelectorAll<HTMLElement>("a,button"),
        ).filter((e) => e.offsetWidth);
        const [first, last] = [options[0], options.at(-1)];
        if (document.activeElement === last && !e.shiftKey) {
          e.preventDefault();
          first.focus();
        }
        if (document.activeElement === first && e.shiftKey) {
          e.preventDefault();
          last?.focus();
        }
      }
    };
    nav.current?.querySelector("button")?.focus();
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [drawer]);
  const link = (p: Page) => {
    const Icon = icons[p];
    return (
      <a
        key={p}
        className={"nav-link " + p}
        title={pages[p]}
        aria-label={pages[p]}
        aria-current={p === page ? "page" : undefined}
        href={"#/" + p}
        onClick={() => setDrawer(false)}
      >
        <Icon />
        <span>{p === "usage" ? "실사용 통계" : pages[p]}</span>
        {p === "usage" && daemon?.connected && <i className="dot good" />}
      </a>
    );
  };
  const themeButton = (
    <button
      className="icon"
      title={dark ? "라이트 모드" : "다크 모드"}
      aria-label={dark ? "라이트 모드" : "다크 모드"}
      onClick={() => setTheme(dark ? "light" : "dark")}
    >
      {dark ? <Sun /> : <Moon />}
    </button>
  );
  return (
    <div
      className={
        "shell " + (compact ? "compact " : "") + (drawer ? "drawer-open" : "")
      }
    >
      <a
        href="#content"
        className="skip"
        onClick={(e) => {
          e.preventDefault();
          document.getElementById("content")?.focus();
        }}
      >
        본문으로 이동
      </a>
      {drawer && (
        <div className="scrim" aria-hidden onClick={() => setDrawer(false)} />
      )}
      <aside ref={nav} aria-label="메인 메뉴">
        <div className="brand">
          <a href="#/overview" onClick={() => setDrawer(false)}>
            <img src="/mark.svg" alt="" />
            <strong>ez-bench</strong>
          </a>
          <button
            className="icon mobile"
            onClick={() => setDrawer(false)}
            aria-label="메뉴 닫기"
          >
            <X />
          </button>
        </div>
        <a
          className="btn primary create"
          href="#/new"
          title="새 실행"
          aria-label="새 실행"
          onClick={() => setDrawer(false)}
        >
          <Plus />
          <span>새 실행</span>
        </a>
        <nav aria-label="벤치마크">
          <h3>워크스페이스</h3>
          {link("overview")}
          {link("runs")}
          {link("compare")}
          <h3>실행 환경</h3>
          {link("targets")}
          {link("datasets")}
          <h3>ez-code</h3>
          {link("usage")}
        </nav>
        <div className="side-end">
          <a
            className="connect-box"
            href="#/usage"
            onClick={() => setDrawer(false)}
            title="ez-code 상태"
          >
            <div className="spread">
              <strong>ez-code</strong>
              <ArrowUpRight />
            </div>
            <small>
              <i className={"dot " + (daemon?.connected ? "good" : "")} />
              {daemon?.connected
                ? "읽기 전용 연결"
                : daemon?.provider_count
                  ? "정적 카탈로그"
                  : "독립 모드"}
            </small>
          </a>
          <div className="spread version">
            <span>ez-bench {health.data && "v" + health.data.version}</span>
            <button
              className="icon desktop"
              onClick={() => setSize(compact ? "full" : "compact")}
              aria-label={compact ? "메뉴 펼치기" : "메뉴 접기"}
            >
              {compact ? <PanelLeftOpen /> : <PanelLeftClose />}
            </button>
          </div>
        </div>
      </aside>
      <div className="main">
        <header className="topbar">
          <div className="row">
            <button
              className="icon mobile"
              ref={trigger}
              onClick={() => setDrawer(true)}
              aria-expanded={drawer}
              aria-label="메뉴 열기"
            >
              <Menu />
            </button>
            <img className="mobile" alt="ez-bench" src="/mark.svg" />
            <span className="desktop">ez-bench</span>
            <ChevronRight className="desktop" />
            <a href={"#/" + page}>
              {page === "usage" ? "ez-code · " : ""}
              {pages[page]}
            </a>
            {page === "runs" && id && (
              <>
                <ChevronRight />
                <span>상세</span>
              </>
            )}
          </div>
          <div className="row">
            <span className="server">
              <i
                className={
                  "dot " + (health.data?.ok && !health.error ? "good" : "")
                }
              />
              {health.error
                ? "오프라인"
                : health.data
                  ? "서버 연결됨"
                  : "연결 중"}
            </span>
            {health.data?.docker_available && (
              <span className="docker">
                <Box />
                Docker CLI
              </span>
            )}
            {themeButton}
          </div>
        </header>
        <main id="content" tabIndex={-1}>
          <Alert>
            {health.error &&
              "서버에 연결할 수 없습니다. 서버 상태를 확인하세요."}
          </Alert>
          <Alert>{catalog.error?.message}</Alert>
          {page === "overview" && <Overview />}
          {page === "runs" &&
            (!id ? (
              <Runs params={params} />
            ) : (
              <RunDetail key={id} id={id} tab={tab} />
            ))}
          {page === "compare" && <CompareRuns key={url} params={params} />}
          {page === "new" && <RunLauncher key={url} params={params} />}
          {page === "targets" && (
            <TargetsCatalogView key={url} params={params} />
          )}
          {page === "datasets" && <Datasets />}
          {page === "usage" && <Usage />}
        </main>
      </div>
      <nav className="bottom-nav mobile" aria-label="빠른 메뉴">
        {link("overview")}
        {link("runs")}
        {link("new")}
        {link("compare")}
        {link("usage")}
      </nav>
    </div>
  );
}
