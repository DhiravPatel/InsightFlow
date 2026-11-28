<?php

declare(strict_types=1);

namespace InsightFlow;

/**
 * Typed error. Branch on getErrorCode() (stable "IF-<AREA>-<NAME>" codes), never on the message.
 */
final class InsightFlowException extends \RuntimeException
{
    public function __construct(
        private readonly string $errorCode,
        string $message,
        private readonly int $httpStatus = 0,
        private readonly ?string $correlationId = null,
    ) {
        parent::__construct("{$errorCode}: {$message}");
    }

    public function getErrorCode(): string
    {
        return $this->errorCode;
    }

    public function getHttpStatus(): int
    {
        return $this->httpStatus;
    }

    public function getCorrelationId(): ?string
    {
        return $this->correlationId;
    }

    public function isRetryable(): bool
    {
        return $this->errorCode === 'IF-SDK-UNAVAILABLE'
            || str_starts_with($this->errorCode, 'IF-EXEC-ADMISSION-RATE')
            || str_starts_with($this->errorCode, 'IF-EXEC-ADMISSION-BUSY')
            || $this->httpStatus === 503;
    }
}
