-- ============================================================
-- 《我爱背单词》MySQL 5.7+ 数据库设计脚本（v3）
-- 与 SQLite 完整版方案（backend/db.py）11 张表逐字段对齐；
-- v1 P0 方案（v1/backend/db.py）为去掉 study_plans 的 10 表子集，其 correct_keys_json
-- 对应本脚本 study_records.correct_answer_json，其余字段与索引策略一致。
-- 特征：词义一范式化、统计唯一事实源、软删除审计、高频复合索引、JSON 选项规范化
-- 字符集：utf8mb4 / utf8mb4_general_ci（username 大小写不敏感唯一）
-- 使用：mysql -u root -p < schema_mysql.sql
--   或：python import_to_mysql.py --init-schema
-- ============================================================

CREATE DATABASE IF NOT EXISTS iloveword
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_general_ci;
USE iloveword;

SET FOREIGN_KEY_CHECKS = 0;
DROP TRIGGER IF EXISTS trg_study_records_ai;
DROP TRIGGER IF EXISTS trg_study_records_au;
DROP TRIGGER IF EXISTS trg_study_records_ad;
DROP TABLE IF EXISTS study_record_options;
DROP TABLE IF EXISTS import_logs;
DROP TABLE IF EXISTS study_records;
DROP TABLE IF EXISTS study_sessions;
DROP TABLE IF EXISTS study_plans;
DROP TABLE IF EXISTS user_word_progress;
DROP TABLE IF EXISTS word_translations;
DROP TABLE IF EXISTS words;
DROP TABLE IF EXISTS wordbooks;
DROP TABLE IF EXISTS auth_sessions;
DROP TABLE IF EXISTS users;
SET FOREIGN_KEY_CHECKS = 1;

