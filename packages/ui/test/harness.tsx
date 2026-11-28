// React test page: mounts <InsightAsk> with props taken from the page URL.
import { createRoot } from "react-dom/client";

import { InsightAsk } from "../src/index.js";
import css from "../src/styles.css";

const q = new URLSearchParams(location.search);
const style = document.createElement("style");
style.textContent = css;
document.head.appendChild(style);
const answers: unknown[] = [];
(window as unknown as { __answers: unknown[] }).__answers = answers;
const props = {
  endpoint: "/insights",
  stream: q.has("stream"),
  ...(q.get("locale") ? { locale: q.get("locale") as string } : {}),
  ...(q.get("dir") ? { dir: q.get("dir") as "rtl" | "ltr" } : {}),
  ...(q.get("q") ? { initialQuestion: q.get("q") as string } : {}),
  onAnswer: (r: unknown) => answers.push(r),
};
createRoot(document.getElementById("app") as HTMLElement).render(<InsightAsk {...props} />);
