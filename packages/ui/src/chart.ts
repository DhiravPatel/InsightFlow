/**
 * Default chart adapter: Vega-Lite specs (contract `visualizations[].spec`) rendered with
 * vega-embed, bundled (no CDN). Hardened for embedding in host apps:
 *
 * - the Vega loader refuses every load, so a spec can never fetch a URL (specs carry their
 *   data inline; a `data.url` would otherwise be a network call);
 * - expressions run in vega-interpreter (`ast: true`), so charts work under a CSP without
 *   'unsafe-eval';
 * - no export/editor action menu (the editor action would post the spec to a website);
 * - SVG renderer, so text stays selectable and inherits the host font.
 *
 * Hosts can pass their own `ChartRenderer` (e.g. an ECharts adapter fed by the
 * `to_echarts` conversion) through the `renderChart` prop.
 */
import embed from "vega-embed";
import { expressionInterpreter } from "vega-interpreter";

export type ChartRenderer = (el: HTMLElement, visualization: Readonly<Record<string, unknown>>) => Promise<() => void>;

const blockedLoader = {
  load: () => Promise.reject(new Error("InsightFlow charts never load external data")),
  sanitize: () => Promise.reject(new Error("InsightFlow charts never load external data")),
  http: () => Promise.reject(new Error("InsightFlow charts never load external data")),
  file: () => Promise.reject(new Error("InsightFlow charts never load external data")),
  fileAccess: false,
};

export const vegaRenderer: ChartRenderer = async (el, visualization) => {
  const spec = visualization["spec"];
  if (!spec || typeof spec !== "object") throw new Error("visualization has no spec");
  const s: Record<string, unknown> = { ...(spec as Record<string, unknown>), autosize: { type: "fit-x", contains: "padding" }, width: "container" };
  delete s["$schema"]; // never resolved, but keep the rendered spec free of URLs
  const result = await embed(el, s as never, {
    actions: false,
    renderer: "svg",
    ast: true,
    expr: expressionInterpreter as never,
    loader: blockedLoader as never,
    defaultStyle: false,
    tooltip: false,
  });
  return () => result.finalize();
};
