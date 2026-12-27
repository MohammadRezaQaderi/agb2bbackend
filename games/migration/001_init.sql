-- Games section, first migration. Only creates tables that start with game_.
SET XACT_ABORT ON;
BEGIN TRANSACTION;

CREATE TABLE dbo.game_schema_migration (
  name NVARCHAR(120) NOT NULL CONSTRAINT pk_game_schema_migration PRIMARY KEY,
  applied_at DATETIME2(3) NOT NULL CONSTRAINT df_game_mig_at DEFAULT SYSUTCDATETIME()
);

CREATE TABLE dbo.game_profile (
  user_id INT NOT NULL CONSTRAINT pk_game_profile PRIMARY KEY,
  nickname NVARCHAR(40) NULL,
  xp INT NOT NULL CONSTRAINT df_game_profile_xp DEFAULT 0,
  level_no INT NOT NULL CONSTRAINT df_game_profile_level DEFAULT 1,
  coins INT NOT NULL CONSTRAINT df_game_profile_coins DEFAULT 0,
  week_key CHAR(10) NULL,
  week_active_days TINYINT NOT NULL CONSTRAINT df_game_profile_days DEFAULT 0,
  streak_weeks INT NOT NULL CONSTRAINT df_game_profile_streak DEFAULT 0,
  avatar_json NVARCHAR(MAX) NOT NULL CONSTRAINT df_game_profile_avatar DEFAULT N'{}',
  settings_json NVARCHAR(MAX) NOT NULL CONSTRAINT df_game_profile_settings DEFAULT N'{}',
  onboarded_at DATETIME2(3) NULL,
  created_time DATETIME2(3) NOT NULL CONSTRAINT df_game_profile_created DEFAULT SYSUTCDATETIME(),
  edited_time DATETIME2(3) NOT NULL CONSTRAINT df_game_profile_edited DEFAULT SYSUTCDATETIME(),
  CONSTRAINT ck_game_profile_values CHECK (xp >= 0 AND coins >= 0 AND level_no >= 1),
  CONSTRAINT ck_game_profile_avatar CHECK (ISJSON(avatar_json) = 1),
  CONSTRAINT ck_game_profile_settings CHECK (ISJSON(settings_json) = 1)
);

CREATE TABLE dbo.game_progress (
  id BIGINT IDENTITY(1,1) NOT NULL CONSTRAINT pk_game_progress PRIMARY KEY,
  user_id INT NOT NULL,
  game_id VARCHAR(8) NOT NULL,
  stage INT NOT NULL CONSTRAINT df_game_progress_stage DEFAULT 1,
  max_stage INT NOT NULL CONSTRAINT df_game_progress_max DEFAULT 1,
  streak TINYINT NOT NULL CONSTRAINT df_game_progress_streak DEFAULT 0,
  fails TINYINT NOT NULL CONSTRAINT df_game_progress_fails DEFAULT 0,
  micro DECIMAL(4,2) NOT NULL CONSTRAINT df_game_progress_micro DEFAULT 0,
  stars_total INT NOT NULL CONSTRAINT df_game_progress_stars DEFAULT 0,
  points_total INT NOT NULL CONSTRAINT df_game_progress_points DEFAULT 0,
  best_score DECIMAL(12,2) NULL,
  rounds_count INT NOT NULL CONSTRAINT df_game_progress_rounds DEFAULT 0,
  stage_stars_json NVARCHAR(MAX) NOT NULL CONSTRAINT df_game_progress_ss DEFAULT N'{}',
  extra_json NVARCHAR(MAX) NOT NULL CONSTRAINT df_game_progress_extra DEFAULT N'{}',
  resume_round_id BIGINT NULL,
  resume_json NVARCHAR(MAX) NULL,
  resume_expires_at DATETIME2(3) NULL,
  last_played_at DATETIME2(3) NULL,
  created_time DATETIME2(3) NOT NULL CONSTRAINT df_game_progress_created DEFAULT SYSUTCDATETIME(),
  edited_time DATETIME2(3) NOT NULL CONSTRAINT df_game_progress_edited DEFAULT SYSUTCDATETIME(),
  CONSTRAINT uq_game_progress_user_game UNIQUE (user_id, game_id),
  CONSTRAINT ck_game_progress_stage CHECK (stage >= 1 AND max_stage >= stage),
  CONSTRAINT ck_game_progress_micro CHECK (micro BETWEEN -0.5 AND 0.5),
  CONSTRAINT ck_game_progress_json CHECK (ISJSON(stage_stars_json) = 1 AND ISJSON(extra_json) = 1),
  CONSTRAINT ck_game_progress_resume CHECK (resume_json IS NULL OR ISJSON(resume_json) = 1)
);
CREATE INDEX ix_game_progress_user_last ON dbo.game_progress (user_id, last_played_at DESC);

