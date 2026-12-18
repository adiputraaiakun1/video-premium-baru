<?php
// Salin file ini menjadi db_config.php di hosting cPanel (JANGAN upload db_config.php ke GitHub public!)
return [
    'db_host' => '127.0.0.1',
    'db_name' => 'NAMA_DATABASE_MYSQL',
    'db_user' => 'USER_DATABASE_MYSQL',
    'db_pass' => 'PASSWORD_DATABASE_MYSQL',
    'db_charset' => 'utf8mb4',
    // Harus sama dengan REMOTE_API_KEY di tab Environment Render
    'api_key' => 'GANTI_DENGAN_KEY_ACAK_PANJANG_MINIMAL_32_KARAKTER',
];
