<?php

declare(strict_types=1);

namespace InsightFlow;

/**
 * Browser endpoint for <insight-ask> in a PHP host: the same routes, statuses and protections
 * as the Python adapters and the Node createAskHandler (IF-SYS-114-V03).
 *
 *   // routes/insights.php (Laravel) or a CakePHP controller action, mounted at /insights
 *   $endpoint = new \InsightFlow\Endpoint($client);
 *   $endpoint->handle($_SERVER['REQUEST_METHOD'], $subPath, $_GET, getallheaders(),
 *       file_get_contents('php://input'), currentUserOrNull())->send();
 *
 * Identity comes only from $user (built from YOUR session); body fields other than the
 * allow-listed ones are dropped. POSTs must be JSON and same-origin (CSRF); bodies are capped.
 */
final class Endpoint
{
    public function __construct(
        private readonly Client $client,
        private readonly array $allowedOrigins = [],
        private readonly int $maxBodyBytes = 16384,
    ) {
    }

    /**
     * @param array<string, string> $query
     * @param array<string, string> $headers request headers (any case)
     * @param array<string, mixed>|null $user the signed-in user, or null
     */
    public function handle(string $method, string $path, array $query, array $headers, string $body, ?array $user, string $selfOrigin): EndpointResponse
    {
        $h = array_change_key_case($headers, CASE_LOWER);
        $method = strtoupper($method);
        $path = '/' . ltrim($path, '/');
        try {
            if ($method !== 'GET' && $method !== 'POST') {
                return EndpointResponse::error(405, 'IF-REQUEST-METHOD', 'method not allowed');
            }
            if ($method === 'POST') {
                $origin = $h['origin'] ?? null;
                if ($origin !== null && $origin !== $selfOrigin && !in_array($origin, $this->allowedOrigins, true)) {
                    return EndpointResponse::error(403, 'IF-AUTH-ORIGIN', 'cross-origin request refused');
                }
                $ctype = strtolower(trim(explode(';', $h['content-type'] ?? '')[0]));
                if ($ctype !== 'application/json') {
                    return EndpointResponse::error(415, 'IF-REQUEST-MEDIA', 'content-type must be application/json');
                }
            }
            if ($user === null) {
                return EndpointResponse::error(401, 'IF-AUTH-TOKEN-MISSING', 'sign in to ask questions');
            }
            if ($method === 'POST' && strlen($body) > $this->maxBodyBytes) {
                return EndpointResponse::error(413, 'IF-REQUEST-TOO-LARGE', 'request body is too large');
            }
            if ($method === 'POST' && ($path === '/ask' || $path === '/ask/stream')) {
                $doc = self::object($body);
                $fwd = array_intersect_key($doc, ['question' => 1, 'conversation_id' => 1]);
                $stream = $path === '/ask/stream';
                return EndpointResponse::from($this->client->raw('POST', $stream ? '/v1/ask/stream' : '/v1/ask', $user, $fwd, $stream ? 'text/event-stream' : 'application/json'));
            }
            if ($method === 'GET' && $path === '/suggestions') {
                $q = http_build_query(array_intersect_key($query, ['prefix' => 1, 'limit' => 1]));
                return EndpointResponse::from($this->client->raw('GET', '/v1/suggestions' . ($q !== '' ? "?{$q}" : ''), $user));
            }
            if (preg_match('#^/answers/([0-9a-f]{32})/(how|feedback)$#', $path, $m)) {
                if ($m[2] === 'how' && $method === 'GET') {
                    return EndpointResponse::from($this->client->raw('GET', "/v1/answers/{$m[1]}/how", $user));
                }
                if ($m[2] === 'feedback' && $method === 'POST') {
                    $fwd = array_intersect_key(self::object($body), ['rating' => 1, 'reason' => 1, 'comment' => 1]);
                    return EndpointResponse::from($this->client->raw('POST', "/v1/answers/{$m[1]}/feedback", $user, $fwd));
                }
            }
            return EndpointResponse::error(404, 'IF-REQUEST-UNKNOWN', 'not found');
        } catch (InsightFlowException $e) {
            $status = $e->getHttpStatus() ?: ($e->getErrorCode() === 'IF-SDK-TIMEOUT' ? 504 : 502);
            return EndpointResponse::error($status, $e->getErrorCode(), preg_replace('/^[A-Z0-9-]+: /', '', $e->getMessage()) ?? 'error');
        }
    }

    /** @return array<string, mixed> */
    private static function object(string $body): array
    {
        try {
            $doc = json_decode($body === '' ? '{}' : $body, true, 64, JSON_THROW_ON_ERROR);
        } catch (\JsonException) {
            throw new InsightFlowException('IF-REQUEST-INVALID', 'request body is not valid JSON', 400);
        }
        if (!is_array($doc) || array_is_list($doc) && $doc !== []) {
            throw new InsightFlowException('IF-REQUEST-INVALID', 'request body must be a JSON object', 400);
        }
        return $doc;
    }
}
