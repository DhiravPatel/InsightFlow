<?php

declare(strict_types=1);

namespace InsightFlow;

/**
 * Client for the InsightFlow sidecar (Topology T2) from PHP hosts (Laravel, CakePHP, plain PHP).
 *
 *   $if = new \InsightFlow\Client('http://127.0.0.1:8765', getenv('IF_SIDECAR_SECRET'));
 *   $answer = $if->ask('net sales last month', ['tenantId' => 'acme', 'userId' => $uid, 'roles' => $roles]);
 *
 * $user is YOUR authenticated user, never request input. Every call signs a fresh 60 s token.
 * Only loopback base URLs are accepted. Uses PHP stream contexts (no curl extension needed).
 * Responses are checked for contract 2.x (version, required fields, status and route values).
 */
final class Client
{
    private const STATUSES = ['answered', 'needs_clarification', 'denied', 'unsupported', 'partial', 'failed', 'abstained'];
    private const ROUTES = ['cache', 'verified_query', 'semantic', 'table_sql', 'rag', 'agentic', 'clarify', 'abstain', 'deny'];
    private const REQUIRED = ['contract_version', 'request_id', 'status', 'route', 'certified', 'answer', 'kpis', 'visualizations', 'citations', 'provenance', 'assumptions', 'limitations', 'cost'];

    private readonly string $baseUrl;

    public function __construct(
        string $baseUrl,
        private readonly string $secret,
        private readonly float $timeoutSeconds = 30.0,
        private readonly int $tokenTtlSeconds = 60,
    ) {
        $u = parse_url($baseUrl);
        if ($u === false || !in_array($u['scheme'] ?? '', ['http', 'https'], true) || !isset($u['host'])) {
            throw new InsightFlowException('IF-SDK-CONFIG', 'baseUrl must be an http(s) URL');
        }
        $host = trim($u['host'], '[]');
        $loopback = $host === 'localhost' || $host === '::1' || preg_match('/^127\.\d{1,3}\.\d{1,3}\.\d{1,3}$/', $host) === 1;
        if (!$loopback) {
            throw new InsightFlowException('IF-SDK-CONFIG', 'baseUrl must be a loopback address: the sidecar is never reachable over the network');
        }
        if (isset($u['user']) || isset($u['query']) || isset($u['fragment'])) {
            throw new InsightFlowException('IF-SDK-CONFIG', 'baseUrl must not carry credentials, a query or a fragment');
        }
        ContextToken::checkSecret($secret);
        $this->baseUrl = rtrim($baseUrl, '/');
    }

    /** @return array<string, mixed> the validated response contract */
    public function ask(string $question, array $user, ?string $conversationId = null): array
    {
        $resp = $this->json('POST', '/v1/ask', $user, $this->askBody($question, $conversationId));
        return self::checkContract($resp['body'], $resp['cid']);
    }

    /**
     * IX.11 event stream. $onEvent(string $event, array $data) is called per event; the last is
     * "done" (data['response'] validated) or "error". Returns the final response.
     *
     * @return array<string, mixed>
     */
    public function askStream(string $question, array $user, callable $onEvent, ?string $conversationId = null): array
    {
        [$fp, $status, $headers] = $this->open('POST', '/v1/ask/stream', $user, $this->askBody($question, $conversationId), 'text/event-stream');
        try {
            if ($status !== 200) {
                throw $this->errorFrom($status, (string) stream_get_contents($fp), $headers['x-correlation-id'] ?? null);
            }
            $event = 'message';
            $data = '';
            while (($line = fgets($fp)) !== false) {
                $line = rtrim($line, "\r\n");
                if ($line === '') {
                    if ($data !== '') {
                        $doc = json_decode($data, true, 64, JSON_THROW_ON_ERROR);
                        if ($event === 'done') {
                            $final = self::checkContract($doc['response'] ?? null, $headers['x-correlation-id'] ?? null);
                            $onEvent('done', ['response' => $final]);
                            return $final;
                        }
                        $onEvent($event, $doc);
                        if ($event === 'error') {
                            throw new InsightFlowException((string) ($doc['code'] ?? 'IF-INTERNAL'), (string) ($doc['message'] ?? 'stream error'), 200);
                        }
                    }
                    $event = 'message';
                    $data = '';
                } elseif (str_starts_with($line, 'event:')) {
                    $event = ltrim(substr($line, 6));
                } elseif (str_starts_with($line, 'data:')) {
                    $data .= ($data === '' ? '' : "\n") . ltrim(substr($line, 5), ' ');
                }
            }
            throw new InsightFlowException('IF-SDK-STREAM-ENDED', 'stream ended without a done event', 200);
        } finally {
            fclose($fp);
        }
    }

    /** @return list<array<string, mixed>> */
    public function suggestions(array $user, string $prefix = '', int $limit = 8): array
    {
        $q = http_build_query(array_filter(['prefix' => $prefix, 'limit' => $limit], static fn ($v) => $v !== ''));
        return $this->json('GET', '/v1/suggestions?' . $q, $user)['body']['suggestions'];
    }

    /** @return array<string, mixed> */
    public function howCalculated(string $requestId, array $user): array
    {
        return $this->json('GET', '/v1/answers/' . self::requestId($requestId) . '/how', $user)['body'];
    }

    public function feedback(string $requestId, array $user, string $rating, ?string $reason = null, string $comment = ''): void
    {
        $body = ['rating' => $rating];
        if ($reason !== null) {
            $body['reason'] = $reason;
        }
        if ($comment !== '') {
            $body['comment'] = $comment;
        }
        $this->json('POST', '/v1/answers/' . self::requestId($requestId) . '/feedback', $user, $body);
    }

