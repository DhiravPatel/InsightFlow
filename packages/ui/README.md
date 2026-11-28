# @insightflow/ui

`<InsightAsk>` (React) and `<insight-ask>` (Web Component) render InsightFlow answers:

- an ask box with suggestions (verified questions and your persona's KPIs, filtered by access);
- KPI cards;
- Vega-Lite charts with a table toggle;
- narrative and drivers;
- sources with quotes;
- clarification chips;
- a "How was this calculated?" dialog (plain words; SQL only for users allowed to see it);
- feedback;
- an "Export CSV" button, only on answers the server marks exportable (the user has the policy's
  `can_export` grant). The file is built and watermarked by the server
  (`GET <endpoint>/answers/<id>/export`); a custom `Transport` adds it by implementing
  `exportData(requestId, format)`.

Everything is served by your app, with no CDN. The browser talks only to **your** route (see
`createAskHandler` in `@insightflow/sdk`, or the Python adapters).

## React

```tsx
import { InsightAsk } from "@insightflow/ui";
import "@insightflow/ui/styles.css";

<InsightAsk endpoint="/insights" locale="en-IN" stream onAnswer={(r) => track(r.request_id)} />
```

## Web Component (any stack: Django templates, Rails, PHP, plain HTML)

Copy `node_modules/@insightflow/ui/dist/insight-ask.js` to your static files, then:

```html
<script type="module" src="/static/insight-ask.js"></script>
<insight-ask endpoint="/insights" locale="hi-IN" dir="rtl" stream></insight-ask>
<script type="module">
  const el = document.querySelector("insight-ask");
  el.messages = { ask: "Ask InsightFlow" };          // override any string
  el.addEventListener("insightflow:answer", (e) => console.log(e.detail.status));
</script>
```

## Theme (UI-05)

Set CSS custom properties on the element or any ancestor; they cross the shadow boundary:

```css
insight-ask, .my-app {
  --if-color-accent: #6b21a8;  --if-color-accent-text: #fff;
  --if-color-text: #1b1f24;    --if-color-muted: #4b5563;   --if-color-border: #6b7280;
  --if-color-bg: #fff;         --if-color-surface: #f4f6f8; --if-color-focus: #6b21a8;
  --if-font-family: Inter, system-ui, sans-serif;  --if-radius: 4px;  --if-space: 8px;
}
```

The defaults meet WCAG 2.2 AA contrast. If you override them, keep text at 4.5:1 or more,
and borders and focus rings at 3:1 or more.

## Accessibility and localization

- **Keyboard.** Fully operable: the suggestions are an ARIA 1.2 combobox, the dialog is
  modal and returns focus when closed, and status is announced politely.
- **Charts.** Every chart has alt text and a data table.
- **Strings.** Every string is a message. English and Hindi are built in; the Hindi is not
  yet reviewed by a native speaker, so override as needed.
- **RTL.** The layout uses logical CSS properties, so `dir="rtl"` mirrors it.

## Security notes

- **Charts never fetch.** Vega's loader is disabled and expressions run in vega-interpreter,
  so a strict CSP works: `script-src 'self'` without `'unsafe-eval'` and
  `connect-src 'self'`. Styles still need `style-src 'self' 'unsafe-inline'` because the
  chart SVG uses style attributes.
- **No HTML from the server.** Server text is always rendered as text.

## Tests

```sh
make ts-test           # bundle check + Playwright + axe (WCAG 2.2 AA tags), React and Web Component
make ts-test-offline   # same, with outbound network blocked at the OS level
```
