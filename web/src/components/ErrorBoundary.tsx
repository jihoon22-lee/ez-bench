import { Component, type ErrorInfo, type ReactNode } from "react";

interface Props {
  children: ReactNode;
  scope?: "app" | "page";
}

interface State {
  error: Error | null;
}

export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(_error: Error, _info: ErrorInfo) {
    // Keep UI failure isolated without crashing the rest of the shell.
  }

  reset = () => {
    this.setState({ error: null });
  };

  render() {
    const { error } = this.state;
    if (!error) return this.props.children;
    const isApp = this.props.scope === "app";
    return (
      <section className="panel" role="alert">
        <div className="panel-head spread">
          <h2>화면 표시 중 오류가 발생했습니다</h2>
        </div>
        <div className="stack">
          <div className="alert error">
            <div>{error.message || "예기치 않은 렌더링 오류입니다."}</div>
          </div>
          <div className="row">
            <button className="primary" onClick={this.reset}>
              다시 시도
            </button>
            {isApp ? (
              <button onClick={() => window.location.reload()}>
                페이지 새로고침
              </button>
            ) : (
              <a
                className="btn"
                href="#/overview"
                onClick={this.reset}
              >
                개요로 이동
              </a>
            )}
          </div>
        </div>
      </section>
    );
  }
}
