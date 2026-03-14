-- MySQL initialization script
-- Runs once on first Docker startup

CREATE DATABASE IF NOT EXISTS trading_db CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE DATABASE IF NOT EXISTS trading_db_dev CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

GRANT ALL PRIVILEGES ON trading_db.* TO 'trading_user'@'%';
GRANT ALL PRIVILEGES ON trading_db_dev.* TO 'trading_user'@'%';
FLUSH PRIVILEGES;