-- 1. 注册用户（含软删除审计列）
CREATE TABLE users (
  id             INT AUTO_INCREMENT PRIMARY KEY COMMENT '用户ID',
  username       VARCHAR(64)  NOT NULL COMMENT '登录名，2~32 字符，大小写不敏感唯一',
  password_hash  VARCHAR(128) NOT NULL COMMENT 'PBKDF2-HMAC-SHA256 派生哈希（十六进制）',
  salt           VARCHAR(64)  NOT NULL COMMENT '每用户随机盐（16 字节十六进制）',
  nickname       VARCHAR(64)  NOT NULL DEFAULT '' COMMENT '显示昵称',
  is_active      TINYINT(1)   NOT NULL DEFAULT 1 COMMENT '1 启用 / 0 停用',
  created_at     DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '注册时间',
  last_login_at  DATETIME     NULL DEFAULT NULL COMMENT '最近登录时间',
  is_deleted     TINYINT(1)   NOT NULL DEFAULT 0 COMMENT '软删除标记：0 正常 / 1 已删除',
  deleted_at     DATETIME     NULL DEFAULT NULL COMMENT '软删除时间，恢复时置 NULL',
  UNIQUE KEY uk_users_username (username, is_deleted),
  KEY idx_users_deleted (deleted_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

-- 2. 登录会话
CREATE TABLE auth_sessions (
  token      VARCHAR(128) NOT NULL PRIMARY KEY COMMENT 'secrets.token_urlsafe(32) 会话令牌',
  users_id    INT          NOT NULL COMMENT '所属用户',
  created_at DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '签发时间',
  expires_at DATETIME     NOT NULL COMMENT '过期时间（默认签发后 7 天）',
  is_deleted TINYINT(1)   NOT NULL DEFAULT 0 COMMENT '软删除标记',
  deleted_at DATETIME     NULL DEFAULT NULL COMMENT '软删除时间',
  KEY idx_auth_sessions_user (users_id),
  KEY idx_auth_sessions_expires (expires_at),
  CONSTRAINT fk_auth_sessions_user FOREIGN KEY (users_id) REFERENCES users(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

-- 3. 词本（公共词本 + 用户个人词本）
-- 唯一键包含 is_deleted：同一时刻仅允许一条未删除的同名记录，历史删除行可保留审计
CREATE TABLE wordbooks (
  id             INT AUTO_INCREMENT PRIMARY KEY COMMENT '词本ID',
  name           VARCHAR(120) NOT NULL COMMENT '词本名称',
  users_id  INT          NULL DEFAULT NULL COMMENT '属主；NULL 表示系统公共词本',
  is_system      TINYINT(1)   NOT NULL DEFAULT 0 COMMENT '1 系统公共词本（只读）/ 0 个人词本',
  description    VARCHAR(500) NOT NULL DEFAULT '' COMMENT '词本简介',
  source_file    VARCHAR(255) NOT NULL DEFAULT '' COMMENT '来源文件名（仅作记录）',
  created_at     DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  updated_at     DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  is_deleted     TINYINT(1)   NOT NULL DEFAULT 0 COMMENT '软删除标记',
  deleted_at     DATETIME     NULL DEFAULT NULL COMMENT '软删除时间',
  public_name    VARCHAR(120) GENERATED ALWAYS AS (IF(is_system = 1 AND is_deleted = 0, name, NULL)) STORED,
  UNIQUE KEY uk_wordbooks_owner_name (users_id, name, is_deleted),
  UNIQUE KEY uk_wordbooks_public_name (public_name),
  KEY idx_wordbooks_owner (users_id),
  KEY idx_wordbooks_deleted (deleted_at),
  CONSTRAINT fk_wordbooks_owner FOREIGN KEY (users_id) REFERENCES users(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

-- 4. 词条主表（一范式化：中文释义迁移至 word_translations 子表，无稀疏空列）
CREATE TABLE words (
  id               INT AUTO_INCREMENT PRIMARY KEY COMMENT '单词ID',
  wordbooks_id      INT          NOT NULL COMMENT '所属词本',
  word             VARCHAR(120) NOT NULL COMMENT '英文单词（去首尾空白，统一小写存储）',
  part_of_speech   VARCHAR(32)  NOT NULL DEFAULT '' COMMENT '词性（可从释义前缀自动提取）',
  phonetic         VARCHAR(120) NOT NULL DEFAULT '' COMMENT '音标（扩展字段）',
  example          VARCHAR(500) NOT NULL DEFAULT '' COMMENT '例句（扩展字段）',
  meaning_hint     VARCHAR(500) NOT NULL DEFAULT '' COMMENT '中文大概表示/形象助记',
  difficulty_level TINYINT      NOT NULL DEFAULT 1 COMMENT '词条初始难度（1~5，按字母数）',
  created_at       DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  updated_at       DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  is_deleted       TINYINT(1)   NOT NULL DEFAULT 0 COMMENT '软删除标记',
  deleted_at       DATETIME     NULL DEFAULT NULL COMMENT '软删除时间',
  UNIQUE KEY ux_words_book_word (wordbooks_id, word, is_deleted),
  KEY idx_words_difficulty (wordbooks_id, difficulty_level),
  KEY idx_words_deleted (deleted_at),
  CONSTRAINT fk_words_wordbook FOREIGN KEY (wordbooks_id) REFERENCES wordbooks(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

-- 4b. 词义子表（1:N，义项数量无上限，消除固定 4 槽位稀疏浪费）
CREATE TABLE word_translations (
  id           INT AUTO_INCREMENT PRIMARY KEY COMMENT '义项ID',
  words_id      INT          NOT NULL COMMENT '所属词条',
  seq          INT          NOT NULL COMMENT '义项序号（从 1 起）',
  translation  VARCHAR(500) NOT NULL COMMENT '单条原子中文释义',
  is_deleted   TINYINT(1)   NOT NULL DEFAULT 0 COMMENT '软删除标记',
  deleted_at   DATETIME     NULL DEFAULT NULL COMMENT '软删除时间',
  UNIQUE KEY ux_trans_word_seq (words_id, seq, is_deleted),
  KEY idx_trans_text (translation(191)),
  KEY idx_trans_deleted (deleted_at),
  CONSTRAINT fk_trans_word FOREIGN KEY (words_id) REFERENCES words(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

-- 5. 每用户每词学习进度
CREATE TABLE user_word_progress (
  id               INT AUTO_INCREMENT PRIMARY KEY COMMENT '进度ID',
  users_id          INT      NOT NULL COMMENT '所属用户',
  words_id          INT      NOT NULL COMMENT '对应单词',
  mastery_status   TINYINT  NOT NULL DEFAULT 0 COMMENT '0 未学习 / 1 复习中 / 2 已掌握（连续3次正确）',
  streak_correct   INT      NOT NULL DEFAULT 0 COMMENT '当前连续答对次数',
  difficulty_level TINYINT  NOT NULL DEFAULT 1 COMMENT '当前动态难度等级（1~5）',
  total_attempts   INT      NOT NULL DEFAULT 0 COMMENT '累计作答次数',
  correct_count    INT      NOT NULL DEFAULT 0 COMMENT '累计答对次数',
  accuracy_rate    DOUBLE   NOT NULL DEFAULT 0 COMMENT '累计正确率 = correct_count / total_attempts',
  review_step      TINYINT  NOT NULL DEFAULT 0 COMMENT '0 未排期；1~6 对应间隔 1/3/7/14/30/60 天',
  next_review_date DATE     NULL DEFAULT NULL COMMENT '下次复习日期 YYYY-MM-DD',
  last_study_at    DATETIME NULL DEFAULT NULL COMMENT '最近学习时间',
  updated_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  is_deleted       TINYINT(1) NOT NULL DEFAULT 0 COMMENT '软删除标记',
  deleted_at       DATETIME NULL DEFAULT NULL COMMENT '软删除时间',
  UNIQUE KEY ux_progress_user_word (users_id, words_id, is_deleted),
  KEY idx_progress_due (users_id, mastery_status, next_review_date),
  KEY idx_progress_mastered (users_id, mastery_status),
  KEY idx_progress_deleted (deleted_at),
  CONSTRAINT fk_progress_user FOREIGN KEY (users_id) REFERENCES users(id) ON DELETE CASCADE,
  CONSTRAINT fk_progress_word FOREIGN KEY (words_id) REFERENCES words(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

-- 6. 每日背词计划
CREATE TABLE study_plans (
  id              INT AUTO_INCREMENT PRIMARY KEY COMMENT '计划ID',
  users_id         INT      NOT NULL COMMENT '所属用户',
  wordbooks_id     INT      NOT NULL COMMENT '计划词本',
  name            VARCHAR(120) NOT NULL DEFAULT '' COMMENT '计划名称',
  total_words     INT      NOT NULL COMMENT '计划学习总词数',
  start_date      DATE     NOT NULL COMMENT '起始日期 YYYY-MM-DD',
  end_date        DATE     NOT NULL COMMENT '结束日期 = start_date + plan_days - 1',
  plan_days       INT      NOT NULL DEFAULT 30 COMMENT '计划总天数',
  daily_new_count INT      NOT NULL COMMENT '每日新词抽取数 = ceil(total_words / plan_days)',
  status          VARCHAR(16) NOT NULL DEFAULT 'active' COMMENT 'active / paused / completed',
  created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  updated_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  is_deleted      TINYINT(1) NOT NULL DEFAULT 0 COMMENT '软删除标记',
  deleted_at      DATETIME NULL DEFAULT NULL COMMENT '软删除时间',
  KEY idx_plans_user_status (users_id, status),
  KEY idx_plans_wordbook (wordbooks_id),
  KEY idx_plans_deleted (deleted_at),
  CONSTRAINT fk_plans_user FOREIGN KEY (users_id) REFERENCES users(id) ON DELETE CASCADE,
  CONSTRAINT fk_plans_wordbook FOREIGN KEY (wordbooks_id) REFERENCES wordbooks(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

-- 7. 背词会话
CREATE TABLE study_sessions (
  id              INT AUTO_INCREMENT PRIMARY KEY COMMENT '会话ID',
  users_id         INT      NOT NULL COMMENT '所属用户',
  wordbooks_id     INT      NOT NULL COMMENT '学习词本',
  study_plans_id         INT      NULL DEFAULT NULL COMMENT '关联每日计划',
  status          VARCHAR(16) NOT NULL DEFAULT 'ongoing' COMMENT 'ongoing / finished',
  total_questions INT      NOT NULL DEFAULT 0 COMMENT '本次答题总数',
  correct_count   INT      NOT NULL DEFAULT 0 COMMENT '本次答对总数',
  total_score     INT      NOT NULL DEFAULT 0 COMMENT '本次总得分',
  started_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '开始时间',
  ended_at        DATETIME NULL DEFAULT NULL COMMENT '结束时间',
  is_deleted      TINYINT(1) NOT NULL DEFAULT 0 COMMENT '软删除标记',
  deleted_at      DATETIME NULL DEFAULT NULL COMMENT '软删除时间',
  KEY idx_sessions_user_started (users_id, started_at),
  KEY idx_sessions_deleted (deleted_at),
  CONSTRAINT fk_sessions_user FOREIGN KEY (users_id) REFERENCES users(id) ON DELETE CASCADE,
  CONSTRAINT fk_sessions_wordbook FOREIGN KEY (wordbooks_id) REFERENCES wordbooks(id) ON DELETE CASCADE,
  CONSTRAINT fk_sessions_plan FOREIGN KEY (study_plans_id) REFERENCES study_plans(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

-- 8. 答题明细事实表（按高频场景设计复合索引，全部附带 is_deleted=0 条件）
CREATE TABLE study_records (
  id                 INT AUTO_INCREMENT PRIMARY KEY COMMENT '答题记录ID',
  users_id            INT      NOT NULL COMMENT '所属用户',
  study_sessions_id         INT      NOT NULL COMMENT '所属会话',
  wordbooks_id        INT      NOT NULL COMMENT '冗余词本ID，便于统计',
  words_id            INT      NOT NULL COMMENT '考查单词',
  question_type      TINYINT  NOT NULL COMMENT '题型枚举 1~4',
  source_type        VARCHAR(16) NOT NULL DEFAULT 'plan' COMMENT 'new / review / plan / practice',
  difficulty_level   TINYINT  NOT NULL COMMENT '答题时难度等级快照',
  options_json       TEXT     NOT NULL COMMENT '选项快照 JSON 数组（审计归档）',
  user_answer_json   TEXT     NOT NULL COMMENT '用户所选选项 key 数组（审计归档）',
  correct_answer_json TEXT    NOT NULL COMMENT '正确选项 key 数组（审计归档）',
  is_correct         TINYINT(1) NOT NULL COMMENT '是否正确',
  score              INT      NOT NULL DEFAULT 0 COMMENT '本题得分（答错为 0）',
  duration_ms        INT      NOT NULL DEFAULT 0 COMMENT '答题耗时（毫秒）',
  study_date         DATE     NOT NULL COMMENT '答题日期 YYYY-MM-DD',
  studied_at         DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '答题时间戳',
  is_deleted         TINYINT(1) NOT NULL DEFAULT 0 COMMENT '软删除标记',
  deleted_at         DATETIME NULL DEFAULT NULL COMMENT '软删除时间',
  KEY idx_records_user_date (users_id, study_date, is_deleted),
  KEY idx_records_user_book_date (users_id, wordbooks_id, study_date, is_deleted),
  KEY idx_records_session (study_sessions_id, is_deleted),
  KEY idx_records_session_user (study_sessions_id, users_id, id),
  KEY idx_records_user_word (users_id, words_id, studied_at, is_deleted),
  KEY idx_records_user_word_id (users_id, words_id, id DESC, is_correct, is_deleted),
  KEY idx_records_user_type_date (users_id, question_type, study_date, words_id, is_deleted),
  KEY idx_records_stats_cover (users_id, study_date, words_id, wordbooks_id, is_correct, score, duration_ms, is_deleted),
  KEY idx_records_deleted (deleted_at),
  CONSTRAINT fk_records_user FOREIGN KEY (users_id) REFERENCES users(id) ON DELETE CASCADE,
  CONSTRAINT fk_records_session FOREIGN KEY (study_sessions_id) REFERENCES study_sessions(id) ON DELETE CASCADE,
  CONSTRAINT fk_records_wordbook FOREIGN KEY (wordbooks_id) REFERENCES wordbooks(id) ON DELETE CASCADE,
  CONSTRAINT fk_records_word FOREIGN KEY (words_id) REFERENCES words(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

-- 8b. JSON 选项快照规范化子表：把高频选项级检索从 json_extract 转为索引 JOIN
CREATE TABLE study_record_options (
  id           INT AUTO_INCREMENT PRIMARY KEY COMMENT '选项快照ID',
  study_records_id    INT          NOT NULL COMMENT '所属答题明细',
  option_key   VARCHAR(8)   NOT NULL COMMENT '选项键 A/B/C/D',
  option_text  VARCHAR(500) NOT NULL DEFAULT '' COMMENT '选项文本快照',
  is_correct   TINYINT      NOT NULL DEFAULT -1 COMMENT '1 正确 / 0 错误 / -1 历史未知',
  is_selected  TINYINT(1)   NOT NULL DEFAULT 0 COMMENT '是否被用户选中',
  is_deleted   TINYINT(1)   NOT NULL DEFAULT 0 COMMENT '软删除标记',
  deleted_at   DATETIME     NULL DEFAULT NULL COMMENT '软删除时间',
  UNIQUE KEY ux_sro_record_key (study_records_id, option_key, is_deleted),
  KEY idx_sro_record (study_records_id, is_deleted),
  KEY idx_sro_key (option_key, is_correct, is_selected, is_deleted),
  KEY idx_sro_deleted (deleted_at),
  CONSTRAINT fk_sro_record FOREIGN KEY (study_records_id) REFERENCES study_records(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

-- 9. 词典导入历史
CREATE TABLE import_logs (
  id            INT AUTO_INCREMENT PRIMARY KEY COMMENT '导入日志ID',
  users_id       INT      NOT NULL COMMENT '导入人',
  wordbooks_id   INT      NULL DEFAULT NULL COMMENT '目标词本',
  file_name     VARCHAR(255) NOT NULL COMMENT '源文件名（不保存绝对路径）',
  file_format   VARCHAR(8) NOT NULL COMMENT 'txt / csv',
  total_rows    INT      NOT NULL DEFAULT 0 COMMENT '解析总行数',
  success_rows  INT      NOT NULL DEFAULT 0 COMMENT '成功入库行数（含更新）',
  failed_rows   INT      NOT NULL DEFAULT 0 COMMENT '失败/跳过行数',
  status        VARCHAR(16) NOT NULL DEFAULT 'success' COMMENT 'success / partial / failed',
  error_detail  TEXT     NOT NULL COMMENT '失败行摘要（最多保留前 20 条）',
  imported_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '导入时间',
  is_deleted    TINYINT(1) NOT NULL DEFAULT 0 COMMENT '软删除标记',
  deleted_at    DATETIME NULL DEFAULT NULL COMMENT '软删除时间',
  KEY idx_import_logs_user (users_id, imported_at),
  KEY idx_import_deleted (deleted_at),
  CONSTRAINT fk_import_logs_user FOREIGN KEY (users_id) REFERENCES users(id) ON DELETE CASCADE,
  CONSTRAINT fk_import_logs_wordbook FOREIGN KEY (wordbooks_id) REFERENCES wordbooks(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

-- 初始化系统公共词本（与 SQLite init_app 行为一致）
INSERT INTO wordbooks (name, users_id, is_system, description, source_file)
SELECT '公共基础词本', NULL, 1, '系统预置的共享基础词表，所有登录用户可用', 'sample_dict.csv'
WHERE NOT EXISTS (SELECT 1 FROM wordbooks WHERE is_system = 1 AND name = '公共基础词本' AND is_deleted = 0);

-- 唯一事实源触发器：study_records 明细与派生统计保持一致（仅统计 is_deleted=0 的明细）
DELIMITER $$
CREATE TRIGGER trg_study_records_ai AFTER INSERT ON study_records
FOR EACH ROW
BEGIN
  INSERT INTO user_word_progress (
    users_id, words_id, mastery_status, streak_correct, difficulty_level,
    total_attempts, correct_count, accuracy_rate
  ) VALUES (
    NEW.users_id, NEW.words_id, 1, IF(NEW.is_correct = 1, 1, 0), NEW.difficulty_level,
    1, IF(NEW.is_correct = 1, 1, 0), IF(NEW.is_correct = 1, 1, 0)
  )
  ON DUPLICATE KEY UPDATE
    is_deleted = 0,
    deleted_at = NULL,
    mastery_status = IF(NEW.is_correct = 1 AND streak_correct + 1 >= 3, 2, 1),
    streak_correct = IF(NEW.is_correct = 1, streak_correct + 1, 0),
    total_attempts = total_attempts + 1,
    correct_count = correct_count + NEW.is_correct,
    accuracy_rate = (correct_count + NEW.is_correct) / (total_attempts + 1),
    updated_at = CURRENT_TIMESTAMP;

  UPDATE study_sessions
     SET total_questions = total_questions + 1,
         correct_count = correct_count + NEW.is_correct,
         total_score = total_score + NEW.score
   WHERE id = NEW.study_sessions_id AND users_id = NEW.users_id;

  -- MySQL 8.0+ 可开启下列 JSON_TABLE 触发器自动展开选项快照；
  -- MySQL 5.7 兼容模式下由应用写入层同步 study_record_options。
END$$

CREATE TRIGGER trg_study_records_au AFTER UPDATE ON study_records
FOR EACH ROW
BEGIN
  IF NEW.is_deleted <> OLD.is_deleted THEN
    UPDATE study_record_options
       SET is_deleted = NEW.is_deleted, deleted_at = NEW.deleted_at
     WHERE study_records_id = NEW.id;

    UPDATE user_word_progress
       SET total_attempts = (SELECT COUNT(*) FROM study_records r
                              WHERE r.users_id = NEW.users_id AND r.words_id = NEW.words_id AND r.is_deleted = 0),
           correct_count = (SELECT COALESCE(SUM(r.is_correct), 0) FROM study_records r
                             WHERE r.users_id = NEW.users_id AND r.words_id = NEW.words_id AND r.is_deleted = 0),
           accuracy_rate = IF((SELECT COUNT(*) FROM study_records r
                                WHERE r.users_id = NEW.users_id AND r.words_id = NEW.words_id AND r.is_deleted = 0) > 0,
                              (SELECT COALESCE(SUM(r.is_correct), 0) FROM study_records r
                                WHERE r.users_id = NEW.users_id AND r.words_id = NEW.words_id AND r.is_deleted = 0) /
                              (SELECT COUNT(*) FROM study_records r
                                WHERE r.users_id = NEW.users_id AND r.words_id = NEW.words_id AND r.is_deleted = 0), 0),
           streak_correct = COALESCE((SELECT COUNT(*) FROM study_records r
                                       WHERE r.users_id = NEW.users_id AND r.words_id = NEW.words_id AND r.is_deleted = 0
                                         AND r.id > COALESCE((SELECT MAX(r2.id) FROM study_records r2
                                                               WHERE r2.users_id = NEW.users_id
                                                                 AND r2.words_id = NEW.words_id
                                                                 AND r2.is_deleted = 0
                                                                 AND r2.is_correct = 0), 0)), 0),
           is_deleted = IF(EXISTS (SELECT 1 FROM study_records r
                                    WHERE r.users_id = NEW.users_id AND r.words_id = NEW.words_id AND r.is_deleted = 0),
                           0, is_deleted),
           updated_at = CURRENT_TIMESTAMP
     WHERE users_id = NEW.users_id AND words_id = NEW.words_id;

    UPDATE user_word_progress
       SET mastery_status = IF(streak_correct >= 3, 2, 1)
     WHERE users_id = NEW.users_id AND words_id = NEW.words_id;

    UPDATE study_sessions
       SET total_questions = (SELECT COUNT(*) FROM study_records r
                               WHERE r.study_sessions_id = NEW.study_sessions_id AND r.users_id = NEW.users_id AND r.is_deleted = 0),
           correct_count = (SELECT COALESCE(SUM(r.is_correct), 0) FROM study_records r
                             WHERE r.study_sessions_id = NEW.study_sessions_id AND r.users_id = NEW.users_id AND r.is_deleted = 0),
           total_score = (SELECT COALESCE(SUM(r.score), 0) FROM study_records r
                           WHERE r.study_sessions_id = NEW.study_sessions_id AND r.users_id = NEW.users_id AND r.is_deleted = 0)
     WHERE id = NEW.study_sessions_id AND users_id = NEW.users_id;
  END IF;
END$$

CREATE TRIGGER trg_study_records_ad AFTER DELETE ON study_records
FOR EACH ROW
BEGIN
  DELETE FROM user_word_progress
   WHERE users_id = OLD.users_id AND words_id = OLD.words_id
     AND NOT EXISTS (SELECT 1 FROM study_records r
                      WHERE r.users_id = OLD.users_id AND r.words_id = OLD.words_id AND r.is_deleted = 0);

  UPDATE user_word_progress
     SET total_attempts = (SELECT COUNT(*) FROM study_records r
                            WHERE r.users_id = OLD.users_id AND r.words_id = OLD.words_id AND r.is_deleted = 0),
         correct_count = (SELECT COALESCE(SUM(r.is_correct), 0) FROM study_records r
                           WHERE r.users_id = OLD.users_id AND r.words_id = OLD.words_id AND r.is_deleted = 0),
         accuracy_rate = IF((SELECT COUNT(*) FROM study_records r
                              WHERE r.users_id = OLD.users_id AND r.words_id = OLD.words_id AND r.is_deleted = 0) > 0,
                            (SELECT COALESCE(SUM(r.is_correct), 0) FROM study_records r
                              WHERE r.users_id = OLD.users_id AND r.words_id = OLD.words_id AND r.is_deleted = 0) /
                            (SELECT COUNT(*) FROM study_records r
                              WHERE r.users_id = OLD.users_id AND r.words_id = OLD.words_id AND r.is_deleted = 0), 0),
         streak_correct = COALESCE((SELECT COUNT(*) FROM study_records r
                                     WHERE r.users_id = OLD.users_id AND r.words_id = OLD.words_id AND r.is_deleted = 0
                                       AND r.id > COALESCE((SELECT MAX(r2.id) FROM study_records r2
                                                             WHERE r2.users_id = OLD.users_id
                                                               AND r2.words_id = OLD.words_id
                                                               AND r2.is_deleted = 0
                                                               AND r2.is_correct = 0), 0)), 0),
         updated_at = CURRENT_TIMESTAMP
   WHERE users_id = OLD.users_id AND words_id = OLD.words_id;

  UPDATE user_word_progress
     SET mastery_status = IF(streak_correct >= 3, 2, 1)
   WHERE users_id = OLD.users_id AND words_id = OLD.words_id;

  UPDATE study_sessions
     SET total_questions = GREATEST(0, total_questions - 1),
         correct_count = GREATEST(0, correct_count - OLD.is_correct),
         total_score = GREATEST(0, total_score - OLD.score)
   WHERE id = OLD.study_sessions_id AND users_id = OLD.users_id;
END$$
DELIMITER ;
