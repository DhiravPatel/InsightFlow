/** Request/response shapes around AskResponse (contract 2.0). Browser-safe. */
import type { AskResponse } from "./contract.generated.js";

/** Trusted identity of the *host's* authenticated user (ADR-002). Never built from user input. */
export interface UserContextInput {
  readonly tenantId: string;
  readonly userId: string;
  readonly roles?: readonly string[];
  readonly orgUnitIds?: readonly string[];
  readonly persona?: string;
  readonly attributes?: Readonly<Record<string, string | number | boolean>>;
  /** BCP 47, default "en-IN". */
  readonly locale?: string;
  /** IANA zone, default "UTC". */
  readonly timezone?: string;
  readonly canViewSql?: boolean;
  /** Time-bound grants fail closed after this instant (OH-06). */
  readonly grantsValidUntil?: Date;
}

export interface Suggestion {
  readonly text: string;
  readonly kind: "verified_query" | "kpi";
  readonly metric_ids: readonly string[];
}

export interface HowCalculated {
  readonly request_id: string;
  readonly steps: readonly string[];
  readonly metrics: ReadonlyArray<{
    readonly id: string;
    readonly label: string;
    readonly version: number;
    readonly definition: string;
  }>;
}

export type FeedbackRating = "up" | "down";
export type FeedbackReason =
  | "wrong_number"
  | "wrong_metric"
  | "wrong_scope"
  | "wrong_period"
  | "unclear"
  | "slow"
  | "other";

export interface FeedbackInput {
  readonly rating: FeedbackRating;
  readonly reason?: FeedbackReason;
  readonly comment?: string;
}

/** IX.11 stream events, in this order: accepted, understanding, route, (clarification | plan),
 * query_started*, kpis, chart, narrative_delta*, claims_verified, done. `error` ends a stream
 * that failed. Unknown event names are passed through for forward compatibility. */
export type StreamEvent =
  | { readonly event: "done"; readonly response: AskResponse }
  | { readonly event: "error"; readonly code: string; readonly message: string }
  | { readonly event: string; readonly [key: string]: unknown };

export interface ErrorBody {
  readonly error: { readonly code: string; readonly message: string };
}