CREATE TABLE dbo.game_round (
  id BIGINT IDENTITY(1,1) NOT NULL CONSTRAINT pk_game_round PRIMARY KEY,
  user_id INT NOT NULL,
  game_id VARCHAR(8) NOT NULL,
  client_round_id VARCHAR(64) NOT NULL,
  stage INT NOT NULL,
  chapter TINYINT NOT NULL,
  seed BIGINT NOT NULL,
  params_json NVARCHAR(MAX) NOT NULL,
  status VARCHAR(12) NOT NULL CONSTRAINT df_game_round_status DEFAULT 'open',
  outcome VARCHAR(12) NULL,
  accuracy DECIMAL(5,4) NULL,
  score DECIMAL(12,2) NULL,
  stars TINYINT NULL,
  duration_ms INT NULL,
  metrics_json NVARCHAR(MAX) NULL,
  reaction_json NVARCHAR(MAX) NULL,
  response_json NVARCHAR(MAX) NULL,
  is_test BIT NOT NULL CONSTRAINT df_game_round_test DEFAULT 0,
  started_at DATETIME2(3) NOT NULL CONSTRAINT df_game_round_started DEFAULT SYSUTCDATETIME(),
  finished_at DATETIME2(3) NULL,
  CONSTRAINT uq_game_round_client UNIQUE (user_id, client_round_id),
  CONSTRAINT ck_game_round_status CHECK (status IN ('open','finished','abandoned')),
  CONSTRAINT ck_game_round_outcome CHECK (outcome IS NULL OR outcome IN
    ('advance','badge','half','near','fail','back','practice','invalid')),
  CONSTRAINT ck_game_round_acc CHECK (accuracy IS NULL OR accuracy BETWEEN 0 AND 1),
  CONSTRAINT ck_game_round_params CHECK (ISJSON(params_json) = 1)
);
CREATE INDEX ix_game_round_user_game ON dbo.game_round (user_id, game_id, finished_at DESC)
  INCLUDE (stage, outcome, accuracy, score, stars);

CREATE TABLE dbo.game_reward_ledger (
  id BIGINT IDENTITY(1,1) NOT NULL CONSTRAINT pk_game_reward_ledger PRIMARY KEY,
  user_id INT NOT NULL,
  reward_key VARCHAR(120) NOT NULL,
  reason VARCHAR(30) NOT NULL,
  xp_delta INT NOT NULL CONSTRAINT df_game_reward_xp DEFAULT 0,
  coin_delta INT NOT NULL CONSTRAINT df_game_reward_coin DEFAULT 0,
  round_id BIGINT NULL CONSTRAINT fk_game_reward_round REFERENCES dbo.game_round(id),
  created_time DATETIME2(3) NOT NULL CONSTRAINT df_game_reward_created DEFAULT SYSUTCDATETIME(),
  CONSTRAINT uq_game_reward_key UNIQUE (user_id, reward_key)
);

CREATE TABLE dbo.game_badge (
  id BIGINT IDENTITY(1,1) NOT NULL CONSTRAINT pk_game_badge PRIMARY KEY,
  user_id INT NOT NULL,
  badge_code VARCHAR(40) NOT NULL,
  earned_at DATETIME2(3) NOT NULL CONSTRAINT df_game_badge_at DEFAULT SYSUTCDATETIME(),
  CONSTRAINT uq_game_badge UNIQUE (user_id, badge_code)
);

