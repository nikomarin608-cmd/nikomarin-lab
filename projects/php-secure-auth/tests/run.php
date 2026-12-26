<?php
declare(strict_types=1);

require __DIR__ . '/../src/Auth.php';

use SecureAuth\Auth;
use SecureAuth\AuthException;
use SecureAuth\RateLimitException;
use SecureAuth\ValidationException;

$passed = 0;
$failed = 0;

function check(string $name, bool $cond): void
{
    global $passed, $failed;
    if ($cond) {
        $passed++;
        echo "ok   - $name\n";
    } else {
        $failed++;
        echo "FAIL - $name\n";
    }
}

/** Fresh in-memory DB + controllable clock. Low hash cost: tests only. */
function makeAuth(int &$now, array $config = []): array
{
    $pdo = new PDO('sqlite::memory:');
    $auth = new Auth($pdo, static function () use (&$now): int { return $now; },
        $config + ['hash_options' => ['cost' => 4]]);
    $auth->migrate();
    return [$auth, $pdo];
}

function throws(callable $fn, string $class, ?string $message = null): bool
{
    try {
        $fn();
        return false;
    } catch (Throwable $e) {
        return $e instanceof $class && ($message === null || $e->getMessage() === $message);
    }
}

$pw = 'correct horse battery';

// 1-2: register + login + hashed storage
$now = 1_700_000_000;
[$auth, $pdo] = makeAuth($now);
$uid = $auth->register('  Alice@Example.com ', $pw);
$login = $auth->login('alice@example.com', $pw, '203.0.113.1');
check('register + login, session validates to user',
    $login['user_id'] === $uid && $auth->validateSession($login['session_token']) === $uid);
$stored = (string) $pdo->query('SELECT password_hash FROM users')->fetchColumn();
check('password stored as password_hash, not plaintext',
    $stored !== $pw && password_verify($pw, $stored));

// 3-5: validation
check('weak password rejected',
    throws(fn() => $auth->register('b@example.com', 'short'), ValidationException::class));
check('invalid email rejected',
    throws(fn() => $auth->register('not-an-email', $pw), ValidationException::class));
check('duplicate email rejected generically',
    throws(fn() => $auth->register('alice@example.com', $pw),
        ValidationException::class, 'Unable to register with those details.'));

// 6-7: generic login errors, no user-existence leak
check('wrong password -> generic error',
    throws(fn() => $auth->login('alice@example.com', 'wrong password!', '203.0.113.2'),
        AuthException::class, 'Invalid credentials.'));
check('unknown user -> identical generic error',
    throws(fn() => $auth->login('ghost@example.com', $pw, '203.0.113.3'),
        AuthException::class, 'Invalid credentials.'));

// 8: SQL injection is inert data
check('SQL injection in login email fails generically',
    throws(fn() => $auth->login("' OR '1'='1' --", $pw, '203.0.113.4'),
        AuthException::class, 'Invalid credentials.'));
check('SQL injection in password fails, users table intact',
    throws(fn() => $auth->login('alice@example.com', "' OR 1=1; DROP TABLE users; --", '203.0.113.5'),
        AuthException::class, 'Invalid credentials.')
    && (int) $pdo->query('SELECT COUNT(*) FROM users')->fetchColumn() === 1);

// 9-11: rate limiting per account, per IP, and window expiry
$now = 1_700_000_000;
[$auth] = makeAuth($now);
$auth->register('carol@example.com', $pw);
for ($i = 0; $i < 5; $i++) {
    throws(fn() => $auth->login('carol@example.com', 'nope nope nope', '198.51.100.' . $i),
        AuthException::class);
}
check('rate limit per account: correct password blocked after 5 failures (rotating IPs)',
    throws(fn() => $auth->login('carol@example.com', $pw, '198.51.100.99'),
        RateLimitException::class));

