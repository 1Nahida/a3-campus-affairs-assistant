-- A3 校园事务咨询助手 · 数据库结构
-- MySQL 8.0 / utf8mb4
-- 创建：mysql -u root -p < db/schema.sql

CREATE DATABASE IF NOT EXISTS a3_campus
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_0900_ai_ci;

USE a3_campus;

-- ---------------------------------------------------------------
-- 用户与身份
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS users (
  id            INT UNSIGNED NOT NULL AUTO_INCREMENT,
  username      VARCHAR(64)  NOT NULL COMMENT '登录名',
  password_hash VARCHAR(128) NOT NULL COMMENT 'pbkdf2_sha256 十六进制',
  salt          VARCHAR(64)  NOT NULL COMMENT '每用户独立盐值',
  role          ENUM('admin','student','teacher') NOT NULL DEFAULT 'student',
  display_name  VARCHAR(64)  NOT NULL DEFAULT '',
  class_name    VARCHAR(64)  NOT NULL DEFAULT '' COMMENT '班级名称',
  grade         VARCHAR(16)  NOT NULL DEFAULT '' COMMENT '年级',
  is_active     TINYINT(1)   NOT NULL DEFAULT 1,
  created_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  last_login_at DATETIME     NULL COMMENT '最近登录时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_username (username)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='用户';

-- ---------------------------------------------------------------
-- 会话与消息（当前会话的连续性）
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS sessions (
  id             INT UNSIGNED NOT NULL AUTO_INCREMENT,
  user_id        INT UNSIGNED NOT NULL,
  session_key    VARCHAR(64)  NOT NULL COMMENT '前端 cookie 里的会话标识',
  title          VARCHAR(128) NOT NULL DEFAULT '',
  created_at     DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  last_active_at DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_session_key (session_key),
  KEY idx_user_active (user_id, last_active_at),
  CONSTRAINT fk_sessions_user FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='会话';

CREATE TABLE IF NOT EXISTS messages (
  id         BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  session_id INT UNSIGNED    NOT NULL,
  role       ENUM('user','assistant','system') NOT NULL,
  content    MEDIUMTEXT      NOT NULL,
  meta       JSON            NULL COMMENT '检索段数/工具/耗时等',
  created_at DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_session_time (session_id, created_at),
  CONSTRAINT fk_messages_session FOREIGN KEY (session_id) REFERENCES sessions (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='对话消息';

-- ---------------------------------------------------------------
-- 问题追踪（跨会话记忆的核心）
-- 老师举的例子：「我昨天那个问题有答案了吗？」
-- 需要一个可追踪的「问题实体」，而不是只有对话流水
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS questions (
  id          INT UNSIGNED NOT NULL AUTO_INCREMENT,
  user_id     INT UNSIGNED NOT NULL,
  session_id  INT UNSIGNED NULL COMMENT '首次提问所在会话，可能已被清理',
  question    VARCHAR(500) NOT NULL,
  status      ENUM('open','answered','closed') NOT NULL DEFAULT 'open',
  answer      TEXT         NULL,
  answer_note VARCHAR(255) NOT NULL DEFAULT '' COMMENT '未答原因：知识库缺、需窗口核实等',
  created_at  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  answered_at DATETIME     NULL,
  PRIMARY KEY (id),
  KEY idx_user_status (user_id, status, created_at),
  CONSTRAINT fk_questions_user FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='问题追踪（跨会话记忆）';

-- ---------------------------------------------------------------
-- 预审记录（模拟提交，不对接学校真实接口）
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS prechecks (
  id           INT UNSIGNED NOT NULL AUTO_INCREMENT,
  user_id      INT UNSIGNED NOT NULL,
  pre_id       VARCHAR(32)  NOT NULL COMMENT 'PRE- 开头',
  item_id      VARCHAR(32)  NOT NULL,
  student_type VARCHAR(16)  NOT NULL DEFAULT '',
  materials    JSON         NULL,
  created_at   DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_pre_id (pre_id),
  KEY idx_user_time (user_id, created_at),
  CONSTRAINT fk_prechecks_user FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='预审记录';

-- ---------------------------------------------------------------
-- 知识库文档（上传入库）
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS kb_docs (
  id           INT UNSIGNED NOT NULL AUTO_INCREMENT,
  filename     VARCHAR(255) NOT NULL COMMENT '原始文件名',
  title        VARCHAR(255) NOT NULL DEFAULT '',
  dept         VARCHAR(64)  NOT NULL DEFAULT '' COMMENT '所属部门（可留空）',
  content_hash CHAR(64)     NOT NULL COMMENT '整篇文本 sha256，用于去重',
  chars        INT UNSIGNED NOT NULL DEFAULT 0,
  chunks       INT UNSIGNED NOT NULL DEFAULT 0,
  status       ENUM('active','archived') NOT NULL DEFAULT 'active',
  uploaded_by  INT UNSIGNED NULL,
  created_at   DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  rag_file     VARCHAR(128) NULL COMMENT '同步到 knowledge_base/ 的文件名',
  PRIMARY KEY (id),
  UNIQUE KEY uk_content_hash (content_hash),
  KEY idx_status_time (status, created_at),
  CONSTRAINT fk_kb_docs_user FOREIGN KEY (uploaded_by) REFERENCES users (id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='知识库文档';

CREATE TABLE IF NOT EXISTS kb_chunks (
  id         BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  doc_id     INT UNSIGNED    NOT NULL,
  idx        INT UNSIGNED    NOT NULL COMMENT '文档内序号',
  content    TEXT            NOT NULL,
  page       INT UNSIGNED    NULL COMMENT 'PDF 页码',
  created_at DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_doc_idx (doc_id, idx),
  CONSTRAINT fk_kb_chunks_doc FOREIGN KEY (doc_id) REFERENCES kb_docs (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='知识库分块';

-- ---------------------------------------------------------------
-- 操作日志（登录、上传、预审等，供后台查看）
-- ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS audit_log (
  id         BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  user_id    INT UNSIGNED    NULL,
  action     VARCHAR(64)     NOT NULL,
  detail     VARCHAR(500)    NOT NULL DEFAULT '',
  created_at DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_time (created_at),
  CONSTRAINT fk_audit_user FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='操作日志';
