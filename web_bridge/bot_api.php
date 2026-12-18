<?php
// Endpoint API standalone (PDO MySQL) untuk Bot Video Premium & Gratis.
// Tidak memakai nama fungsi umum seperti h() agar tidak bentrok dengan file web lain.

declare(strict_types=1);
header('Content-Type: application/json; charset=utf-8');

$tgbotConfigPath = __DIR__ . '/db_config.php';
if (!is_file($tgbotConfigPath)) {
    http_response_code(500);
    echo json_encode(['ok' => false, 'error' => 'db_config.php belum dibuat']);
    exit;
}

$tgbotCfg = require $tgbotConfigPath;
$tgbotExpectedKey = (string)($tgbotCfg['api_key'] ?? '');

$tgbotProvidedKey = '';
if (!empty($_SERVER['HTTP_X_BOT_API_KEY'])) {
    $tgbotProvidedKey = trim((string)$_SERVER['HTTP_X_BOT_API_KEY']);
} elseif (!empty($_SERVER['HTTP_AUTHORIZATION'])) {
    $auth = trim((string)$_SERVER['HTTP_AUTHORIZATION']);
    if (stripos($auth, 'Bearer ') === 0) {
        $tgbotProvidedKey = trim(substr($auth, 7));
    }
} elseif (function_exists('getallheaders')) {
    foreach (getallheaders() as $k => $v) {
        if (strcasecmp($k, 'X-Bot-Api-Key') === 0) {
            $tgbotProvidedKey = trim((string)$v);
            break;
        }
    }
}

if ($tgbotExpectedKey === '' || $tgbotProvidedKey === '' || !hash_equals($tgbotExpectedKey, $tgbotProvidedKey)) {
    http_response_code(401);
    echo json_encode(['ok' => false, 'error' => 'Unauthorized']);
    exit;
}

try {
    $dsn = sprintf(
        'mysql:host=%s;dbname=%s;charset=%s',
        $tgbotCfg['db_host'],
        $tgbotCfg['db_name'],
        $tgbotCfg['db_charset'] ?? 'utf8mb4'
    );
    $pdo = new PDO($dsn, (string)$tgbotCfg['db_user'], (string)$tgbotCfg['db_pass'], [
        PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
        PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
        PDO::ATTR_EMULATE_PREPARES => false,
    ]);
} catch (Throwable $e) {
    http_response_code(500);
    echo json_encode(['ok' => false, 'error' => 'DB connection failed']);
    exit;
}

$rawBody = file_get_contents('php://input');
$payload = [];
if (is_string($rawBody) && $rawBody !== '') {
    $decoded = json_decode($rawBody, true);
    if (is_array($decoded)) {
        $payload = $decoded;
    }
}

$action = trim((string)($_GET['action'] ?? ($payload['action'] ?? 'ping')));

