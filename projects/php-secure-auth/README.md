# php-secure-auth

A small, dependency-free authentication library for PHP 8.3, built as a
learning project: registration, login, sessions, remember-me cookies and
CSRF tokens, with the security decisions made explicit instead of hidden
inside a framework. Storage is PDO (SQLite in the tests).

## Run the tests

```bash
php tests/run.php
```

No Composer install needed — the library is a single file,
[`src/Auth.php`](src/Auth.php), and the tests run against an in-memory
SQLite database with an injectable clock.

## Usage

```php
require 'src/Auth.php';

use SecureAuth\Auth;

$auth = new Auth(new PDO('sqlite:/path/to/app.sqlite'));
$auth->migrate();

$userId = $auth->register('alice@example.com', 'correct horse battery');

// Pass any pre-login session token so it is rotated away (anti-fixation).
$login = $auth->login('alice@example.com', 'correct horse battery',
                      $_SERVER['REMOTE_ADDR'], $_COOKIE['session'] ?? null);
// Set $login['session_token'] as an HttpOnly, Secure, SameSite cookie.

$userId = $auth->validateSession($_COOKIE['session'] ?? '');
$auth->logout($_COOKIE['session'] ?? '');

// Remember-me: store the returned "selector:validator" as a cookie, and
// replace it with the rotated cookie on every use.
$cookie = $auth->createRememberToken($userId);
$result = $auth->consumeRememberToken($_COOKIE['remember'] ?? '');
if ($result !== null) {
    // set cookie to $result['cookie'], then $auth->createSession($result['user_id'])
}

// CSRF: embed the token in forms, verify on submit.
$csrf = $auth->issueCsrfToken($sessionToken);
$ok   = $auth->verifyCsrfToken($sessionToken, $_POST['csrf'] ?? '');
```

## Security decisions

- **Passwords** are hashed with `password_hash()` (`PASSWORD_DEFAULT`) and
  checked with `password_verify()`; hashes are upgraded transparently via
  `password_needs_rehash()`. Passwords must be 12–72 bytes — the ceiling
  exists because bcrypt silently truncates past 72 bytes.
- **No account enumeration at login.** Unknown email and wrong password
  throw the identical `Invalid credentials.` error, and the unknown-email
  path still runs a `password_verify()` against a dummy hash so response
  timing does not reveal which case happened. Registration failures are
  likewise generic.
- **Rate limiting.** Failed logins are counted per account *and* per IP
  (default: 5 failures per 15 minutes in either bucket blocks further
  attempts, including ones with the correct password). Blocked attempts
  are not recorded, so an attacker cannot extend the lockout forever. A
  successful login clears the account's failure history. The clock is
  injectable, which is what makes this testable.
- **Tokens are hashed at rest.** Session, remember-me validator and CSRF
  tokens are 32 random bytes; only their SHA-256 hashes are stored, so a
  database leak does not hand out live sessions. (SHA-256 is right here:
  the tokens are high-entropy, unlike passwords.)
- **Session rotation on login.** Any session token that existed before
  login is invalidated and a fresh one issued, which defeats session
  fixation. Sessions expire (default 1 hour) and `logout()` deletes the
  server-side record, so logout is real revocation, not just cookie
  deletion.
- **Remember-me with theft detection.** Cookies are `selector:validator`;
  the selector locates the record, the validator proves possession and is
  rotated on every use. If a known selector shows up with a wrong
  validator — the signature of a replayed, already-rotated cookie — all
  of that user's sessions and remember tokens are revoked and a fresh
  password login is required.
- **CSRF tokens** are bound to the session, stored hashed, and compared
  with `hash_equals()` (constant time).
- **SQL injection** is inert: every query is a prepared statement with
  bound parameters; the tests feed classic `' OR '1'='1` payloads through
  both login fields.

## Limitations

- This is a learning project, **not a replacement for a framework's auth**
  (Laravel, Symfony, …) or a vetted library. Real deployments also need
  email verification, password reset, MFA, breached-password checks,
  audit logging and account recovery flows — none of which are here.
- Cookie flags, TLS, and response headers are the caller's job: serve
  everything over HTTPS and set session/remember cookies `HttpOnly`,
  `Secure`, `SameSite=Lax` (or `Strict`).
- Theft detection has a denial-of-service trade-off: anyone holding a
  stolen *selector* can force-revoke the victim's tokens by presenting a
  bad validator. That is the standard selector/validator bargain —
  availability of sessions in exchange for detecting real cookie theft.
- Rate limiting is a fixed window over the attempts table; a production
  system would usually add progressive delays / CAPTCHA and prune old
  attempt rows.
- The schema uses SQLite-flavoured DDL (`AUTOINCREMENT`, `PRAGMA`);
  porting to MySQL/PostgreSQL means adjusting `migrate()` only — all
  runtime queries are portable prepared statements.
- Tests lower the bcrypt cost to keep the suite fast; never do that in
  production.
