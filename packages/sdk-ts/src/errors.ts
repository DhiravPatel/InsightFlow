/**
 * Typed errors. `code` is the stable InsightFlow error code (`IF-<AREA>-<NAME>`); callers
 * should branch on it, never on `message`. Browser-safe (no Node imports).
 */
export class InsightFlowError extends Error {
  override readonly name = "InsightFlowError";
  readonly code: string;
  /** HTTP status from the sidecar or host endpoint; 0 when no response arrived. */
  readonly status: number;
  readonly correlationId: string | undefined;

  constructor(code: string, message: string, status = 0, correlationId?: string) {
    super(`${code}: ${message}`);
    this.code = code;
    this.status = status;
    this.correlationId = correlationId;
  }

  /** True for errors worth retrying later (rate limits, busy, sidecar unavailable). */
  get retryable(): boolean {
    return (
      this.code === "IF-SDK-UNAVAILABLE" ||
      this.code.startsWith("IF-EXEC-ADMISSION-RATE") ||
      this.code.startsWith("IF-EXEC-ADMISSION-BUSY") ||
      this.status === 503
    );
  }
}

/** The response did not match contract 2.x. */
export class ContractError extends InsightFlowError {
  readonly problems: readonly string[];
  constructor(problems: readonly string[], correlationId?: string) {
    super("IF-SDK-CONTRACT", `response does not match contract 2.0: ${problems.slice(0, 3).join("; ")}`, 0, correlationId);
    this.problems = problems;
  }
}
