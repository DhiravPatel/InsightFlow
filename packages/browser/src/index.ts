/**
 * @insightflow/browser: the browser-only profile (Topology T5, IF-SYS-116).
 *
 *   const extract = await loadExtract("/extracts/mgr-south/", { publicKey });
 *   const engine = await openEngine(extract, { mainModule: "/duckdb/duckdb-eh.wasm",
 *                                              mainWorker: "/duckdb/duckdb-browser-eh.worker.js" });
 *   const answer = await engine.ask("net sales by outlet last month");
 *
 * The page answers only the questions the server put in the extract, by running the
 * server-compiled, policy-scoped DuckDB SQL on data that was filtered to the viewer before
 * it left the server.
 *
 * `loadExtract` refuses (with a stable `code`):
 * - a manifest whose Ed25519 signature does not verify against the public key
 *   (IF-EXTRACT-SIGNATURE);
 * - an unsupported format (IF-EXTRACT-FORMAT);
 * - an extract past its expiry (IF-EXTRACT-EXPIRED);
 * - an extract above the size cap (IF-EXTRACT-TOO-LARGE);
 * - any file whose SHA-256 differs from the manifest (IF-EXTRACT-HASH).
 *
 * There is no secret here: the page holds only the public key. All files are fetched from
 * the host's own origin.
 */
import * as duckdb from "@duckdb/duckdb-wasm";

export const FORMAT = "insightflow-extract/1";
export const DEFAULT_MAX_BYTES = 200 * 1024 * 1024;

export class ExtractError extends Error {
  override readonly name = "ExtractError";
  constructor(readonly code: string, message: string) {
    super(`${code}: ${message}`);
  }
}

export interface ExtractQuery {
  readonly question: string;
  readonly normalized: string;
  readonly sql: string;
  readonly tables: readonly string[];
  readonly columns: ReadonlyArray<{ readonly name: string; readonly role: string }>;
  readonly metrics: Readonly<Record<string, { label: string; unit: string | null; currency: string | null }>>;
  readonly window: readonly [string, string] | null;
  readonly certified: boolean;
}

export interface Manifest {
  readonly format: string;
  readonly tenant_id: string;
  readonly user_id: string;
  readonly policy_fingerprint: string;
  readonly created_at: string;
  readonly expires_at: string;
  readonly dialect: "duckdb";
  readonly max_bytes: number;
  readonly total_bytes: number;
  readonly files: ReadonlyArray<{
    name: string;
    table: string;
    sha256: string;
    bytes: number;
    rows: number;
    columns: ReadonlyArray<{ name: string; type: string }>;
  }>;
  readonly queries: readonly ExtractQuery[];
  readonly skipped: ReadonlyArray<{ question: string; reason: string }>;
}

export interface Extract {
  readonly manifest: Manifest;
  readonly files: ReadonlyMap<string, Uint8Array>;
}

export interface LoadOptions {
  /** The server's Ed25519 public key (from `insightflow extract keygen`). */
  readonly publicKey: JsonWebKey;
  /** Size cap in bytes (default 200 MB, VIII.4). */
  readonly maxBytes?: number;
  /** Clock (tests). */
  readonly now?: () => Date;
  readonly fetch?: typeof fetch;
}