$now = 1_700_000_000;
[$auth] = makeAuth($now);
$auth->register('dave@example.com', $pw);
for ($i = 0; $i < 5; $i++) {
    throws(fn() => $auth->login("user$i@example.com", 'nope nope nope', '192.0.2.7'),
        AuthException::class);
}
check('rate limit per IP: fresh account blocked from a burned IP',
    throws(fn() => $auth->login('dave@example.com', $pw, '192.0.2.7'),
        RateLimitException::class));
$now += 901; // past the 15-minute window
check('rate limit lifts after the window passes',
    $auth->login('dave@example.com', $pw, '192.0.2.7')['user_id'] > 0);

// 12-15: session token storage, rotation on login, expiry, logout
$now = 1_700_000_000;
[$auth, $pdo] = makeAuth($now, ['session_ttl' => 3600]);
$uid = $auth->register('erin@example.com', $pw);
$first = $auth->login('erin@example.com', $pw, '203.0.113.10');
$rawInDb = (int) $pdo->query(
    'SELECT COUNT(*) FROM sessions WHERE token_hash = ' . $pdo->quote($first['session_token'])
)->fetchColumn();
$hashInDb = (int) $pdo->query(
    'SELECT COUNT(*) FROM sessions WHERE token_hash = ' . $pdo->quote(hash('sha256', $first['session_token']))
)->fetchColumn();
check('session token stored hashed, never raw', $rawInDb === 0 && $hashInDb === 1);

$second = $auth->login('erin@example.com', $pw, '203.0.113.10', $first['session_token']);
check('login rotates session (old token dead, new token live, anti-fixation)',
    $second['session_token'] !== $first['session_token']
    && $auth->validateSession($first['session_token']) === null
    && $auth->validateSession($second['session_token']) === $uid);

$now += 3601;
check('expired session rejected', $auth->validateSession($second['session_token']) === null);

$third = $auth->login('erin@example.com', $pw, '203.0.113.10');
$auth->logout($third['session_token']);
check('logout invalidates session', $auth->validateSession($third['session_token']) === null);

// 16-18: remember-me rotation, theft detection, expiry
$now = 1_700_000_000;
[$auth, $pdo] = makeAuth($now, ['remember_ttl' => 86400]);
$uid = $auth->register('frank@example.com', $pw);
$session = $auth->login('frank@example.com', $pw, '203.0.113.20')['session_token'];
$cookie1 = $auth->createRememberToken($uid);
$consumed = $auth->consumeRememberToken($cookie1);
check('remember-me consume succeeds and rotates validator',
    $consumed !== null && $consumed['user_id'] === $uid && $consumed['cookie'] !== $cookie1
    && explode(':', $consumed['cookie'])[0] === explode(':', $cookie1)[0]);

$cookie2 = $consumed['cookie'];
check('replaying old validator = theft: rejected, all tokens+sessions revoked',
    $auth->consumeRememberToken($cookie1) === null
    && $auth->consumeRememberToken($cookie2) === null
    && $auth->validateSession($session) === null
    && (int) $pdo->query('SELECT COUNT(*) FROM remember_tokens')->fetchColumn() === 0);

$cookie3 = $auth->createRememberToken($uid);
$now += 86401;
check('expired remember-me cookie rejected', $auth->consumeRememberToken($cookie3) === null);

// 19: CSRF
$now = 1_700_000_000;
[$auth] = makeAuth($now);
$auth->register('gina@example.com', $pw);
$auth->register('hank@example.com', $pw);
$s1 = $auth->login('gina@example.com', $pw, '203.0.113.30')['session_token'];
$s2 = $auth->login('hank@example.com', $pw, '203.0.113.31')['session_token'];
$csrf = $auth->issueCsrfToken($s1);
check('CSRF token verifies for its session only',
    $csrf !== null
    && $auth->verifyCsrfToken($s1, $csrf)
    && !$auth->verifyCsrfToken($s1, strrev($csrf))
    && !$auth->verifyCsrfToken($s2, $csrf)
    && !$auth->verifyCsrfToken($s1, ''));

echo "\n$passed passed, $failed failed\n";
exit($failed === 0 ? 0 : 1);
