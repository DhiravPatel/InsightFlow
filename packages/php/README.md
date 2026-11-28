# insightflow/client (PHP)

Client for the InsightFlow **sidecar** (Topology T2), for PHP hosts: Laravel, CakePHP (including
legacy 2.x on PHP 8.1+) and plain PHP. It has no dependencies: PHP ≥ 8.1 with the bundled
`json` and `hash` extensions; `curl` is not needed.

```sh
export IF_SIDECAR_SECRET="$(openssl rand -hex 32)"        # shared with your PHP app only
insightflow sidecar --config insightflow.yaml --port 8765  # loopback only
```

## Ask from your backend

```php
require 'vendor/autoload.php';   // or: require 'path/to/packages/php/autoload.php';

$if = new \InsightFlow\Client('http://127.0.0.1:8765', getenv('IF_SIDECAR_SECRET'));
// $user comes from YOUR authenticated session, never from request input.
$user = ['tenantId' => 'acme', 'userId' => $auth->id(), 'roles' => $auth->roles(), 'timezone' => 'Asia/Kolkata'];

$answer = $if->ask('net sales last month', $user);
echo $answer['answer'];             // status, kpis, citations, limitations ... (contract 2.0)
```

Each call signs a fresh HS256 context token that lives 60 s.

Errors are thrown as `InsightFlow\InsightFlowException`. Branch on `getErrorCode()`, for
example `IF-AUTH-TOKEN-EXPIRED`, `IF-EXEC-ADMISSION-RATE` or `IF-SDK-UNAVAILABLE`, and use
`isRetryable()`.

Responses are associative arrays, so an empty JSON object comes back as `[]`. Do not
`json_encode` a response back to a browser; use `Endpoint`, which forwards the sidecar's
bytes untouched.

## Give `<insight-ask>` a route

```php
// Mounted at /insights in your router or a controller action:
$endpoint = new \InsightFlow\Endpoint($if);
$endpoint->handle(
    $_SERVER['REQUEST_METHOD'], $subPath /* e.g. "/ask" */, $_GET, getallheaders(),
    file_get_contents('php://input'), $userOrNull, 'https://' . $_SERVER['HTTP_HOST']
)->send();
```

The routes, status codes and protections are the same as in the Python adapters and the Node
handler. That covers identity only from `$user`, allow-listed body fields, same-origin JSON
POSTs and body caps.

One difference: answer streams (`/ask/stream`) are buffered and forwarded in one piece,
because PHP's request model buffers the response.

## Tests

```sh
php packages/php/tests/run.php   # unit tests, no PHPUnit or Composer needed
```

The pytest suite also runs the PHP client and endpoint against a real sidecar. See
`tests/integration/sidecar/test_php_client.py` and the adapter matrix.
