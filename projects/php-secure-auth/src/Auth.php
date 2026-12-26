<?php
declare(strict_types=1);

namespace SecureAuth;

use InvalidArgumentException;
use PDO;

final class ValidationException extends InvalidArgumentException {}
class AuthException extends \RuntimeException {}
final class RateLimitException extends AuthException {}

/**
 * Dependency-free authentication primitives for PHP 8.3.
 *
 * Security properties (see README for limits):
 *  - passwords hashed with password_hash(), checked with password_verify()
 *  - unknown account and wrong password return the same generic error,
 *    and the unknown-account path still runs a verify (timing levelling)
 *  - failed logins are rate-limited per account and per IP
 *  - session / remember-me / CSRF tokens are random; only SHA-256 hashes
 *    of them are stored, never the raw token
 *  - login rotates (invalidates) any pre-login session token: anti-fixation
 *  - remember-me uses selector/validator with validator rotation; reuse of
 *    an old validator is treated as theft and revokes everything
 *  - every query is a prepared statement (SQL injection is inert data)
 */
final class Auth
{
    private \Closure $clock;
    private int $sessionTtl;
    private int $rememberTtl;
    private int $maxAttempts;
    private int $attemptWindow;
    private array $hashOptions;
    private ?string $dummyHash = null;

    /**
     * @param null|callable():int $clock injectable clock (unix seconds), for tests
     * @param array{session_ttl?:int,remember_ttl?:int,max_attempts?:int,
     *              attempt_window?:int,hash_options?:array} $config
     */
    public function __construct(private PDO $pdo, ?callable $clock = null, array $config = [])
    {
        $this->pdo->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
        $this->clock = $clock !== null ? \Closure::fromCallable($clock) : static fn(): int => time();
        $this->sessionTtl    = $config['session_ttl']    ?? 3600;
        $this->rememberTtl   = $config['remember_ttl']   ?? 30 * 24 * 3600;
        $this->maxAttempts   = $config['max_attempts']   ?? 5;
        $this->attemptWindow = $config['attempt_window'] ?? 900;
        $this->hashOptions   = $config['hash_options']   ?? [];
    }

