/**
 * UI-02: `<insight-ask>` Web Component for non-React hosts. One self-contained ES module
 * (React, vega and the styles bundled) that the host serves itself: no CDN.
 *
 *   <script type="module" src="/static/insight-ask.js"></script>
 *   <insight-ask endpoint="/insights" locale="hi-IN" dir="rtl" stream></insight-ask>
 *
 * Attributes: endpoint, locale, dir, stream, initial-question, conversation-id.
 * Properties: messages (Partial<Messages>), transport (Transport), renderChart.
 * Events (bubbling, composed): `insightflow:answer` (detail = AskResponse),
 * `insightflow:error` (detail = { code, message }).
 * Theme: set --if-* custom properties on the element or any ancestor (UI-05).
 */
import { createRoot, type Root } from "react-dom/client";

import type { ChartRenderer } from "./chart.js";
import type { Messages } from "./i18n.js";
import { InsightAsk, type InsightAskProps } from "./InsightAsk.js";
import css from "./styles.css";
import type { Transport } from "./transport.js";

const ATTRS = ["endpoint", "locale", "dir", "stream", "initial-question", "conversation-id"] as const;

export class InsightAskElement extends HTMLElement {
  static readonly observedAttributes = ATTRS;
  #root: Root | null = null;
  #messages: Partial<Messages> | undefined;
  #transport: Transport | undefined;
  #renderChart: ChartRenderer | undefined;

  get messages(): Partial<Messages> | undefined {
    return this.#messages;
  }
  set messages(v: Partial<Messages> | undefined) {
    this.#messages = v;
    this.#render();
  }
  get transport(): Transport | undefined {
    return this.#transport;
  }
  set transport(v: Transport | undefined) {
    this.#transport = v;
    this.#render();
  }
  get renderChart(): ChartRenderer | undefined {
    return this.#renderChart;
  }
  set renderChart(v: ChartRenderer | undefined) {
    this.#renderChart = v;
    this.#render();
  }

  connectedCallback(): void {
    if (this.#root) return;
    const shadow = this.shadowRoot ?? this.attachShadow({ mode: "open" });
    if ("adoptedStyleSheets" in shadow && typeof CSSStyleSheet !== "undefined" && "replaceSync" in CSSStyleSheet.prototype) {
      const sheet = new CSSStyleSheet();
      sheet.replaceSync(css);
      shadow.adoptedStyleSheets = [sheet];
    } else {
      const style = document.createElement("style");
      style.textContent = css;
      shadow.appendChild(style);
    }
    const mount = document.createElement("div");
    shadow.appendChild(mount);
    this.#root = createRoot(mount);
    this.#render();
  }

  disconnectedCallback(): void {
    const root = this.#root;
    this.#root = null;
    // Unmount after the current task so a move within the document does not lose state twice.
    queueMicrotask(() => root?.unmount());
  }

  attributeChangedCallback(): void {
    this.#render();
  }

  #render(): void {
    if (!this.#root) return;
    const dir = this.getAttribute("dir");
    const props: InsightAskProps = {
      endpoint: this.getAttribute("endpoint") ?? "/insights",
      stream: this.hasAttribute("stream"),
      dir: dir === "rtl" || dir === "ltr" ? dir : "auto",
      ...(this.getAttribute("locale") ? { locale: this.getAttribute("locale") as string } : {}),
      ...(this.getAttribute("initial-question") ? { initialQuestion: this.getAttribute("initial-question") as string } : {}),
      ...(this.getAttribute("conversation-id") ? { conversationId: this.getAttribute("conversation-id") as string } : {}),
      ...(this.#messages ? { messages: this.#messages } : {}),
      ...(this.#transport ? { transport: this.#transport } : {}),
      ...(this.#renderChart ? { renderChart: this.#renderChart } : {}),
      onAnswer: (r) => void this.dispatchEvent(new CustomEvent("insightflow:answer", { detail: r, bubbles: true, composed: true })),
      onError: (e) =>
        void this.dispatchEvent(
          new CustomEvent("insightflow:error", {
            detail: { code: (e as { code?: string }).code ?? "IF-UI-ERROR", message: e.message },
            bubbles: true,
            composed: true,
          }),
        ),
    };
    this.#root.render(<InsightAsk {...props} />);
  }
}

if (typeof customElements !== "undefined" && !customElements.get("insight-ask")) {
  customElements.define("insight-ask", InsightAskElement);
}