CREATE TABLE dbo.game_inventory (
  id BIGINT IDENTITY(1,1) NOT NULL CONSTRAINT pk_game_inventory PRIMARY KEY,
  user_id INT NOT NULL,
  item_code VARCHAR(40) NOT NULL,
  acquired_at DATETIME2(3) NOT NULL CONSTRAINT df_game_inventory_at DEFAULT SYSUTCDATETIME(),
  CONSTRAINT uq_game_inventory UNIQUE (user_id, item_code)
);

CREATE TABLE dbo.game_content_item (
  id BIGINT IDENTITY(1,1) NOT NULL CONSTRAINT pk_game_content_item PRIMARY KEY,
  bank VARCHAR(40) NOT NULL,
  item_key VARCHAR(80) NOT NULL,
  chapter TINYINT NOT NULL,
  payload_json NVARCHAR(MAX) NOT NULL,
  status VARCHAR(12) NOT NULL CONSTRAINT df_game_content_status DEFAULT 'draft',
  version_no INT NOT NULL CONSTRAINT df_game_content_version DEFAULT 1,
  reviewed_by NVARCHAR(120) NULL,
  reviewed_at DATETIME2(3) NULL,
  created_time DATETIME2(3) NOT NULL CONSTRAINT df_game_content_created DEFAULT SYSUTCDATETIME(),
  edited_time DATETIME2(3) NOT NULL CONSTRAINT df_game_content_edited DEFAULT SYSUTCDATETIME(),
  CONSTRAINT uq_game_content_key UNIQUE (bank, item_key),
  CONSTRAINT ck_game_content_chapter CHECK (chapter BETWEEN 1 AND 10),
  CONSTRAINT ck_game_content_status CHECK (status IN ('draft','approved','retired')),
  CONSTRAINT ck_game_content_review CHECK (status <> 'approved' OR reviewed_by IS NOT NULL),
  CONSTRAINT ck_game_content_json CHECK (ISJSON(payload_json) = 1)
);
CREATE INDEX ix_game_content_pick ON dbo.game_content_item (bank, status, chapter);

CREATE TABLE dbo.game_content_seen (
  user_id INT NOT NULL,
  content_id BIGINT NOT NULL CONSTRAINT fk_game_seen_content REFERENCES dbo.game_content_item(id),
  seen_count INT NOT NULL CONSTRAINT df_game_seen_count DEFAULT 1,
  last_seen_at DATETIME2(3) NOT NULL CONSTRAINT df_game_seen_at DEFAULT SYSUTCDATETIME(),
  CONSTRAINT pk_game_content_seen PRIMARY KEY (user_id, content_id)
);

CREATE TABLE dbo.game_daily_plan (
  id BIGINT IDENTITY(1,1) NOT NULL CONSTRAINT pk_game_daily_plan PRIMARY KEY,
  user_id INT NOT NULL,
  local_day DATE NOT NULL,
  quests_json NVARCHAR(MAX) NOT NULL,
  active_seconds INT NOT NULL CONSTRAINT df_game_daily_seconds DEFAULT 0,
  completed_at DATETIME2(3) NULL,
  CONSTRAINT uq_game_daily_plan UNIQUE (user_id, local_day),
  CONSTRAINT ck_game_daily_json CHECK (ISJSON(quests_json) = 1)
);

CREATE TABLE dbo.game_approval (
  id BIGINT IDENTITY(1,1) NOT NULL CONSTRAINT pk_game_approval PRIMARY KEY,
  user_id INT NOT NULL,
  game_id VARCHAR(8) NOT NULL,
  chapter TINYINT NOT NULL,
  requested_at DATETIME2(3) NOT NULL CONSTRAINT df_game_approval_req DEFAULT SYSUTCDATETIME(),
  approved_by INT NULL,
  approved_at DATETIME2(3) NULL,
  revoked_at DATETIME2(3) NULL,
  CONSTRAINT uq_game_approval UNIQUE (user_id, game_id, chapter)
);

