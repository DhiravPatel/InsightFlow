<?php

declare(strict_types=1);

namespace InsightFlow;

/** An HTTP response produced by Endpoint; call send() or copy it into your framework's response. */
final class EndpointResponse
{
    private const SECURITY = ['Cache-Control' => 'no-store', 'X-Content-Type-Options' => 'nosniff', 'Referrer-Policy' => 'no-referrer'];

    /** @param array<string, string> $headers */
    public function __construct(public readonly int $status, public readonly array $headers, public readonly string $body)
    {
    }

    public static function error(int $status, string $code, string $message): self
    {
        return new self($status, ['Content-Type' => 'application/json; charset=utf-8'] + self::SECURITY, json_encode(['error' => ['code' => $code, 'message' => $message]], JSON_THROW_ON_ERROR | JSON_UNESCAPED_SLASHES));
    }

    /** @param array{status: int, headers: array<string, string>, body: string} $raw */
    public static function from(array $raw): self
    {
        $h = self::SECURITY;
        if (isset($raw['headers']['content-type'])) {
            $h['Content-Type'] = $raw['headers']['content-type'];
        }
        if (isset($raw['headers']['x-correlation-id'])) {
            $h['X-Correlation-Id'] = $raw['headers']['x-correlation-id'];
        }
        return new self($raw['status'], $h, $raw['body']);
    }

    public function send(): void
    {
        http_response_code($this->status);
        foreach ($this->headers as $k => $v) {
            header("{$k}: {$v}");
        }
        echo $this->body;
    }
}
