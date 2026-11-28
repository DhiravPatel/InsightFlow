/**
 * `<InsightAsk>` (UI-01..05): ask box with policy-filtered suggestions, then the answer as
 * KPI cards, charts (with a table toggle), narrative, drivers, citations, clarification
 * chips, assumptions and limitations, a "how calculated" dialog and feedback buttons.
 *
 * Rendering rules:
 * - every string the component adds is a message (`messages`), and the layout uses logical
 *   CSS properties so `dir="rtl"` mirrors it (UI-03);
 * - everything is reachable and operable by keyboard; the suggestion list is an ARIA 1.2
 *   combobox; status changes are announced through a polite live region (UI-04);
 * - colours, fonts, radii and spacing are CSS custom properties (UI-05, styles.css);
 * - server text is rendered as text, never as HTML.
 */
import type { AskResponse, HowCalculated, InsightFlowError, Suggestion } from "@insightflow/sdk/contract";
import { type ReactNode, useCallback, useEffect, useId, useMemo, useRef, useState } from "react";

import { type ChartRenderer, vegaRenderer } from "./chart.js";
import { format, type Messages, messagesFor } from "./i18n.js";
import { httpTransport, type Transport } from "./transport.js";

export interface InsightAskProps {
  /** Host endpoint mounted with `createAskHandler` (default "/insights"). */
  readonly endpoint?: string;
  /** Custom transport; overrides `endpoint`. */
  readonly transport?: Transport;
  /** BCP 47 locale for numbers and the built-in strings (default: document language or en-IN). */
  readonly locale?: string;
  readonly dir?: "ltr" | "rtl" | "auto";
  readonly messages?: Partial<Messages>;
  /** Use the event stream (progress while the answer is prepared). */
  readonly stream?: boolean;
  /** Follow-up context ("and by outlet?"); default: one id per mounted component. */
  readonly conversationId?: string;
  readonly initialQuestion?: string;
  readonly renderChart?: ChartRenderer;
  readonly onAnswer?: (response: AskResponse) => void;
  readonly onError?: (error: InsightFlowError | Error) => void;
  readonly className?: string;
}

type Phase = "idle" | "loading" | "done" | "error";

const REASONS = ["wrong_number", "wrong_metric", "wrong_scope", "wrong_period", "unclear", "slow", "other"] as const;