    /** @return array{status: string, contract_version: string} */
    public function health(): array
    {
        return $this->json('GET', '/v1/health', null)['body'];
    }

    /**
     * Forward a raw call (used by Endpoint to proxy browser requests).
     *
     * @return array{status: int, headers: array<string, string>, body: string}
     */
    public function raw(string $method, string $path, array $user, ?array $body = null, string $accept = 'application/json'): array
    {
        [$fp, $status, $headers] = $this->open($method, $path, $user, $body, $accept);
        try {
            return ['status' => $status, 'headers' => $headers, 'body' => (string) stream_get_contents($fp)];
        } finally {
            fclose($fp);
        }
    }

    // -- internals ---------------------------------------------------------------------------

    private function askBody(string $question, ?string $conversationId): array
    {
        if (trim($question) === '' || mb_strlen($question) > 2000) {
            throw new InsightFlowException('IF-REQUEST-INVALID', 'question must be 1..2000 characters');
        }
        $body = ['question' => $question];
        if ($conversationId !== null) {
            $body['conversation_id'] = $conversationId;
        }
        return $body;
    }

    private static function requestId(string $id): string
    {
        if (!preg_match('/^[0-9a-f]{32}$/', $id)) {
            throw new InsightFlowException('IF-REQUEST-UNKNOWN', 'unknown request_id', 404);
        }
        return $id;
    }

    /** @return array{body: mixed, cid: ?string} */
    private function json(string $method, string $path, ?array $user, ?array $body = null): array
    {
        [$fp, $status, $headers] = $this->open($method, $path, $user, $body, 'application/json');
        try {
            $text = (string) stream_get_contents($fp);
        } finally {
            fclose($fp);
        }
        $cid = $headers['x-correlation-id'] ?? null;
        if ($status < 200 || $status >= 300) {
            throw $this->errorFrom($status, $text, $cid);
        }
        try {
            return ['body' => json_decode($text, true, 512, JSON_THROW_ON_ERROR), 'cid' => $cid];
        } catch (\JsonException) {
            throw new InsightFlowException('IF-SDK-CONTRACT', 'sidecar response is not JSON', $status, $cid);
        }
    }

    /** @return array{0: resource, 1: int, 2: array<string, string>} */
    private function open(string $method, string $path, ?array $user, ?array $body, string $accept): array
    {
        $headers = ["Accept: {$accept}", 'Connection: close'];
        if ($user !== null) {
            $headers[] = 'Authorization: Bearer ' . ContextToken::sign($user, $this->secret, $this->tokenTtlSeconds);
        }
        $content = null;
        if ($body !== null) {
            $content = json_encode($body, JSON_THROW_ON_ERROR | JSON_UNESCAPED_UNICODE);
            $headers[] = 'Content-Type: application/json';
        }
        $opts = ['http' => [
            'method' => $method,
            'header' => implode("\r\n", $headers),
            'ignore_errors' => true,
            'timeout' => $this->timeoutSeconds,
            'follow_location' => 0,
            'protocol_version' => 1.1,
        ]];
        if ($content !== null) {
            $opts['http']['content'] = $content;
        }
        $fp = @fopen($this->baseUrl . $path, 'r', false, stream_context_create($opts));
        if ($fp === false) {
            throw new InsightFlowException('IF-SDK-UNAVAILABLE', 'the sidecar is unreachable');
        }
        $meta = stream_get_meta_data($fp);
        if (!empty($meta['timed_out'])) {
            fclose($fp);
            throw new InsightFlowException('IF-SDK-TIMEOUT', 'the sidecar did not answer in time');
        }
        $status = 0;
        $out = [];
        foreach ($meta['wrapper_data'] ?? [] as $h) {
            if (preg_match('#^HTTP/\S+\s+(\d{3})#', $h, $m)) {
                $status = (int) $m[1];
                $out = [];
            } elseif (str_contains($h, ':')) {
                [$k, $v] = explode(':', $h, 2);
                $out[strtolower(trim($k))] = trim($v);
            }
        }
        return [$fp, $status, $out];
    }

    private function errorFrom(int $status, string $text, ?string $cid): InsightFlowException
    {
        $doc = json_decode($text, true);
        $code = is_array($doc) && is_string($doc['error']['code'] ?? null) ? $doc['error']['code'] : "IF-SDK-HTTP-{$status}";
        $msg = is_array($doc) && is_string($doc['error']['message'] ?? null) ? $doc['error']['message'] : "sidecar returned HTTP {$status}";
        return new InsightFlowException($code, $msg, $status, $cid);
    }

    /** @return array<string, mixed> */
    public static function checkContract(mixed $doc, ?string $cid = null): array
    {
        $problems = [];
        if (!is_array($doc)) {
            throw new InsightFlowException('IF-SDK-CONTRACT', 'response is not an object', 0, $cid);
        }
        if (!is_string($doc['contract_version'] ?? null) || !preg_match('/^2\.\d+$/', $doc['contract_version'])) {
            $problems[] = 'unsupported contract version';
        }
        foreach (self::REQUIRED as $k) {
            if (!array_key_exists($k, $doc)) {
                $problems[] = "missing {$k}";
            }
        }
        if (!in_array($doc['status'] ?? null, self::STATUSES, true)) {
            $problems[] = 'unknown status';
        }
        if (!in_array($doc['route'] ?? null, self::ROUTES, true)) {
            $problems[] = 'unknown route';
        }
        if ($problems) {
            throw new InsightFlowException('IF-SDK-CONTRACT', 'response does not match contract 2.0: ' . implode('; ', $problems), 0, $cid);
        }
        return $doc;
    }
}
