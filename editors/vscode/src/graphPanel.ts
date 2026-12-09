import * as crypto from "node:crypto";
import * as vscode from "vscode";
import { buildGraphWebviewHtml, parseBlockingMermaid } from "./graphRender";

/**
 * Manages the singleton offline Webview panel displaying AsyncVet's
 * inter-procedural blocking call graph.
 */
export class BlockingGraphPanel implements vscode.Disposable {
  public static readonly viewType = "asyncvet.blockingGraphPanel";

  private panel: vscode.WebviewPanel | undefined;
  private disposables: vscode.Disposable[] = [];
  private currentMermaid = "";
  private currentTitle = "AsyncVet Blocking Call Graph";
  private onRefreshCallback: (() => Promise<string>) | undefined;
  private isDisposed = false;

  public show(
    mermaid: string,
    title: string,
    onRefresh: () => Promise<string>
  ): void {
    if (this.isDisposed) {
      return;
    }

    this.currentMermaid = mermaid;
    this.currentTitle = title;
    this.onRefreshCallback = onRefresh;

    if (this.panel) {
      this.panel.title = title;
      this.render();
      this.panel.reveal(vscode.ViewColumn.Beside, false);
      return;
    }

    const panel = vscode.window.createWebviewPanel(
      BlockingGraphPanel.viewType,
      title,
      vscode.ViewColumn.Beside,
      {
        enableScripts: true,
        localResourceRoots: [],
      }
    );

    this.panel = panel;
    this.disposables.push(
      panel.onDidDispose(() => {
        this.cleanupPanel();
      }),
      panel.webview.onDidReceiveMessage((message: unknown) => {
        void this.handleMessage(message);
      })
    );

    this.render();
  }

  private render(): void {
    if (!this.panel) {
      return;
    }
    const nonce = crypto.randomBytes(16).toString("base64");
    const parsed = parseBlockingMermaid(this.currentMermaid);
    this.panel.webview.html = buildGraphWebviewHtml(parsed, {
      title: this.currentTitle,
      nonce,
      cspSource: this.panel.webview.cspSource,
    });
  }

  private async handleMessage(message: unknown): Promise<void> {
    if (!message || typeof message !== "object") {
      return;
    }
    const msgType = (message as { type?: unknown }).type;

    if (msgType === "refresh") {
      if (!this.onRefreshCallback || !this.panel) {
        return;
      }
      try {
        const refreshedMermaid = await this.onRefreshCallback();
        if (this.isDisposed || !this.panel) {
          return;
        }
        this.currentMermaid = refreshedMermaid;
        this.render();
      } catch (err: unknown) {
        const reason = err instanceof Error ? err.message : String(err);
        void vscode.window.showErrorMessage(
          `AsyncVet: Failed to refresh blocking call graph: ${reason}`
        );
      }
      return;
    }

    if (msgType === "copyMermaid") {
      try {
        await vscode.env.clipboard.writeText(this.currentMermaid);
        void vscode.window.showInformationMessage(
          "AsyncVet: Copied Mermaid blocking call graph to clipboard."
        );
      } catch (err: unknown) {
        const reason = err instanceof Error ? err.message : String(err);
        void vscode.window.showErrorMessage(
          `AsyncVet: Failed to copy Mermaid graph: ${reason}`
        );
      }
    }
  }

  private cleanupPanel(): void {
    this.panel = undefined;
    while (this.disposables.length > 0) {
      const d = this.disposables.pop();
      d?.dispose();
    }
  }

  public dispose(): void {
    if (this.isDisposed) {
      return;
    }
    this.isDisposed = true;
    const activePanel = this.panel;
    this.cleanupPanel();
    activePanel?.dispose();
  }
}
