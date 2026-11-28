<?php

declare(strict_types=1);

// Unit tests for the PHP client (no PHPUnit: no Composer in the zero-cost toolchain).
// Run: php packages/php/tests/run.php   (exit code 0 = all passed)
require __DIR__ . '/../autoload.php';

use InsightFlow\Client;
use InsightFlow\ContextToken;
use InsightFlow\Endpoint;
use InsightFlow\InsightFlowException;

$failures = 0;
$count = 0;
function check(string $name, callable $fn): void
{
    global $failures, $count;
    $count++;
    try {
        $fn();
        echo "ok   {$name}\n";
    } catch (\Throwable $e) {
        $failures++;
        echo "FAIL {$name}: " . $e->getMessage() . "\n";
    }
}
function same(mixed $a, mixed $b): void
{
    if ($a !== $b) {
        throw new \Exception('expected ' . var_export($b, true) . ', got ' . var_export($a, true));
    }
}
function code(callable $fn): string
{
    try {
        $fn();
    } catch (InsightFlowException $e) {
        return $e->getErrorCode();
    }
    return 'none';
}
function b64d(string $s): string
{
    return base64_decode(strtr($s, '-_', '+/') . str_repeat('=', (4 - strlen($s) % 4) % 4));
}

$secret = str_repeat('p', 40);
$user = ['tenantId' => 'acme', 'userId' => 'mgr.south', 'roles' => ['area_manager'], 'attributes' => ['region' => 'south'], 'timezone' => 'Asia/Kolkata'];

check('token is HS256 with the sidecar claim names', function () use ($secret, $user) {
    $t = ContextToken::sign($user, $secret, 120, 1800000000);
    [$h, $p, $s] = explode('.', $t);
    same(json_decode(b64d($h), true), ['alg' => 'HS256', 'typ' => 'JWT']);
    $c = json_decode(b64d($p), true);
    same([$c['sub'], $c['tenant_id'], $c['roles'], $c['iat'], $c['exp'], $c['aud'], $c['can_view_sql']], ['mgr.south', 'acme', ['area_manager'], 1800000000, 1800000120, 'insightflow-sidecar', false]);
    same(hash_equals(rtrim(strtr(base64_encode(hash_hmac('sha256', "{$h}.{$p}", $secret, true)), '+/', '-_'), '='), $s), true);
});
check('empty attributes encode as an object, not a list', function () use ($secret) {
    $p = explode('.', ContextToken::sign(['tenantId' => 'a', 'userId' => 'b'], $secret))[1];
    same(str_contains(b64d($p), '"attributes":{}'), true);
});
check('weak secret, bad ttl and bad identity are refused', function () use ($secret, $user) {
    same(code(fn () => ContextToken::sign($user, 'short')), 'IF-AUTH-WEAK-SECRET');
    same(code(fn () => ContextToken::sign($user, $secret, 901)), 'IF-AUTH-TOKEN-TTL');
    same(code(fn () => ContextToken::sign(['tenantId' => 'acme', 'userId' => 'has space'], $secret)), 'IF-AUTH-TOKEN-CLAIMS');
    same(code(fn () => ContextToken::sign(['tenantId' => 'acme', 'userId' => 'u', 'roles' => 'area_manager'], $secret)), 'IF-AUTH-TOKEN-CLAIMS');
    same(code(fn () => ContextToken::sign(['tenantId' => 'acme', 'userId' => 'u', 'attributes' => ['Bad' => 1]], $secret)), 'IF-AUTH-TOKEN-CLAIMS');
});
check('only loopback base URLs', function () use ($secret) {
    foreach (['http://10.0.0.5:8765', 'http://example.com', 'ftp://127.0.0.1', 'http://u:p@127.0.0.1:1', 'nope'] as $u) {
        same(code(fn () => new Client($u, $secret)), 'IF-SDK-CONFIG');
    }
    new Client('http://127.0.0.1:8765', $secret);
    new Client('http://localhost:8765/', $secret);
    new Client('http://[::1]:8765', $secret);
});
check('unreachable sidecar is IF-SDK-UNAVAILABLE', function () use ($secret, $user) {
    same(code(fn () => (new Client('http://127.0.0.1:9', $secret, 2.0))->ask('x', $user)), 'IF-SDK-UNAVAILABLE');
});
check('contract check', function () {
    same(code(fn () => Client::checkContract(['contract_version' => '3.0'])), 'IF-SDK-CONTRACT');
    same(code(fn () => Client::checkContract('x')), 'IF-SDK-CONTRACT');
});
check('endpoint protections run before any sidecar call', function () use ($secret, $user) {
    $e = new Endpoint(new Client('http://127.0.0.1:9', $secret, 2.0));
    $j = ['Content-Type' => 'application/json'];
    same($e->handle('POST', '/ask', [], $j + ['Origin' => 'https://evil.invalid'], '{"question":"x"}', $user, 'https://app.invalid')->status, 403);
    same($e->handle('POST', '/ask', [], ['Content-Type' => 'text/plain'], 'x', $user, 'https://app.invalid')->status, 415);
    same($e->handle('POST', '/ask', [], $j, '{"question":"x"}', null, 'https://app.invalid')->status, 401);
    same($e->handle('POST', '/ask', [], $j, str_repeat('a', 20000), $user, 'https://app.invalid')->status, 413);
    same($e->handle('POST', '/ask', [], $j, '[1]', $user, 'https://app.invalid')->status, 400);
    same($e->handle('DELETE', '/ask', [], [], '', $user, 'https://app.invalid')->status, 405);
    same($e->handle('GET', '/explain', [], [], '', $user, 'https://app.invalid')->status, 404);
    same($e->handle('POST', '/ask', [], $j, '{"question":"x"}', $user, 'https://app.invalid')->status, 502); // sidecar down
});

echo "\n{$count} tests, {$failures} failed\n";
exit($failures === 0 ? 0 : 1);