$tgbotRespond = static function (array $data, int $status = 200): void {
    http_response_code($status);
    echo json_encode($data, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
    exit;
};

try {
    switch ($action) {
        case 'ping':
            $tgbotRespond(['ok' => true, 'service' => 'tgbot-web-bridge', 'time' => time()]);
            break;

        case 'set_bot_username':
            $role = trim((string)($payload['bot_role'] ?? ''));
            $username = ltrim(trim((string)($payload['bot_username'] ?? '')), '@');
            if (!in_array($role, ['premium', 'gratis'], true) || $username === '') {
                $tgbotRespond(['ok' => false, 'error' => 'Invalid role or username'], 400);
            }
            $stmt = $pdo->prepare(
                'INSERT INTO tgbot_bots (role, bot_username) VALUES (:role, :username)
                 ON DUPLICATE KEY UPDATE bot_username = VALUES(bot_username)'
            );
            $stmt->execute([':role' => $role, ':username' => $username]);
            $tgbotRespond(['ok' => true]);
            break;

        case 'load_state':
            $role = trim((string)($payload['bot_role'] ?? ($_GET['bot_role'] ?? '')));
            $botId = trim((string)($payload['bot_id'] ?? ($_GET['bot_id'] ?? '')));
            if (!in_array($role, ['premium', 'gratis'], true) || $botId === '') {
                $tgbotRespond(['ok' => false, 'error' => 'Invalid bot_role or bot_id'], 400);
            }

            $users = [];
            $uStmt = $pdo->prepare(
                'SELECT user_id, username, first_name, status FROM tgbot_users
                 WHERE bot_role = :role AND bot_id = :bot_id'
            );
            $uStmt->execute([':role' => $role, ':bot_id' => $botId]);
            foreach ($uStmt->fetchAll() as $row) {
                $uid = (int)$row['user_id'];
                $users[(string)$uid] = [
                    'user_id' => $uid,
                    'username' => $row['username'],
                    'first_name' => $row['first_name'],
                    'status' => $row['status'] ?: 'active',
                ];
            }

            $meta = [];
            $mStmt = $pdo->prepare(
                'SELECT meta_key, meta_value FROM tgbot_meta
                 WHERE bot_role = :role AND bot_id = :bot_id'
            );
            $mStmt->execute([':role' => $role, ':bot_id' => $botId]);
            foreach ($mStmt->fetchAll() as $row) {
                $val = json_decode((string)$row['meta_value'], true);
                if (json_last_error() === JSON_ERROR_NONE) {
                    $meta[$row['meta_key']] = $val;
                }
            }

            $autoDeleteJobs = [];
            if ($role === 'gratis') {
                $dStmt = $pdo->prepare(
                    'SELECT chat_id, message_id, sent_at_ts, delete_at_ts, attempts
                     FROM tgbot_auto_delete WHERE bot_id = :bot_id ORDER BY delete_at_ts ASC'
                );
                $dStmt->execute([':bot_id' => $botId]);
                foreach ($dStmt->fetchAll() as $row) {
                    $autoDeleteJobs[] = [
                        'chat_id' => (int)$row['chat_id'],
                        'message_id' => (int)$row['message_id'],
                        'sent_at_ts' => (int)$row['sent_at_ts'],
                        'delete_at_ts' => (int)$row['delete_at_ts'],
                        'attempts' => (int)$row['attempts'],
                    ];
                }
            }

            $tgbotRespond([
                'ok' => true,
                'users' => $users,
                'meta' => $meta,
                'auto_delete_jobs' => $autoDeleteJobs,
            ]);
            break;

        case 'upsert_user':
            $role = trim((string)($payload['bot_role'] ?? ''));
            $botId = trim((string)($payload['bot_id'] ?? ''));
            $userId = (int)($payload['user_id'] ?? 0);
            if (!in_array($role, ['premium', 'gratis'], true) || $botId === '' || $userId === 0) {
                $tgbotRespond(['ok' => false, 'error' => 'Invalid user payload'], 400);
            }
            $stmt = $pdo->prepare(
                'INSERT INTO tgbot_users (bot_role, bot_id, user_id, username, first_name, status)
                 VALUES (:role, :bot_id, :user_id, :username, :first_name, :status)
                 ON DUPLICATE KEY UPDATE
                    username = VALUES(username),
                    first_name = VALUES(first_name),
                    status = VALUES(status)'
            );
            $stmt->execute([
                ':role' => $role,
                ':bot_id' => $botId,
                ':user_id' => $userId,
                ':username' => $payload['username'] ?? null,
                ':first_name' => $payload['first_name'] ?? null,
                ':status' => in_array($payload['status'] ?? 'active', ['active', 'inactive'], true)
                    ? $payload['status']
                    : 'active',
            ]);
            $tgbotRespond(['ok' => true]);
            break;

        case 'set_user_status':
            $role = trim((string)($payload['bot_role'] ?? ''));
            $botId = trim((string)($payload['bot_id'] ?? ''));
            $userId = (int)($payload['user_id'] ?? 0);
            $status = in_array($payload['status'] ?? '', ['active', 'inactive'], true)
                ? $payload['status']
                : '';
            if (!in_array($role, ['premium', 'gratis'], true) || $botId === '' || $userId === 0 || $status === '') {
                $tgbotRespond(['ok' => false, 'error' => 'Invalid status payload'], 400);
            }
            $stmt = $pdo->prepare(
                'UPDATE tgbot_users SET status = :status
                 WHERE bot_role = :role AND bot_id = :bot_id AND user_id = :user_id'
            );
            $stmt->execute([
                ':status' => $status,
                ':role' => $role,
                ':bot_id' => $botId,
                ':user_id' => $userId,
            ]);
            $tgbotRespond(['ok' => true]);
            break;

        case 'save_meta':
            $role = trim((string)($payload['bot_role'] ?? ''));
            $botId = trim((string)($payload['bot_id'] ?? ''));
            $metaKey = trim((string)($payload['meta_key'] ?? ''));
            if (!in_array($role, ['premium', 'gratis'], true) || $botId === '' || $metaKey === '') {
                $tgbotRespond(['ok' => false, 'error' => 'Invalid meta payload'], 400);
            }
            $stmt = $pdo->prepare(
                'INSERT INTO tgbot_meta (bot_role, bot_id, meta_key, meta_value)
                 VALUES (:role, :bot_id, :meta_key, :meta_value)
                 ON DUPLICATE KEY UPDATE meta_value = VALUES(meta_value)'
            );
            $stmt->execute([
                ':role' => $role,
                ':bot_id' => $botId,
                ':meta_key' => $metaKey,
                ':meta_value' => json_encode($payload['meta_value'] ?? null, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES),
            ]);
            $tgbotRespond(['ok' => true]);
            break;

        case 'add_auto_delete':
            $botId = trim((string)($payload['bot_id'] ?? ''));
            $chatId = (int)($payload['chat_id'] ?? 0);
            $msgId = (int)($payload['message_id'] ?? 0);
            $sentAt = (int)($payload['sent_at_ts'] ?? time());
            $deleteAt = (int)($payload['delete_at_ts'] ?? ($sentAt + 3600));
            $attempts = (int)($payload['attempts'] ?? 0);
            if ($botId === '' || $chatId === 0 || $msgId <= 0) {
                $tgbotRespond(['ok' => false, 'error' => 'Invalid auto_delete payload'], 400);
            }
            $stmt = $pdo->prepare(
                'INSERT INTO tgbot_auto_delete (bot_id, chat_id, message_id, sent_at_ts, delete_at_ts, attempts)
                 VALUES (:bot_id, :chat_id, :message_id, :sent_at_ts, :delete_at_ts, :attempts)
                 ON DUPLICATE KEY UPDATE delete_at_ts = VALUES(delete_at_ts), attempts = VALUES(attempts)'
            );
            $stmt->execute([
                ':bot_id' => $botId,
                ':chat_id' => $chatId,
                ':message_id' => $msgId,
                ':sent_at_ts' => $sentAt,
                ':delete_at_ts' => $deleteAt,
                ':attempts' => $attempts,
            ]);
            $tgbotRespond(['ok' => true]);
            break;

        case 'remove_auto_delete':
            $botId = trim((string)($payload['bot_id'] ?? ''));
            $items = is_array($payload['items'] ?? null) ? $payload['items'] : [];
            if ($botId === '') {
                $tgbotRespond(['ok' => false, 'error' => 'Invalid bot_id'], 400);
            }
            $stmt = $pdo->prepare(
                'DELETE FROM tgbot_auto_delete WHERE bot_id = :bot_id AND chat_id = :chat_id AND message_id = :message_id'
            );
            foreach ($items as $it) {
                if (!is_array($it)) continue;
                $stmt->execute([
                    ':bot_id' => $botId,
                    ':chat_id' => (int)($it['chat_id'] ?? 0),
                    ':message_id' => (int)($it['message_id'] ?? 0),
                ]);
            }
            $tgbotRespond(['ok' => true]);
            break;

        case 'update_auto_delete_attempts':
            $botId = trim((string)($payload['bot_id'] ?? ''));
            $items = is_array($payload['items'] ?? null) ? $payload['items'] : [];
            if ($botId === '') {
                $tgbotRespond(['ok' => false, 'error' => 'Invalid bot_id'], 400);
            }
            $stmt = $pdo->prepare(
                'UPDATE tgbot_auto_delete SET attempts = :attempts
                 WHERE bot_id = :bot_id AND chat_id = :chat_id AND message_id = :message_id'
            );
            foreach ($items as $it) {
                if (!is_array($it)) continue;
                $stmt->execute([
                    ':attempts' => (int)($it['attempts'] ?? 0),
                    ':bot_id' => $botId,
                    ':chat_id' => (int)($it['chat_id'] ?? 0),
                    ':message_id' => (int)($it['message_id'] ?? 0),
                ]);
            }
            $tgbotRespond(['ok' => true]);
            break;

        case 'register_redirects':
            $role = trim((string)($payload['bot_role'] ?? ''));
            $items = is_array($payload['items'] ?? null) ? $payload['items'] : [];
            if (!in_array($role, ['premium', 'gratis'], true)) {
                $tgbotRespond(['ok' => false, 'error' => 'Invalid bot_role'], 400);
            }
            $pdo->beginTransaction();
            $stmt = $pdo->prepare(
                'INSERT INTO tgbot_redirects (short_code, bot_role, token)
                 VALUES (:short_code, :bot_role, :token)
                 ON DUPLICATE KEY UPDATE bot_role = VALUES(bot_role), token = VALUES(token)'
            );
            $count = 0;
            foreach ($items as $it) {
                if (!is_array($it)) continue;
                $sc = trim((string)($it['short_code'] ?? ''));
                $tok = trim((string)($it['token'] ?? ''));
                if ($sc === '' || $tok === '') continue;
                $stmt->execute([':short_code' => $sc, ':bot_role' => $role, ':token' => $tok]);
                $count++;
            }
            $pdo->commit();
            $tgbotRespond(['ok' => true, 'registered' => $count]);
            break;

        default:
            $tgbotRespond(['ok' => false, 'error' => 'Unknown action'], 400);
    }
} catch (Throwable $e) {
    if ($pdo->inTransaction()) {
        $pdo->rollBack();
    }
    $tgbotRespond(['ok' => false, 'error' => 'Server error'], 500);
}
