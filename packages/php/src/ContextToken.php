<?php

declare(strict_types=1);

namespace InsightFlow;

/**
 * Signed context tokens for the sidecar (ADR-048): compact JWS, HS256 only, short-lived.
 * Server-side only. Claim names match insightflow.integrations.tokens.verify_context_token.
 *
 * $user keys: tenantId, userId (required); roles, orgUnitIds, persona, attributes, locale,
 * timezone, canViewSql, grantsValidUntil (\DateTimeInterface) (optional).
 */
final class ContextToken
{
    public const AUDIENCE = 'insightflow-sidecar';
    public const MIN_SECRET_BYTES = 32;
    public const MAX_TTL_SECONDS = 900;

    private const ID = '/^[A-Za-z0-9_.:@-]{1,128}$/';
    private const ROLE = '/^[A-Za-z0-9_.:-]{1,64}$/';
    private const ATTR = '/^[a-z][a-z0-9_]{0,63}$/';

    public static function sign(array $user, string $secret, int $ttlSeconds = 60, ?int $now = null): string
    {
        self::checkSecret($secret);
        if ($ttlSeconds < 1 || $ttlSeconds > self::MAX_TTL_SECONDS) {
            throw new InsightFlowException('IF-AUTH-TOKEN-TTL', 'ttlSeconds must be 1..' . self::MAX_TTL_SECONDS);
        }
        self::checkUser($user);
        $iat = $now ?? time();
        $claims = [
            'sub' => $user['userId'],
            'tenant_id' => $user['tenantId'],
            'roles' => array_values($user['roles'] ?? []),
            'org_unit_ids' => array_values($user['orgUnitIds'] ?? []),
            'attributes' => (object) ($user['attributes'] ?? []),
            'locale' => $user['locale'] ?? 'en-IN',
            'timezone' => $user['timezone'] ?? 'UTC',
            'can_view_sql' => ($user['canViewSql'] ?? false) === true,
            'iat' => $iat,
            'exp' => $iat + $ttlSeconds,
            'aud' => self::AUDIENCE,
        ];
        if (isset($user['persona'])) {
            $claims['persona'] = $user['persona'];
        }
        if (isset($user['grantsValidUntil']) && $user['grantsValidUntil'] instanceof \DateTimeInterface) {
            $claims['grants_valid_until'] = $user['grantsValidUntil']->getTimestamp();
        }
        $header = ['alg' => 'HS256', 'typ' => 'JWT'];
        $signing = self::b64(json_encode($header, JSON_THROW_ON_ERROR)) . '.'
            . self::b64(json_encode($claims, JSON_THROW_ON_ERROR | JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE));
        return $signing . '.' . self::b64(hash_hmac('sha256', $signing, $secret, true));
    }

    public static function checkSecret(string $secret): void
    {
        if (strlen($secret) < self::MIN_SECRET_BYTES) {
            throw new InsightFlowException('IF-AUTH-WEAK-SECRET', 'sidecar secret must be at least ' . self::MIN_SECRET_BYTES . ' bytes');
        }
    }

    public static function checkUser(array $user): void
    {
        $bad = static function (string $what): never {
            throw new InsightFlowException('IF-AUTH-TOKEN-CLAIMS', "invalid {$what} in user context");
        };
        if (!is_string($user['tenantId'] ?? null) || !preg_match(self::ID, $user['tenantId'])) {
            $bad('tenantId');
        }
        if (!is_string($user['userId'] ?? null) || !preg_match(self::ID, $user['userId'])) {
            $bad('userId');
        }
        foreach (['roles', 'orgUnitIds'] as $list) {
            if (isset($user[$list]) && !is_array($user[$list])) {
                $bad($list);
            }
            foreach ($user[$list] ?? [] as $r) {
                if (!is_string($r) || !preg_match(self::ROLE, $r)) {
                    $bad($list);
                }
            }
        }
        if (isset($user['persona']) && (!is_string($user['persona']) || !preg_match(self::ROLE, $user['persona']))) {
            $bad('persona');
        }
        foreach ($user['attributes'] ?? [] as $k => $v) {
            if (!is_string($k) || !preg_match(self::ATTR, $k) || !(is_string($v) || is_int($v) || is_bool($v))) {
                $bad('attribute');
            }
        }
    }

    private static function b64(string $raw): string
    {
        return rtrim(strtr(base64_encode($raw), '+/', '-_'), '=');
    }
}
