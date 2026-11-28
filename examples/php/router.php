<?php

declare(strict_types=1);

// Example PHP host (T2: sidecar + PHP client): `php -S 127.0.0.1:8002 router.php`.
// Demo login only: see examples/shared/README.md. A real host (Laravel, CakePHP) builds $user
// from its own authenticated session.
require __DIR__ . '/../../packages/php/autoload.php';

use InsightFlow\Client;
use InsightFlow\Endpoint;

$users = json_decode((string) file_get_contents((string) getenv('IF_USERS')), true);
$path = parse_url($_SERVER['REQUEST_URI'], PHP_URL_PATH) ?: '/';
$who = $_COOKIE['demo_user'] ?? '';
$u = $users[$who] ?? null;
$user = $u === null ? null : ['tenantId' => $u['tenant_id'], 'userId' => $u['user_id'], 'roles' => $u['roles'] ?? [], 'timezone' => $u['timezone'] ?? 'UTC'];

if (str_starts_with($path, '/insights/')) {
    $client = new Client((string) getenv('IF_SIDECAR_URL'), (string) getenv('IF_SIDECAR_SECRET'));
    (new Endpoint($client))->handle($_SERVER['REQUEST_METHOD'], substr($path, strlen('/insights')), $_GET, getallheaders(), (string) file_get_contents('php://input'), $user, 'http://' . $_SERVER['HTTP_HOST'])->send();
    return;
}
if ($path === '/login') {
    $as = (string) ($_GET['as'] ?? '');
    if (isset($users[$as])) {
        setcookie('demo_user', $as, ['path' => '/', 'samesite' => 'Lax']);
    }
    header('Location: /', true, 303);
    return;
}
$static = ['/' => ['../shared/index.html', 'text/html; charset=utf-8'], '/static/insight-ask.js' => ['../../packages/ui/dist/insight-ask.js', 'text/javascript'], '/static/who.js' => ['../shared/who.js', 'text/javascript']];
if (isset($static[$path])) {
    header('Content-Type: ' . $static[$path][1]);
    readfile(__DIR__ . '/' . $static[$path][0]);
    return;
}
http_response_code(404);
