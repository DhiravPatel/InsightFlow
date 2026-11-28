/** Browser-safe entry point: contract types, runtime validation, stream parsing, errors. */
export * from "./contract.generated.js";
export { ASK_RESPONSE_SCHEMA } from "./schema.generated.js";
export { ContractError, InsightFlowError } from "./errors.js";
export { parseSSE, type SSEMessage } from "./sse.js";
export type {
  ErrorBody,
  FeedbackInput,
  FeedbackRating,
  FeedbackReason,
  HowCalculated,
  StreamEvent,
  Suggestion,
  UserContextInput,
} from "./types.js";
export { parseAskResponse, validateAskResponse } from "./validate.js";
