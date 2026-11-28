<?php

declare(strict_types=1);

// Driven by tests/integration/sidecar/test_php_client.py: calls a real Python sidecar through
// the PHP Client (tokens signed here, verified in Python) and prints the results as JSON.
require __DIR__ . '/../autoload.php';

use InsightFlow\Client;
use InsightFlow\InsightFlowException;

$plan = json_decode((string) stream_get_contents(STDIN), true, 64, JSON_THROW_ON_ERROR);
$c = new Client($plan['base'], $plan['secret'], 60.0);
$answers = [];
foreach ($plan['cases'] as $case) {
    $answers[] = $c->ask($case['question'], $case['user'], $case['conversationId'] ?? null);
}
$events = [];
$final = $c->askStream($plan['stream']['question'], $plan['stream']['user'], function (string $e, array $d) use (&$events) {
    $events[] = $e;
});
$first = $answers[0];
$how = $c->howCalculated($first['request_id'], $plan['cases'][0]['user']);
try {
    $c->howCalculated($first['request_id'], $plan['foreign']);
    $foreign = 'none';
} catch (InsightFlowException $e) {
    $foreign = $e->getErrorCode() . ':' . $e->getHttpStatus();
}
$c->feedback($first['request_id'], $plan['cases'][0]['user'], 'down', 'wrong_scope', 'from php');
echo json_encode([
    'answers' => $answers,
    'events' => $events,
    'final' => $final,
    'suggestions' => $c->suggestions($plan['suggestions']['user'], $plan['suggestions']['prefix'], 5),
    'how' => $how,
    'foreign' => $foreign,
    'health' => $c->health(),
], JSON_THROW_ON_ERROR | JSON_UNESCAPED_UNICODE | JSON_PRESERVE_ZERO_FRACTION);
