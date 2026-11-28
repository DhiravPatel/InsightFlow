<?php

declare(strict_types=1);

// Test-only host app for the adapter matrix: `php -S 127.0.0.1:PORT tests/host.php`.
// The "session" is the X-Test-Session header mapped to users from IF_TEST_USERS (JSON); a real
// host reads its own session. Everything else is the shipped Endpoint and Client.
require __DIR__ . '/../autoload.php';

use InsightFlow\Client;
use InsightFlow\Endpoint;

$path = parse_url($_SERVER['REQUEST_URI'], PHP_URL_PATH) ?: '/';
if (!str_starts_with($path, '/insights/')) {
    http_response_code(404);
    return;
}
$users = json_decode((string) getenv('IF_TEST_USERS'), true) ?: [];
$headers = getallheaders();
$session = $headers['X-Test-Session'] ?? $headers['x-test-session'] ?? null;
$user = is_string($session) ? ($users[$session] ?? null) : null;
$client = new Client((string) getenv('IF_SIDECAR_URL'), (string) getenv('IF_SIDECAR_SECRET'), 60.0);
(new Endpoint($client))->handle(
    $_SERVER['REQUEST_METHOD'],
    substr($path, strlen('/insights')),
    $_GET,
    $headers,
    (string) file_get_contents('php://input'),
    $user,
    'http://' . ($_SERVER['HTTP_HOST'] ?? '127.0.0.1'),
)->send();
