-- ============================================================
-- 《我爱背单词》MySQL 5.7+ 数据库设计脚本
-- 与 SQLite 方案（backend/db.py / v1/backend/db.py）9 张业务表逐字段对齐
-- 字符集：utf8mb4 / utf8mb4_general_ci（username 大小写不敏感唯一）
-- 使用：mysql -u root -p < schema_mysql.sql
--   或：python import_to_mysql.py --init-schema
-- ============================================================

CREATE DATABASE IF NOT EXISTS iloveword
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_general_ci;
USE iloveword;

SET FOREIGN_KEY_CHECKS = 0;
DROP TABLE IF EXISTS import_logs;
DROP TABLE IF EXISTS study_records;
DROP TABLE IF EXISTS study_sessions;
DROP TABLE IF EXISTS study_plans;
DROP TABLE IF EXISTS user_word_progress;
DROP TABLE IF EXISTS words;
DROP TABLE IF EXISTS wordbooks;
DROP TABLE IF EXISTS auth_sessions;
DROP TABLE IF EXISTS users;
SET FOREIGN_KEY_CHECKS = 1;

-- 1. 注册用户
CREATE TABLE users (
  id             INT AUTO_INCREMENT PRIMARY KEY COMMENT '用户ID',
  username       VARCHAR(64)  NOT NULL COMMENT '登录名，2~32 字符，大小写不敏感唯一',
  password_hash  VARCHAR(128) NOT NULL COMMENT 'PBKDF2-HMAC-SHA256 派生哈希（十六进制）',
  salt           VARCHAR(64)  NOT NULL COMMENT '每用户随机盐（16 字节十六进制）',
  nickname       VARCHAR(64)  NOT NULL DEFAULT '' COMMENT '显示昵称',
  is_active      TINYINT(1)   NOT NULL DEFAULT 1 COMMENT '1 启用 / 0 停用',
  created_at     DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '注册时间',
  last_login_at  DATETIME     NULL DEFAULT NULL COMMENT '最近登录时间',
  UNIQUE KEY uk_users_username (username)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

-- 2. 登录会话
CREATE TABLE auth_sessions (
  token      VARCHAR(128) NOT NULL PRIMARY KEY COMMENT 'secrets.token_urlsafe(32) 会话令牌',
  user_id    INT          NOT NULL COMMENT '所属用户',
  created_at DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '签发时间',
  expires_at DATETIME     NOT NULL COMMENT '过期时间（默认签发后 7 天）',
  KEY idx_auth_sessions_user (user_id),
  KEY idx_auth_sessions_expires (expires_at),
  CONSTRAINT fk_auth_sessions_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

-- 3. 词本（公共词本 + 用户个人词本）
-- MySQL 5.7 不支持 SQLite 的部分唯一索引 UNIQUE(name) WHERE is_system=1，
-- 这里用 STORED 生成列 public_name 实现等价约束：仅公共词本名参与唯一校验。
CREATE TABLE wordbooks (
  id             INT AUTO_INCREMENT PRIMARY KEY COMMENT '词本ID',
  name           VARCHAR(120) NOT NULL COMMENT '词本名称',
  owner_user_id  INT          NULL DEFAULT NULL COMMENT '属主；NULL 表示系统公共词本',
  is_system      TINYINT(1)   NOT NULL DEFAULT 0 COMMENT '1 系统公共词本（只读）/ 0 个人词本',
  description    VARCHAR(500) NOT NULL DEFAULT '' COMMENT '词本简介',
  source_file    VARCHAR(255) NOT NULL DEFAULT '' COMMENT '来源文件名（仅作记录）',
  created_at     DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  updated_at     DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  public_name    VARCHAR(120) GENERATED ALWAYS AS (IF(is_system = 1, name, NULL)) STORED,
  UNIQUE KEY uk_wordbooks_owner_name (owner_user_id, name),
  UNIQUE KEY uk_wordbooks_public_name (public_name),
  KEY idx_wordbooks_owner (owner_user_id),
  CONSTRAINT fk_wordbooks_owner FOREIGN KEY (owner_user_id) REFERENCES users(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

-- 4. 词条主表（含中文大概表示 meaning_hint）
CREATE TABLE words (
  id               INT AUTO_INCREMENT PRIMARY KEY COMMENT '单词ID',
  wordbook_id      INT          NOT NULL COMMENT '所属词本',
  word             VARCHAR(120) NOT NULL COMMENT '英文单词（去首尾空白，统一小写存储）',
  translation1     VARCHAR(500) NOT NULL DEFAULT '' COMMENT '主要中文释义（含词性，如 n.苹果）',
  translation2     VARCHAR(500) NOT NULL DEFAULT '' COMMENT '中文释义2',
  translation3     VARCHAR(500) NOT NULL DEFAULT '' COMMENT '中文释义3',
  translation4     VARCHAR(500) NOT NULL DEFAULT '' COMMENT '中文释义4',
  part_of_speech   VARCHAR(32)  NOT NULL DEFAULT '' COMMENT '词性（可从释义前缀自动提取）',
  phonetic         VARCHAR(120) NOT NULL DEFAULT '' COMMENT '音标（扩展字段）',
  example          VARCHAR(500) NOT NULL DEFAULT '' COMMENT '例句（扩展字段）',
  meaning_hint     VARCHAR(500) NOT NULL DEFAULT '' COMMENT '中文大概表示/形象助记，如 cell -> 被一圈边界围住的小格子',
  difficulty_level TINYINT      NOT NULL DEFAULT 1 COMMENT '词条初始难度（1~5，按字母数）',
  created_at       DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  updated_at       DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  UNIQUE KEY ux_words_book_word (wordbook_id, word),
  KEY idx_words_translation1 (translation1(191)),
  KEY idx_words_difficulty (wordbook_id, difficulty_level),
  CONSTRAINT fk_words_wordbook FOREIGN KEY (wordbook_id) REFERENCES wordbooks(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

-- 5. 每用户每词学习进度
CREATE TABLE user_word_progress (
  id               INT AUTO_INCREMENT PRIMARY KEY COMMENT '进度ID',
  user_id          INT      NOT NULL COMMENT '所属用户',
  word_id          INT      NOT NULL COMMENT '对应单词',
  mastery_status   TINYINT  NOT NULL DEFAULT 0 COMMENT '0 未学习 / 1 复习中 / 2 已掌握（连续3次正确）',
  streak_correct   INT      NOT NULL DEFAULT 0 COMMENT '当前连续答对次数，对应图1-2 的 is_true',
  difficulty_level TINYINT  NOT NULL DEFAULT 1 COMMENT '当前动态难度等级（1~5）',
  total_attempts   INT      NOT NULL DEFAULT 0 COMMENT '累计作答次数',
  correct_count    INT      NOT NULL DEFAULT 0 COMMENT '累计答对次数',
  accuracy_rate    DOUBLE   NOT NULL DEFAULT 0 COMMENT '累计正确率 = correct_count / total_attempts',
  review_step      TINYINT  NOT NULL DEFAULT 0 COMMENT '0 未排期；1~6 对应间隔 1/3/7/14/30/60 天',
  next_review_date DATE     NULL DEFAULT NULL COMMENT '下次复习日期 YYYY-MM-DD；已掌握为 NULL',
  last_study_at    DATETIME NULL DEFAULT NULL COMMENT '最近学习时间',
  updated_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  UNIQUE KEY ux_progress_user_word (user_id, word_id),
  KEY idx_progress_due (user_id, mastery_status, next_review_date),
  KEY idx_progress_mastered (user_id, mastery_status),
  CONSTRAINT fk_progress_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
  CONSTRAINT fk_progress_word FOREIGN KEY (word_id) REFERENCES words(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

-- 6. 每日背词计划
CREATE TABLE study_plans (
  id              INT AUTO_INCREMENT PRIMARY KEY COMMENT '计划ID',
  user_id         INT      NOT NULL COMMENT '所属用户',
  wordbook_id     INT      NOT NULL COMMENT '计划词本',
  name            VARCHAR(120) NOT NULL DEFAULT '' COMMENT '计划名称',
  total_words     INT      NOT NULL COMMENT '计划学习总词数',
  start_date      DATE     NOT NULL COMMENT '起始日期 YYYY-MM-DD',
  end_date        DATE     NOT NULL COMMENT '结束日期 = start_date + plan_days - 1',
  plan_days       INT      NOT NULL DEFAULT 30 COMMENT '计划总天数',
  daily_new_count INT      NOT NULL COMMENT '每日新词抽取数 = ceil(total_words / plan_days)',
  status          VARCHAR(16) NOT NULL DEFAULT 'active' COMMENT 'active / paused / completed',
  created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  updated_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  KEY idx_plans_user_status (user_id, status),
  KEY idx_plans_wordbook (wordbook_id),
  CONSTRAINT fk_plans_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
  CONSTRAINT fk_plans_wordbook FOREIGN KEY (wordbook_id) REFERENCES wordbooks(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

-- 7. 背词会话
CREATE TABLE study_sessions (
  id              INT AUTO_INCREMENT PRIMARY KEY COMMENT '会话ID',
  user_id         INT      NOT NULL COMMENT '所属用户',
  wordbook_id     INT      NOT NULL COMMENT '学习词本',
  plan_id         INT      NULL DEFAULT NULL COMMENT '关联每日计划',
  status          VARCHAR(16) NOT NULL DEFAULT 'ongoing' COMMENT 'ongoing / finished',
  total_questions INT      NOT NULL DEFAULT 0 COMMENT '本次答题总数',
  correct_count   INT      NOT NULL DEFAULT 0 COMMENT '本次答对总数',
  total_score     INT      NOT NULL DEFAULT 0 COMMENT '本次总得分',
  started_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '开始时间',
  ended_at        DATETIME NULL DEFAULT NULL COMMENT '结束时间',
  KEY idx_sessions_user_started (user_id, started_at),
  CONSTRAINT fk_sessions_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
  CONSTRAINT fk_sessions_wordbook FOREIGN KEY (wordbook_id) REFERENCES wordbooks(id) ON DELETE CASCADE,
  CONSTRAINT fk_sessions_plan FOREIGN KEY (plan_id) REFERENCES study_plans(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

-- 8. 答题明细事实表
CREATE TABLE study_records (
  id                 INT AUTO_INCREMENT PRIMARY KEY COMMENT '答题记录ID',
  user_id            INT      NOT NULL COMMENT '所属用户',
  session_id         INT      NOT NULL COMMENT '所属会话',
  wordbook_id        INT      NOT NULL COMMENT '冗余词本ID，便于统计',
  word_id            INT      NOT NULL COMMENT '考查单词',
  question_type      TINYINT  NOT NULL COMMENT '题型枚举 1~4',
  source_type        VARCHAR(16) NOT NULL DEFAULT 'plan' COMMENT 'new / review / plan / practice',
  difficulty_level   TINYINT  NOT NULL COMMENT '答题时难度等级快照',
  options_json       TEXT     NOT NULL COMMENT '选项快照 JSON 数组',
  user_answer_json   TEXT     NOT NULL COMMENT '用户所选选项 key 数组',
  correct_answer_json TEXT    NOT NULL COMMENT '正确选项 key 数组',
  is_correct         TINYINT(1) NOT NULL COMMENT '是否正确',
  score              INT      NOT NULL DEFAULT 0 COMMENT '本题得分（答错为 0）',
  duration_ms        INT      NOT NULL DEFAULT 0 COMMENT '答题耗时（毫秒）',
  study_date         DATE     NOT NULL COMMENT '答题日期 YYYY-MM-DD，按天/周/月统计口径',
  studied_at         DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '答题时间戳，对应图1-2 的 word_time',
  KEY idx_records_user_date (user_id, study_date),
  KEY idx_records_user_book_date (user_id, wordbook_id, study_date),
  KEY idx_records_session (session_id),
  KEY idx_records_user_word (user_id, word_id, studied_at),
  CONSTRAINT fk_records_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
  CONSTRAINT fk_records_session FOREIGN KEY (session_id) REFERENCES study_sessions(id) ON DELETE CASCADE,
  CONSTRAINT fk_records_wordbook FOREIGN KEY (wordbook_id) REFERENCES wordbooks(id) ON DELETE CASCADE,
  CONSTRAINT fk_records_word FOREIGN KEY (word_id) REFERENCES words(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

-- 9. 词典导入历史
CREATE TABLE import_logs (
  id            INT AUTO_INCREMENT PRIMARY KEY COMMENT '导入日志ID',
  user_id       INT      NOT NULL COMMENT '导入人',
  wordbook_id   INT      NULL DEFAULT NULL COMMENT '目标词本',
  file_name     VARCHAR(255) NOT NULL COMMENT '源文件名（不保存绝对路径）',
  file_format   VARCHAR(8) NOT NULL COMMENT 'txt / csv',
  total_rows    INT      NOT NULL DEFAULT 0 COMMENT '解析总行数',
  success_rows  INT      NOT NULL DEFAULT 0 COMMENT '成功入库行数（含更新）',
  failed_rows   INT      NOT NULL DEFAULT 0 COMMENT '失败/跳过行数',
  status        VARCHAR(16) NOT NULL DEFAULT 'success' COMMENT 'success / partial / failed',
  error_detail  TEXT     NOT NULL COMMENT '失败行摘要（最多保留前 20 条）',
  imported_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '导入时间',
  KEY idx_import_logs_user (user_id, imported_at),
  CONSTRAINT fk_import_logs_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
  CONSTRAINT fk_import_logs_wordbook FOREIGN KEY (wordbook_id) REFERENCES wordbooks(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

-- 初始化系统公共词本（与 SQLite init_app 行为一致）
INSERT INTO wordbooks (name, owner_user_id, is_system, description, source_file)
SELECT '公共基础词本', NULL, 1, '系统预置的共享基础词表，所有登录用户可用', 'sample_dict.csv'
WHERE NOT EXISTS (SELECT 1 FROM wordbooks WHERE is_system = 1 AND name = '公共基础词本');