    public function migrate(): void
    {
        $this->pdo->exec('PRAGMA foreign_keys = ON');
        $this->pdo->exec(<<<'SQL'
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                token_hash TEXT NOT NULL UNIQUE,
                csrf_hash TEXT,
                expires_at INTEGER NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS remember_tokens (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                selector TEXT NOT NULL UNIQUE,
                validator_hash TEXT NOT NULL,
                expires_at INTEGER NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS login_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL,
                ip TEXT NOT NULL,
                attempted_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_attempts_email ON login_attempts(email, attempted_at);
            CREATE INDEX IF NOT EXISTS idx_attempts_ip    ON login_attempts(ip, attempted_at);
            SQL);
    }

    // ---------------------------------------------------------------- users

    /** @throws ValidationException */
    public function register(string $email, string $password): int
    {
        $email = $this->normalizeEmail($email);
        if (filter_var($email, FILTER_VALIDATE_EMAIL) === false || strlen($email) > 254) {
            throw new ValidationException('A valid email address is required.');
        }
        // 72-byte ceiling: bcrypt silently truncates beyond it, so reject
        // instead of pretending the extra bytes add security.
        $len = strlen($password);
        if ($len < 12 || $len > 72) {
            throw new ValidationException('Password must be 12-72 bytes.');
        }
        $stmt = $this->pdo->prepare(
            'INSERT INTO users (email, password_hash, created_at) VALUES (?, ?, ?)'
        );
        try {
            $stmt->execute([
                $email,
                password_hash($password, PASSWORD_DEFAULT, $this->hashOptions),
                $this->now(),
            ]);
        } catch (\PDOException $e) {
            // Generic on purpose: do not confirm whether the email exists.
            if ((string) $e->getCode() === '23000') {
                throw new ValidationException('Unable to register with those details.');
            }
            throw $e;
        }
        return (int) $this->pdo->lastInsertId();
    }

    /**
     * @param null|string $existingSessionToken pre-login session, rotated away
     * @return array{user_id:int, session_token:string, expires_at:int}
     * @throws AuthException generic 'Invalid credentials.' on any failure
     * @throws RateLimitException when the account or IP bucket is full
     */
    public function login(string $email, string $password, string $ip, ?string $existingSessionToken = null): array
    {
        $email = $this->normalizeEmail($email);
        if (filter_var($ip, FILTER_VALIDATE_IP) === false) {
            throw new ValidationException('A valid IP address is required.');
        }
        $this->assertNotRateLimited($email, $ip);

        $stmt = $this->pdo->prepare('SELECT id, password_hash FROM users WHERE email = ?');
        $stmt->execute([$email]);
        $user = $stmt->fetch(PDO::FETCH_ASSOC);

        if ($user === false) {
            // Burn a verify anyway so timing does not reveal existence.
            password_verify($password, $this->dummyHash());
            $ok = false;
        } else {
            $ok = password_verify($password, $user['password_hash']);
        }

        if (!$ok) {
            $this->pdo->prepare('INSERT INTO login_attempts (email, ip, attempted_at) VALUES (?, ?, ?)')
                ->execute([$email, $ip, $this->now()]);
            throw new AuthException('Invalid credentials.');
        }

        $userId = (int) $user['id'];
        $this->pdo->prepare('DELETE FROM login_attempts WHERE email = ?')->execute([$email]);
        if (password_needs_rehash($user['password_hash'], PASSWORD_DEFAULT, $this->hashOptions)) {
            $this->pdo->prepare('UPDATE users SET password_hash = ? WHERE id = ?')
                ->execute([password_hash($password, PASSWORD_DEFAULT, $this->hashOptions), $userId]);
        }
        // Anti-fixation: any session that existed before login dies here.
        if ($existingSessionToken !== null && $existingSessionToken !== '') {
            $this->logout($existingSessionToken);
        }
        return $this->createSession($userId);
    }

    private function assertNotRateLimited(string $email, string $ip): void
    {
        $since = $this->now() - $this->attemptWindow;
        foreach ([['email', $email], ['ip', $ip]] as [$column, $value]) {
            // $column is from the fixed list above, never user input.
            $stmt = $this->pdo->prepare(
                "SELECT COUNT(*) FROM login_attempts WHERE $column = ? AND attempted_at > ?"
            );
            $stmt->execute([$value, $since]);
            if ((int) $stmt->fetchColumn() >= $this->maxAttempts) {
                throw new RateLimitException('Too many attempts. Try again later.');
            }
        }
    }

    // ------------------------------------------------------------- sessions

    /** @return array{user_id:int, session_token:string, expires_at:int} */
    public function createSession(int $userId): array
    {
        $token = self::randomToken();
        $expires = $this->now() + $this->sessionTtl;
        $this->pdo->prepare(
            'INSERT INTO sessions (user_id, token_hash, expires_at, created_at) VALUES (?, ?, ?, ?)'
        )->execute([$userId, self::hash($token), $expires, $this->now()]);
        return ['user_id' => $userId, 'session_token' => $token, 'expires_at' => $expires];
    }

    /** Returns the user id, or null for unknown/expired tokens. */
    public function validateSession(string $token): ?int
    {
        $row = $this->findSession($token);
        return $row === null ? null : (int) $row['user_id'];
    }

    /** Issue a fresh token for the same user and kill the old one. */
    public function rotateSession(string $token): ?array
    {
        $userId = $this->validateSession($token);
        if ($userId === null) {
            return null;
        }
        $this->logout($token);
        return $this->createSession($userId);
    }

    public function logout(string $token): void
    {
        $this->pdo->prepare('DELETE FROM sessions WHERE token_hash = ?')
            ->execute([self::hash($token)]);
    }

    private function findSession(string $token): ?array
    {
        if ($token === '') {
            return null;
        }
        $stmt = $this->pdo->prepare(
            'SELECT user_id, csrf_hash, expires_at FROM sessions WHERE token_hash = ?'
        );
        $stmt->execute([self::hash($token)]);
        $row = $stmt->fetch(PDO::FETCH_ASSOC);
        if ($row === false) {
            return null;
        }
        if ((int) $row['expires_at'] <= $this->now()) {
            $this->logout($token);
            return null;
        }
        return $row;
    }

    // ---------------------------------------------------------- remember-me

    /** Returns the cookie value "selector:validator". Store it HttpOnly+Secure. */
    public function createRememberToken(int $userId): string
    {
        $selector = bin2hex(random_bytes(12));
        $validator = self::randomToken();
        $this->pdo->prepare(
            'INSERT INTO remember_tokens (user_id, selector, validator_hash, expires_at, created_at)
             VALUES (?, ?, ?, ?, ?)'
        )->execute([$userId, $selector, self::hash($validator), $this->now() + $this->rememberTtl, $this->now()]);
        return $selector . ':' . $validator;
    }

    /**
     * Validate a remember-me cookie and rotate its validator.
     *
     * @return null|array{user_id:int, cookie:string} new cookie on success.
     *         Null on unknown/expired cookie — and on theft: a known
     *         selector with a wrong (e.g. already-rotated) validator means
     *         someone replayed an old cookie, so every session and
     *         remember token of that user is revoked.
     */
    public function consumeRememberToken(string $cookie): ?array
    {
        $parts = explode(':', $cookie, 2);
        if (count($parts) !== 2 || $parts[0] === '' || $parts[1] === '') {
            return null;
        }
        [$selector, $validator] = $parts;
        $stmt = $this->pdo->prepare(
            'SELECT user_id, validator_hash, expires_at FROM remember_tokens WHERE selector = ?'
        );
        $stmt->execute([$selector]);
        $row = $stmt->fetch(PDO::FETCH_ASSOC);
        if ($row === false) {
            return null;
        }
        $userId = (int) $row['user_id'];
        if ((int) $row['expires_at'] <= $this->now()) {
            $this->pdo->prepare('DELETE FROM remember_tokens WHERE selector = ?')->execute([$selector]);
            return null;
        }
        if (!hash_equals($row['validator_hash'], self::hash($validator))) {
            // Theft: revoke everything for this user, force a fresh login.
            $this->pdo->prepare('DELETE FROM remember_tokens WHERE user_id = ?')->execute([$userId]);
            $this->pdo->prepare('DELETE FROM sessions WHERE user_id = ?')->execute([$userId]);
            return null;
        }
        $newValidator = self::randomToken();
        $this->pdo->prepare('UPDATE remember_tokens SET validator_hash = ? WHERE selector = ?')
            ->execute([self::hash($newValidator), $selector]);
        return ['user_id' => $userId, 'cookie' => $selector . ':' . $newValidator];
    }

    // ----------------------------------------------------------------- CSRF

    /** Issue a CSRF token bound to a live session (hash stored server-side). */
    public function issueCsrfToken(string $sessionToken): ?string
    {
        if ($this->findSession($sessionToken) === null) {
            return null;
        }
        $token = self::randomToken();
        $this->pdo->prepare('UPDATE sessions SET csrf_hash = ? WHERE token_hash = ?')
            ->execute([self::hash($token), self::hash($sessionToken)]);
        return $token;
    }

    /** Constant-time comparison via hash_equals(). */
    public function verifyCsrfToken(string $sessionToken, string $csrfToken): bool
    {
        $row = $this->findSession($sessionToken);
        if ($row === null || $row['csrf_hash'] === null || $csrfToken === '') {
            return false;
        }
        return hash_equals($row['csrf_hash'], self::hash($csrfToken));
    }

    // -------------------------------------------------------------- helpers

    private function now(): int
    {
        return ($this->clock)();
    }

    private function normalizeEmail(string $email): string
    {
        return strtolower(trim($email));
    }

    private function dummyHash(): string
    {
        return $this->dummyHash ??= password_hash(
            bin2hex(random_bytes(16)), PASSWORD_DEFAULT, $this->hashOptions
        );
    }

    private static function randomToken(): string
    {
        return rtrim(strtr(base64_encode(random_bytes(32)), '+/', '-_'), '=');
    }

    private static function hash(string $token): string
    {
        return hash('sha256', $token);
    }
}
