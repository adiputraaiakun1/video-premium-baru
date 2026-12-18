-- Schema MySQL mandiri untuk sinkronisasi Bot Video Telegram (Premium & Gratis)
-- Semua nama tabel memakai awalan tgbot_ agar tidak bentrok dengan tabel web yang sudah ada.

CREATE TABLE IF NOT EXISTS tgbot_bots (
    role VARCHAR(20) NOT NULL PRIMARY KEY,
    bot_username VARCHAR(64) NOT NULL DEFAULT '',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

INSERT INTO tgbot_bots (role, bot_username) VALUES
    ('premium', ''),
    ('gratis', '')
ON DUPLICATE KEY UPDATE role = VALUES(role);

CREATE TABLE IF NOT EXISTS tgbot_users (
    bot_role VARCHAR(20) NOT NULL,
    bot_id VARCHAR(32) NOT NULL,
    user_id BIGINT NOT NULL,
    username VARCHAR(64) NULL,
    first_name VARCHAR(128) NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'active',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (bot_role, bot_id, user_id),
    INDEX idx_status (bot_role, bot_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS tgbot_auto_delete (
    bot_id VARCHAR(32) NOT NULL,
    chat_id BIGINT NOT NULL,
    message_id BIGINT NOT NULL,
    sent_at_ts BIGINT NOT NULL,
    delete_at_ts BIGINT NOT NULL,
    attempts INT NOT NULL DEFAULT 0,
    PRIMARY KEY (bot_id, chat_id, message_id),
    INDEX idx_delete_due (bot_id, delete_at_ts)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS tgbot_meta (
    bot_role VARCHAR(20) NOT NULL,
    bot_id VARCHAR(32) NOT NULL,
    meta_key VARCHAR(64) NOT NULL,
    meta_value LONGTEXT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (bot_role, bot_id, meta_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS tgbot_redirects (
    short_code VARCHAR(32) NOT NULL PRIMARY KEY,
    bot_role VARCHAR(20) NOT NULL,
    token VARCHAR(64) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_role (bot_role)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
