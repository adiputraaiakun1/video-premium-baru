<?php
// Jembatan redirect domain sendiri: https://zonanyaman.web.id/filmku/go.php?c=SHORTCODE
// Kalau suatu saat ganti username bot, cukup ubah bot_username di tabel tgbot_bots (tidak perlu ganti link web!).

declare(strict_types=1);

$tgbotConfigPath = __DIR__ . '/db_config.php';
if (!is_file($tgbotConfigPath)) {
    http_response_code(500);
    exit('Konfigurasi db_config.php belum tersedia.');
}

$tgbotCfg = require $tgbotConfigPath;
$shortCode = trim((string)($_GET['c'] ?? ''));

if ($shortCode === '' || !preg_match('/^[A-Za-z0-9_-]{4,32}$/', $shortCode)) {
    http_response_code(400);
    exit('Kode link tidak valid.');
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

    $stmt = $pdo->prepare(
        'SELECT r.token, b.bot_username
         FROM tgbot_redirects r
         JOIN tgbot_bots b ON b.role = r.bot_role
         WHERE r.short_code = :code
         LIMIT 1'
    );
    $stmt->execute([':code' => $shortCode]);
    $row = $stmt->fetch();
} catch (Throwable $e) {
    http_response_code(500);
    exit('Gangguan database sementara.');
}

if (!$row || empty($row['bot_username']) || empty($row['token'])) {
    http_response_code(404);
    exit('Link tidak ditemukan atau bot belum aktif.');
}

$username = ltrim((string)$row['bot_username'], '@');
$token = (string)$row['token'];
$target = 'https://t.me/' . rawurlencode($username) . '?start=' . rawurlencode($token);

header('Cache-Control: no-store, no-cache, must-revalidate, max-age=0');
header('Location: ' . $target, true, 302);
exit;
