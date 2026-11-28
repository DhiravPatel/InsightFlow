<?php

declare(strict_types=1);

// For hosts without Composer: require __DIR__ . '/autoload.php';
spl_autoload_register(static function (string $class): void {
    if (str_starts_with($class, 'InsightFlow\\')) {
        $file = __DIR__ . '/src/' . str_replace('\\', '/', substr($class, strlen('InsightFlow\\'))) . '.php';
        if (is_file($file)) {
            require $file;
        }
    }
});