function b64decode(text: string): Uint8Array {
  const bin = atob(text.trim());
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

async function sha256hex(data: Uint8Array): Promise<string> {
  const d = new Uint8Array(await crypto.subtle.digest("SHA-256", data as BufferSource));
  return Array.from(d, (b) => b.toString(16).padStart(2, "0")).join("");
}

async function bytes(f: typeof fetch, url: string): Promise<Uint8Array> {
  const res = await f(url, { credentials: "same-origin" });
  if (!res.ok) throw new ExtractError("IF-EXTRACT-FETCH", `cannot fetch ${url} (HTTP ${res.status})`);
  return new Uint8Array(await res.arrayBuffer());
}

/** Fetch, verify and size-check an extract published under `baseUrl` (ending in "/"). */
export async function loadExtract(baseUrl: string, opts: LoadOptions): Promise<Extract> {
  const f = opts.fetch ?? fetch.bind(globalThis);
  const cap = opts.maxBytes ?? DEFAULT_MAX_BYTES;
  const base = baseUrl.endsWith("/") ? baseUrl : `${baseUrl}/`;
  const body = await bytes(f, `${base}manifest.json`);
  const sig = new TextDecoder().decode(await bytes(f, `${base}manifest.sig`));
  let key: CryptoKey;
  try {
    key = await crypto.subtle.importKey("jwk", opts.publicKey, { name: "Ed25519" }, false, ["verify"]);
  } catch {
    throw new ExtractError("IF-EXTRACT-KEY", "the public key is not an Ed25519 JWK");
  }
  let ok = false;
  try {
    ok = await crypto.subtle.verify({ name: "Ed25519" }, key, b64decode(sig) as BufferSource, body as BufferSource);
  } catch {
    ok = false;
  }
  if (!ok) throw new ExtractError("IF-EXTRACT-SIGNATURE", "the extract signature does not verify");
  const manifest = JSON.parse(new TextDecoder().decode(body)) as Manifest;
  if (manifest.format !== FORMAT || manifest.dialect !== "duckdb") {
    throw new ExtractError("IF-EXTRACT-FORMAT", `unsupported extract format ${manifest.format}`);
  }
  const now = (opts.now ?? (() => new Date()))();
  if (!(Date.parse(manifest.expires_at) > now.getTime())) {
    throw new ExtractError("IF-EXTRACT-EXPIRED", `the extract expired at ${manifest.expires_at}`);
  }
  if (manifest.total_bytes > cap) {
    throw new ExtractError("IF-EXTRACT-TOO-LARGE", `the extract is ${manifest.total_bytes} bytes; the cap is ${cap}`);
  }
  const files = new Map<string, Uint8Array>();
  let total = 0;
  for (const file of manifest.files) {
    if (!/^[a-z0-9_]+\.csv$/.test(file.name)) throw new ExtractError("IF-EXTRACT-FORMAT", "unexpected file name");
    const data = await bytes(f, `${base}${file.name}`);
    total += data.byteLength;
    if (total > cap) throw new ExtractError("IF-EXTRACT-TOO-LARGE", `the extract exceeds the ${cap} byte cap`);
    if ((await sha256hex(data)) !== file.sha256) throw new ExtractError("IF-EXTRACT-HASH", `${file.name} does not match its hash`);
    files.set(file.name, data);
  }
  return { manifest, files };
}

export interface Answer {
  readonly status: "answered" | "unsupported";
  readonly question: string;
  readonly reason?: string;
  readonly columns?: readonly string[];
  readonly rows?: ReadonlyArray<ReadonlyArray<string | number | boolean | null>>;
  readonly window?: readonly [string, string] | null;
  readonly certified?: boolean;
  readonly metrics?: ExtractQuery["metrics"];
}

export interface Engine {
  readonly manifest: Manifest;
  ask(question: string): Promise<Answer>;
  close(): Promise<void>;
}

export interface Bundle {
  /** URL of duckdb-eh.wasm, served by the host. */
  readonly mainModule: string;
  /** URL of duckdb-browser-eh.worker.js, served by the host. */
  readonly mainWorker: string;
}

export function normalize(q: string): string {
  return q.toLowerCase().split(/\s+/).filter(Boolean).join(" ");
}

function plain(v: unknown): string | number | boolean | null {
  if (v === null || v === undefined) return null;
  if (typeof v === "bigint") return Number(v);
  if (typeof v === "number" || typeof v === "boolean" || typeof v === "string") return v;
  if (v instanceof Date) return v.toISOString();
  return String(v);
}

/** Load a verified extract into DuckDB-WASM. Each table is a view over its Parquet file. */
export async function openEngine(extract: Extract, bundle: Bundle, opts: { memoryLimit?: string } = {}): Promise<Engine> {
  const worker = new Worker(bundle.mainWorker);
  const db = new duckdb.AsyncDuckDB(new duckdb.VoidLogger(), worker);
  await db.instantiate(bundle.mainModule);
  const conn = await db.connect();
  // No extension is ever downloaded (DuckDB-WASM would fetch them from a remote repository),
  // and a memory guard (V03).
  await conn.query("SET autoinstall_known_extensions=false");
  await conn.query("SET autoload_known_extensions=false");
  await conn.query(`SET memory_limit='${(opts.memoryLimit ?? "512MB").replace(/[^0-9A-Za-z]/g, "")}'`);
  const lit = (s: string) => `'${s.replace(/'/g, "''")}'`;
  for (const file of extract.manifest.files) {
    await db.registerFileBuffer(file.name, extract.files.get(file.name) as Uint8Array);
    const cols = file.columns.map((c) => `${lit(c.name)}: ${lit(c.type)}`).join(", ");
    // Same statement as insightflow.browser.extract.view_sql (typed CSV, \N is NULL).
    await conn.query(
      `CREATE VIEW "${file.table.replace(/"/g, '""')}" AS SELECT * FROM read_csv(${lit(file.name)}, header=true, auto_detect=false, nullstr='\\N', allow_quoted_nulls=false, columns={${cols}})`,
    );
  }
  const byText = new Map(extract.manifest.queries.map((q) => [q.normalized, q]));
  return {
    manifest: extract.manifest,
    async ask(question: string): Promise<Answer> {
      const q = byText.get(normalize(question));
      if (!q) {
        return { status: "unsupported", question, reason: "This question is not part of the offline extract." };
      }
      // Decimals and big integers become doubles so values are plain JS numbers.
      const types = await conn.query(`DESCRIBE ${q.sql}`);
      const casts = types.toArray().map((r) => {
        const row = r.toJSON() as { column_name: string; column_type: string };
        const name = `"${row.column_name.replace(/"/g, '""')}"`;
        return /^(DECIMAL|HUGEINT|BIGINT|UBIGINT)/.test(row.column_type) ? `CAST(${name} AS DOUBLE) AS ${name}` : name;
      });
      const table = await conn.query(`SELECT ${casts.join(", ")} FROM (${q.sql})`);
      const keep = q.columns.map((c, i) => [c, i] as const).filter(([c]) => c.role !== "dimension_key");
      const rows = table.toArray().map((r) => {
        const values = Object.values(r.toJSON() as Record<string, unknown>);
        return keep.map(([, i]) => plain(values[i]));
      });
      return {
        status: "answered",
        question: q.question,
        columns: keep.map(([c]) => c.name),
        rows,
        window: q.window,
        certified: q.certified,
        metrics: q.metrics,
      };
    },
    async close() {
      await conn.close();
      await db.terminate();
      worker.terminate();
    },
  };
}