function newConversationId(): string {
  const bytes = new Uint8Array(12);
  crypto.getRandomValues(bytes);
  return "ui-" + Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

function toNumber(v: unknown): number | null {
  if (typeof v === "number" && Number.isFinite(v)) return v;
  if (typeof v === "string" && v.trim() !== "" && Number.isFinite(Number(v))) return Number(v);
  return null;
}

export function formatValue(v: unknown, unit: string | null | undefined, currency: string | null | undefined, locale: string): string {
  const n = toNumber(v);
  if (n === null) return v === null || v === undefined ? "—" : String(v);
  if (unit === "currency" && currency) {
    return new Intl.NumberFormat(locale, { style: "currency", currency, maximumFractionDigits: 2 }).format(n);
  }
  if (unit === "percent") return new Intl.NumberFormat(locale, { maximumFractionDigits: 1 }).format(n) + "%";
  return new Intl.NumberFormat(locale, { maximumFractionDigits: 2 }).format(n);
}

/** Re-ask after a clarification: replace the longest run of question words that the chosen
 * option contains ("sales last month" + "Net sales" -> "Net sales last month"); otherwise
 * append the option. Deterministic, so the same chip always sends the same question. */
export function clarifiedQuestion(question: string, option: string): string {
  const words = question.trim().split(/\s+/);
  const opt = option.toLowerCase();
  for (let len = words.length; len > 0; len--) {
    for (let i = 0; i + len <= words.length; i++) {
      const run = words.slice(i, i + len).join(" ");
      if (new RegExp(`(^|\\s)${run.toLowerCase().replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(\\s|$)`).test(opt)) {
        return [...words.slice(0, i), option, ...words.slice(i + len)].join(" ");
      }
    }
  }
  return `${question.trim()} ${option}`;
}

function errorMessage(e: unknown, m: Messages): string {
  const code = (e as { code?: string }).code ?? "";
  if (code.startsWith("IF-AUTH")) return m.errorSignIn;
  if (code.startsWith("IF-EXEC-ADMISSION") || code === "IF-SDK-UNAVAILABLE") return m.errorBusy;
  return m.errorGeneric;
}

// -- pieces ----------------------------------------------------------------------------------

function Table(props: { columns: readonly string[]; rows: readonly (readonly unknown[])[]; caption: string; locale: string }): ReactNode {
  return (
    <div className="if-table-wrap" tabIndex={0} role="region" aria-label={props.caption}>
      <table className="if-table">
        <caption>{props.caption}</caption>
        <thead>
          <tr>
            {props.columns.map((c) => (
              <th key={c} scope="col">
                {c}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {props.rows.map((r, i) => (
            <tr key={i}>
              {r.map((v, j) => (
                <td key={j} className={toNumber(v) !== null ? "if-num" : undefined}>
                  {toNumber(v) !== null && typeof v !== "boolean" ? formatValue(v, null, null, props.locale) : v === null ? "—" : String(v)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function tableOf(vis: Readonly<Record<string, unknown>>, response: AskResponse): { columns: string[]; rows: unknown[][] } {
  const spec = vis["spec"] as { data?: { values?: Array<Record<string, unknown>> } } | undefined;
  const values = spec?.data?.values;
  if (Array.isArray(values) && values.length) {
    const columns = Object.keys(values[0] ?? {}).filter((k) => !k.startsWith("__"));
    return { columns, rows: values.map((v) => columns.map((c) => v[c])) };
  }
  const d = response.data;
  return { columns: [...(d?.columns ?? [])], rows: (d?.rows ?? []).map((r) => [...r]) };
}

function Chart(props: {
  vis: Readonly<Record<string, unknown>>;
  response: AskResponse;
  renderChart: ChartRenderer;
  m: Messages;
  locale: string;
}): ReactNode {
  const { vis, response, m } = props;
  const [asTable, setAsTable] = useState(false);
  const [failed, setFailed] = useState(false);
  const host = useRef<HTMLDivElement>(null);
  const spec = vis["spec"] as { title?: unknown } | undefined;
  const title = typeof spec?.title === "string" ? spec.title : String(vis["kind"] ?? "");
  const alt = typeof vis["alt_text"] === "string" ? (vis["alt_text"] as string) : title;
  useEffect(() => {
    if (asTable || failed || !host.current) return;
    let cleanup: (() => void) | undefined;
    let cancelled = false;
    props.renderChart(host.current, vis).then(
      (c) => (cancelled ? c() : (cleanup = c)),
      () => !cancelled && setFailed(true),
    );
    return () => {
      cancelled = true;
      cleanup?.();
    };
  }, [asTable, failed, vis, props.renderChart]);
  const table = tableOf(vis, response);
  const showTable = asTable || failed;
  return (
    <figure className="if-chart">
      <figcaption className="if-chart-title">{title}</figcaption>
      {showTable ? (
        <>
          {failed && <p className="if-note">{m.chartFallback}</p>}
          <Table columns={table.columns} rows={table.rows} caption={title} locale={props.locale} />
        </>
      ) : (
        <div className="if-chart-canvas" role="img" aria-label={alt}>
          <div ref={host} aria-hidden="true" />
        </div>
      )}
      {!failed && (
        <button type="button" className="if-button if-button-quiet" aria-pressed={asTable} onClick={() => setAsTable(!asTable)}>
          {asTable ? m.showChart : m.showTable}
        </button>
      )}
    </figure>
  );
}

function HowDialog(props: { how: HowCalculated | null; sql: AskResponse["sql"]; m: Messages; onClose: () => void }): ReactNode {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useEffect(() => {
    const d = ref.current;
    if (d && !d.open) d.showModal();
    return () => d?.close();
  }, []);
  const { how, m } = props;
  return (
    <dialog ref={ref} className="if-dialog" aria-labelledby={titleId} onClose={props.onClose}>
      <h2 id={titleId} className="if-dialog-title">
        {m.howTitle}
      </h2>
      {how === null ? (
        <p>{m.howUnavailable}</p>
      ) : (
        <>
          <h3>{m.howSteps}</h3>
          <ol className="if-list">
            {how.steps.map((s, i) => (
              <li key={i}>{s.replace(/^[A-Z]\.\s*/, "")}</li>
            ))}
          </ol>
          {how.metrics.length > 0 && (
            <>
              <h3>{m.howDefinitions}</h3>
              <dl className="if-defs">
                {how.metrics.map((d) => (
                  <div key={d.id}>
                    <dt>
                      {d.label} <span className="if-muted">v{d.version}</span>
                    </dt>
                    <dd>{d.definition}</dd>
                  </div>
                ))}
              </dl>
            </>
          )}
        </>
      )}
      {props.sql.length > 0 && (
        <>
          <h3>{m.howSql}</h3>
          {props.sql.map((q, i) => (
            <pre key={i} className="if-sql" tabIndex={0}>
              <code>{q.text}</code>
            </pre>
          ))}
        </>
      )}
      <form method="dialog">
        <button type="submit" className="if-button" autoFocus>
          {m.close}
        </button>
      </form>
    </dialog>
  );
}

function ExportButton(props: { requestId: string; transport: Transport; m: Messages; announce: (s: string) => void }): ReactNode {
  const { m, transport } = props;
  const [busy, setBusy] = useState(false);
  const run = async () => {
    if (!transport.exportData) return;
    setBusy(true);
    try {
      const file = await transport.exportData(props.requestId, "csv");
      const url = URL.createObjectURL(file.blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = file.filename;
      a.rel = "noopener";
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10_000);
      props.announce(m.exportDone);
    } catch (e) {
      const code = (e as { code?: string }).code ?? "";
      props.announce(code === "IF-AUTH-EXPORT" ? m.exportDenied : m.errorGeneric);
    } finally {
      setBusy(false);
    }
  };
  return (
    <button type="button" className="if-button if-button-quiet" aria-busy={busy} disabled={busy} onClick={() => void run()}>
      {m.exportData}
    </button>
  );
}

function Feedback(props: { requestId: string; transport: Transport; m: Messages; announce: (s: string) => void }): ReactNode {
  const { m } = props;
  const [rating, setRating] = useState<"up" | "down" | null>(null);
  const [sent, setSent] = useState(false);
  const [reason, setReason] = useState<(typeof REASONS)[number]>("wrong_number");
  const [comment, setComment] = useState("");
  const reasonId = useId();
  const commentId = useId();
  const send = async (r: "up" | "down", withDetails: boolean) => {
    try {
      await props.transport.feedback(props.requestId, withDetails ? { rating: r, reason, comment } : { rating: r });
      setSent(true);
      props.announce(m.feedbackThanks);
    } catch {
      props.announce(m.errorGeneric);
    }
  };
  if (sent) return <p className="if-note">{m.feedbackThanks}</p>;
  return (
    <div className="if-feedback">
      <button type="button" className="if-button if-button-quiet" aria-pressed={rating === "up"} onClick={() => { setRating("up"); void send("up", false); }}>
        <span aria-hidden="true">👍</span> {m.helpful}
      </button>
      <button type="button" className="if-button if-button-quiet" aria-pressed={rating === "down"} onClick={() => setRating("down")}>
        <span aria-hidden="true">👎</span> {m.notHelpful}
      </button>
      {rating === "down" && (
        <form
          className="if-feedback-form"
          onSubmit={(e) => {
            e.preventDefault();
            void send("down", true);
          }}
        >
          <label htmlFor={reasonId}>{m.feedbackReason}</label>
          <select id={reasonId} value={reason} onChange={(e) => setReason(e.target.value as (typeof REASONS)[number])}>
            {REASONS.map((r) => (
              <option key={r} value={r}>
                {m[`reason_${r}`]}
              </option>
            ))}
          </select>
          <label htmlFor={commentId}>{m.feedbackComment}</label>
          <textarea id={commentId} maxLength={1000} rows={2} value={comment} onChange={(e) => setComment(e.target.value)} />
          <button type="submit" className="if-button">
            {m.feedbackSend}
          </button>
        </form>
      )}
    </div>
  );
}

function Answer(props: {
  r: AskResponse;
  question: string;
  m: Messages;
  locale: string;
  transport: Transport;
  renderChart: ChartRenderer;
  ask: (q: string) => void;
  announce: (s: string) => void;
}): ReactNode {
  const { r, m, locale } = props;
  const [how, setHow] = useState<HowCalculated | null | undefined>(undefined);
  const [howOpen, setHowOpen] = useState(false);
  const howButton = useRef<HTMLButtonElement>(null);
  const answered = r.status === "answered" || r.status === "partial";
  const charts = r.visualizations.filter((v) => v["kind"] !== "kpi" || r.kpis.length === 0);
  const band = r.confidence ? m[r.confidence.band === "high" ? "bandHigh" : r.confidence.band === "medium" ? "bandMedium" : "bandLow"] : null;
  const openHow = async () => {
    setHowOpen(true);
    if (how === undefined) {
      try {
        setHow(await props.transport.howCalculated(r.request_id));
      } catch {
        setHow(null);
      }
    }
  };
  const closeHow = () => {
    setHowOpen(false);
    // After the dialog has left the top layer, put focus back on the button that opened it.
    setTimeout(() => howButton.current?.focus(), 0);
  };
  return (
    <article className={`if-answer if-status-${r.status}`} aria-label={m.answerRegion}>
      {answered && (
        <p className="if-badges">
          <span className={r.certified ? "if-badge if-badge-ok" : "if-badge if-badge-warn"}>{r.certified ? m.certified : m.uncertified}</span>
          {band && <span className="if-badge">{format(m.confidence, { band })}</span>}
        </p>
      )}
      <p className="if-answer-text">{r.answer || r.narrative?.short}</p>
      {r.kpis.length > 0 && (
        <ul className="if-kpis">
          {r.kpis.map((k) => (
            <li key={k.metric_id + (k.period ?? "")} className="if-kpi">
              <span className="if-kpi-label">{k.label}</span>
              <span className="if-kpi-value">{formatValue(k.value, k.unit, k.currency, locale)}</span>
              {k.delta_pct !== null && (
                <span className="if-kpi-delta">
                  {k.delta_pct > 0 ? "+" : ""}
                  {formatValue(k.delta_pct, "percent", null, locale)}
                </span>
              )}
              {k.period && <span className="if-kpi-period">{k.period}</span>}
            </li>
          ))}
        </ul>
      )}
      {charts.map((v, i) => (
        <Chart key={i} vis={v} response={r} renderChart={props.renderChart} m={m} locale={locale} />
      ))}
      {charts.length === 0 && r.data && r.data.columns.length > 1 && r.data.rows.length > 1 && (
        <Table columns={r.data.columns} rows={r.data.rows} caption={r.answer} locale={locale} />
      )}
      {r.data?.truncated && <p className="if-note">{format(m.rowsTruncated, { shown: r.data.rows.length, total: r.data.row_count })}</p>}
      {r.drivers.length > 0 && (
        <section className="if-section">
          <h3>{m.drivers}</h3>
          <Table
            caption={m.drivers}
            locale={locale}
            columns={[m.driverMember, m.driverBefore, m.driverAfter, m.driverChange, m.driverShare]}
            rows={r.drivers.map((d) => [
              String(d["member"] ?? ""),
              d["before"] ?? null,
              d["after"] ?? null,
              d["contribution"] ?? null,
              toNumber(d["share"]) !== null ? formatValue(Number(d["share"]) * 100, "percent", null, locale) : "—",
            ])}
          />
        </section>
      )}
      {r.narrative && r.narrative.full && r.narrative.full !== r.narrative.short && (
        <details className="if-details">
          <summary>{m.details}</summary>
          <p className="if-narrative">{r.narrative.full}</p>
        </details>
      )}
      {r.clarification && (
        <section className="if-section">
          <h3>{m.clarify}</h3>
          <div className="if-chips">
            {r.clarification.options.map((o) => (
              <button key={o["value"] ?? o["label"]} type="button" className="if-chip" onClick={() => props.ask(clarifiedQuestion(props.question, o["label"] ?? ""))}>
                {o["label"]}
              </button>
            ))}
          </div>
        </section>
      )}
      {r.citations.length > 0 && (
        <section className="if-section">
          <h3>{m.sources}</h3>
          <ol className="if-list if-citations">
            {r.citations.map((c, i) => (
              <li key={i}>
                <q>{String(c["quote"] ?? "")}</q>{" "}
                <span className="if-muted">
                  {String(c["title"] ?? "")}
                  {c["section"] ? ` · ${String(c["section"])}` : ""}
                  {c["effective_from"] ? ` · ${format(m.sourceEffective, { date: String(c["effective_from"]) })}` : ""}
                </span>
              </li>
            ))}
          </ol>
        </section>
      )}
      {(r.assumptions.length > 0 || r.limitations.length > 0) && (
        <details className="if-details">
          <summary>
            {r.limitations.length > 0 ? `${m.limitations} · ` : ""}
            {m.assumptions}
          </summary>
          {r.limitations.length > 0 && (
            <>
              {r.assumptions.length > 0 && <h4>{m.limitations}</h4>}
              <ul className="if-list">{r.limitations.map((l, i) => <li key={i}>{l}</li>)}</ul>
            </>
          )}
          {r.assumptions.length > 0 && (
            <>
              {r.limitations.length > 0 && <h4>{m.assumptions}</h4>}
              <ul className="if-list">{r.assumptions.map((a, i) => <li key={i}>{a}</li>)}</ul>
            </>
          )}
        </details>
      )}
      {r.follow_up_questions.length > 0 && (
        <section className="if-section">
          <h3>{m.followUps}</h3>
          <div className="if-chips">
            {r.follow_up_questions.map((q) => (
              <button key={q} type="button" className="if-chip" onClick={() => props.ask(q)}>
                {q}
              </button>
            ))}
          </div>
        </section>
      )}
      {r.status !== "denied" && (
        <div className="if-actions">
          {answered && (
            <button ref={howButton} type="button" className="if-button if-button-quiet" aria-haspopup="dialog" onClick={() => void openHow()}>
              {m.howCalculated}
            </button>
          )}
          {answered && props.transport.exportData && r.actions.some((a) => a.type === "export") && (
            <ExportButton requestId={r.request_id} transport={props.transport} m={m} announce={props.announce} />
          )}
          <Feedback requestId={r.request_id} transport={props.transport} m={m} announce={props.announce} />
        </div>
      )}
      {howOpen && how !== undefined && <HowDialog how={how} sql={r.sql} m={m} onClose={closeHow} />}
    </article>
  );
}

// -- component -------------------------------------------------------------------------------

export function InsightAsk(props: InsightAskProps): ReactNode {
  const locale = props.locale ?? (typeof document !== "undefined" ? document.documentElement.lang : "") ?? "en-IN";
  const loc = locale || "en-IN";
  const m = useMemo(() => messagesFor(loc, props.messages), [loc, props.messages]);
  const transport = useMemo(() => props.transport ?? httpTransport(props.endpoint ?? "/insights"), [props.transport, props.endpoint]);
  const renderChart = props.renderChart ?? vegaRenderer;
  const [conversationId] = useState(() => props.conversationId ?? newConversationId());
  const [question, setQuestion] = useState(props.initialQuestion ?? "");
  const [asked, setAsked] = useState("");
  const [phase, setPhase] = useState<Phase>("idle");
  const [response, setResponse] = useState<AskResponse | null>(null);
  const [error, setError] = useState<string>("");
  const [progress, setProgress] = useState<string>("");
  const [live, setLive] = useState("");
  const [suggestions, setSuggestions] = useState<readonly Suggestion[]>([]);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const inflight = useRef<AbortController | null>(null);
  const suggestAbort = useRef<AbortController | null>(null);
  const answerRef = useRef<HTMLDivElement>(null);
  const ids = { input: useId(), list: useId(), hint: useId() };

  const announce = useCallback((s: string) => {
    setLive("");
    requestAnimationFrame(() => setLive(s));
  }, []);

  const ask = useCallback(
    async (q: string) => {
      const text = q.trim();
      if (!text) return;
      inflight.current?.abort();
      const ac = new AbortController();
      inflight.current = ac;
      setQuestion(text);
      setAsked(text);
      setOpen(false);
      setPhase("loading");
      setError("");
      setProgress("");
      announce(m.working);
      try {
        let r: AskResponse | null = null;
        if (props.stream && transport.askStream) {
          for await (const e of transport.askStream({ question: text, conversationId, signal: ac.signal })) {
            if (e.event === "done") r = (e as { response: AskResponse }).response;
            else if (e.event === "narrative_delta" && typeof e["text"] === "string") setProgress((p) => (p ? `${p} ${e["text"]}` : String(e["text"])));
            else if (e.event === "error") throw Object.assign(new Error(String(e["message"] ?? "")), { code: e["code"] });
          }
        } else {
          r = await transport.ask({ question: text, conversationId, signal: ac.signal });
        }
        if (ac.signal.aborted || !r) return;
        setResponse(r);
        setPhase("done");
        announce(r.answer || r.narrative?.short || "");
        props.onAnswer?.(r);
        // Move focus to the answer for screen readers, unless the user has already moved it
        // somewhere else in the meantime (never steal focus).
        requestAnimationFrame(() => {
          const root = answerRef.current?.getRootNode() as Document | ShadowRoot | undefined;
          const active = root?.activeElement ?? document.activeElement;
          const form = answerRef.current?.parentElement?.querySelector("form");
          if (!active || active === document.body || (form && form.contains(active) && active.tagName === "BUTTON")) {
            answerRef.current?.focus();
          }
        });
      } catch (e) {
        if (ac.signal.aborted) return;
        setPhase("error");
        const msg = errorMessage(e, m);
        setError(msg);
        announce(msg);
        props.onError?.(e as Error);
      }
    },
    [announce, conversationId, m, props.onAnswer, props.onError, props.stream, transport],
  );

  const loadSuggestions = useCallback(
    (prefix: string) => {
      suggestAbort.current?.abort();
      const ac = new AbortController();
      suggestAbort.current = ac;
      transport.suggestions(prefix, ac.signal).then(
        (s) => {
          if (ac.signal.aborted) return;
          setSuggestions(s);
          setActive(-1);
          setOpen(s.length > 0);
        },
        () => !ac.signal.aborted && setSuggestions([]),
      );
    },
    [transport],
  );

  useEffect(() => {
    if (props.initialQuestion) void ask(props.initialQuestion);
    return () => {
      inflight.current?.abort();
      suggestAbort.current?.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const debounce = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const onInput = (v: string) => {
    setQuestion(v);
    clearTimeout(debounce.current);
    debounce.current = setTimeout(() => loadSuggestions(v), 150);
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      if (!open) {
        loadSuggestions(question);
        return;
      }
      setActive((a) => Math.min(a + 1, suggestions.length - 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActive((a) => Math.max(a - 1, -1));
    } else if (e.key === "Escape") {
      if (open) {
        e.preventDefault();
        setOpen(false);
        setActive(-1);
      }
    } else if (e.key === "Enter" && open && active >= 0) {
      e.preventDefault();
      const s = suggestions[active];
      if (s) void ask(s.text);
    }
  };

  const activeId = open && active >= 0 ? `${ids.list}-${active}` : undefined;
  return (
    <div className={`if-root${props.className ? ` ${props.className}` : ""}`} dir={props.dir ?? "auto"} lang={loc}>
      <form
        className="if-form"
        role="search"
        onSubmit={(e) => {
          e.preventDefault();
          void ask(question);
        }}
      >
        <label htmlFor={ids.input} className="if-label">
          {m.label}
        </label>
        <div className="if-input-row">
          <div className="if-combo">
            <input
              id={ids.input}
              className="if-input"
              type="text"
              role="combobox"
              autoComplete="off"
              spellCheck={false}
              maxLength={2000}
              placeholder={m.placeholder}
              aria-autocomplete="list"
              aria-expanded={open}
              aria-controls={ids.list}
              aria-activedescendant={activeId}
              value={question}
              onChange={(e) => onInput(e.target.value)}
              onFocus={() => suggestions.length === 0 && loadSuggestions(question)}
              onBlur={() => setTimeout(() => setOpen(false), 150)}
              onKeyDown={onKeyDown}
            />
            <ul id={ids.list} className="if-suggestions" role="listbox" aria-label={m.suggestions} hidden={!open}>
              {suggestions.map((s, i) => (
                <li
                  key={s.text}
                  id={`${ids.list}-${i}`}
                  role="option"
                  aria-selected={i === active}
                  className={i === active ? "if-option if-option-active" : "if-option"}
                  onMouseDown={(e) => {
                    e.preventDefault();
                    void ask(s.text);
                  }}
                >
                  <span>{s.text}</span>
                  <span className="if-muted if-option-kind">{s.kind === "kpi" ? m.suggestionKindKpi : m.suggestionKindVerified}</span>
                </li>
              ))}
            </ul>
          </div>
          <button type="submit" className="if-button if-button-primary" disabled={phase === "loading"}>
            {m.ask}
          </button>
        </div>
      </form>
      <div className="if-live" role="status" aria-live="polite">
        {live}
      </div>
      <div className="if-output" ref={answerRef} tabIndex={-1} aria-busy={phase === "loading"}>
        {phase === "loading" && (
          <p className="if-working">
            <span className="if-spinner" aria-hidden="true" /> {m.working}
            {progress && <span className="if-progress"> {progress}</span>}
          </p>
        )}
        {phase === "error" && (
          <p className="if-error" role="alert">
            {error}
          </p>
        )}
        {phase === "done" && response && (
          <Answer
            key={response.request_id}
            r={response}
            question={asked}
            m={m}
            locale={loc}
            transport={transport}
            renderChart={renderChart}
            ask={(q) => void ask(q)}
            announce={announce}
          />
        )}
      </div>
    </div>
  );
}