CREATE TABLE dbo.game_assignment (
  id BIGINT IDENTITY(1,1) NOT NULL CONSTRAINT pk_game_assignment PRIMARY KEY,
  user_id INT NOT NULL,
  game_id VARCHAR(8) NOT NULL,
  assigned_by INT NOT NULL,
  assigned_at DATETIME2(3) NOT NULL CONSTRAINT df_game_assignment_at DEFAULT SYSUTCDATETIME(),
  removed_at DATETIME2(3) NULL,
  CONSTRAINT uq_game_assignment UNIQUE (user_id, game_id)
);

CREATE TABLE dbo.game_private_note (
  id BIGINT IDENTITY(1,1) NOT NULL CONSTRAINT pk_game_private_note PRIMARY KEY,
  user_id INT NOT NULL,
  game_id VARCHAR(8) NOT NULL,
  note_kind VARCHAR(30) NOT NULL,
  body NVARCHAR(2000) NOT NULL,
  shared_with_consultant BIT NOT NULL CONSTRAINT df_game_note_shared DEFAULT 0,
  created_time DATETIME2(3) NOT NULL CONSTRAINT df_game_note_created DEFAULT SYSUTCDATETIME(),
  deleted_at DATETIME2(3) NULL
);
CREATE INDEX ix_game_note_user ON dbo.game_private_note (user_id, created_time DESC);

CREATE TABLE dbo.game_challenge (
  id BIGINT IDENTITY(1,1) NOT NULL CONSTRAINT pk_game_challenge PRIMARY KEY,
  code CHAR(6) NOT NULL CONSTRAINT uq_game_challenge_code UNIQUE,
  owner_user_id INT NOT NULL,
  game_id VARCHAR(8) NOT NULL,
  stage INT NOT NULL,
  seed BIGINT NOT NULL,
  expires_at DATETIME2(3) NOT NULL,
  created_time DATETIME2(3) NOT NULL CONSTRAINT df_game_challenge_created DEFAULT SYSUTCDATETIME()
);

CREATE TABLE dbo.game_challenge_entry (
  challenge_id BIGINT NOT NULL CONSTRAINT fk_game_entry_challenge REFERENCES dbo.game_challenge(id),
  user_id INT NOT NULL,
  round_id BIGINT NOT NULL CONSTRAINT fk_game_entry_round REFERENCES dbo.game_round(id),
  score DECIMAL(12,2) NOT NULL,
  CONSTRAINT pk_game_challenge_entry PRIMARY KEY (challenge_id, user_id)
);

CREATE TABLE dbo.game_access (
  user_id INT NOT NULL CONSTRAINT pk_game_access PRIMARY KEY,
  plan_code VARCHAR(20) NOT NULL CONSTRAINT df_game_access_plan DEFAULT 'free',
  source VARCHAR(40) NOT NULL,
  valid_until DATETIME2(3) NULL,
  edited_time DATETIME2(3) NOT NULL CONSTRAINT df_game_access_edited DEFAULT SYSUTCDATETIME(),
  CONSTRAINT ck_game_access_plan CHECK (plan_code IN ('free','plus','school'))
);

CREATE TABLE dbo.game_event (
  id BIGINT IDENTITY(1,1) NOT NULL CONSTRAINT pk_game_event PRIMARY KEY,
  user_id INT NOT NULL,
  event_name VARCHAR(40) NOT NULL,
  game_id VARCHAR(8) NULL,
  props_json NVARCHAR(1000) NULL,
  occurred_at DATETIME2(3) NOT NULL,
  created_time DATETIME2(3) NOT NULL CONSTRAINT df_game_event_created DEFAULT SYSUTCDATETIME(),
  CONSTRAINT ck_game_event_json CHECK (props_json IS NULL OR ISJSON(props_json) = 1)
);
CREATE INDEX ix_game_event_name_time ON dbo.game_event (event_name, occurred_at);

INSERT INTO dbo.game_schema_migration (name) VALUES (N'001_init');
COMMIT TRANSACTION;
