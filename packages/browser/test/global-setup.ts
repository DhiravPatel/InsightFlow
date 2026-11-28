import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";

// Builds real extracts with the Python package (signed, pre-filtered) plus the server's answers.
export default function globalSetup(): void {
  const root = fileURLToPath(new URL("../../..", import.meta.url));
  execFileSync(`${root}.venv/bin/python`, [`${root}scripts/browser_fixture.py`], { stdio: "inherit", cwd: root });
}
