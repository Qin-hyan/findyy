PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS cameras (
  id              INTEGER PRIMARY KEY,
  name            TEXT NOT NULL UNIQUE,
  source          TEXT NOT NULL,
  model           TEXT,
  width           INTEGER NOT NULL,
  height          INTEGER NOT NULL,
  tz_name         TEXT NOT NULL DEFAULT 'Asia/Shanghai',
  created_at_utc  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS regions (
  id              INTEGER PRIMARY KEY,
  camera_id       INTEGER NOT NULL REFERENCES cameras(id),
  name            TEXT NOT NULL,
  polygon_norm    TEXT NOT NULL,
  kind            TEXT NOT NULL DEFAULT 'surface',
  UNIQUE (camera_id, name)
);

CREATE TABLE IF NOT EXISTS object_classes (
  id              INTEGER PRIMARY KEY,
  name_zh         TEXT NOT NULL UNIQUE,
  name_en         TEXT NOT NULL,
  is_open_vocab   INTEGER NOT NULL DEFAULT 1,
  threshold       REAL,
  context_only    INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS aliases (
  id              INTEGER PRIMARY KEY,
  class_id        INTEGER NOT NULL REFERENCES object_classes(id) ON DELETE CASCADE,
  alias           TEXT NOT NULL,
  lang            TEXT NOT NULL DEFAULT 'zh',
  UNIQUE (alias, lang)
);
CREATE INDEX IF NOT EXISTS idx_alias_class ON aliases(class_id);

CREATE TABLE IF NOT EXISTS captures (
  id              INTEGER PRIMARY KEY,
  camera_id       INTEGER NOT NULL REFERENCES cameras(id),
  device_seq      INTEGER,                       -- 数据库内唯一序号；设备重启 seq 归零时会分配新值
  device_seq_raw  INTEGER,                       -- 设备本次启动报告的原始 seq（用于证据展示）
  captured_at_utc TEXT,                          -- NULL = 时间未同步/未知（绝不伪造）
  captured_at_local TEXT,
  epoch_s         REAL,
  time_synced     INTEGER NOT NULL DEFAULT 0,
  time_source     TEXT NOT NULL,                 -- sntp | sntp_unsynced | file_mtime | manual | client
  uptime_ms       INTEGER,
  received_at_utc TEXT NOT NULL,
  file_path       TEXT NOT NULL,
  image_width     INTEGER NOT NULL,
  image_height    INTEGER NOT NULL,
  image_bytes     INTEGER NOT NULL,
  sha256          TEXT,
  source_ref      TEXT,
  source_kind     TEXT,                          -- esp32 | replay | upload | android | webcam | unknown（数据来源凭据）
  device_id       TEXT,                          -- 采集设备标识（Android device_id / ESP32 等）
  detections_count INTEGER NOT NULL DEFAULT 0,
  status          TEXT NOT NULL DEFAULT 'ok',
  detect_ms       INTEGER,                       -- OWLv2 检测耗时（毫秒）
  embed_ms        INTEGER,                       -- DINOv2 embedding 耗时（毫秒）
  process_ms      INTEGER,                       -- 本帧检测+关联+入库总耗时（毫秒）
  detect_error    TEXT,                          -- 检测失败原因（成功时为 NULL）
  quality_json    TEXT,                          -- 抓拍质量评估（亮度/过曝/Laplacian/门控 flags; NULL=未评估）
  task_id         TEXT,                          -- 连续采集任务 ID（手动抓拍为 NULL）
  original_path   TEXT,                          -- 原始图片仅本地保存；VLM 永远只读处理图
  privacy_status  TEXT,                          -- passed | failed | disabled | pending
  privacy_json    TEXT,                          -- 人物/屏幕检测、遮挡区域、处理耗时
  enhanced_path   TEXT,                          -- 超分后的本地处理图（VLM 只用这版）
  superres_json   TEXT,                          -- 超分方法/倍率/耗时/输入输出尺寸
  processing_status TEXT NOT NULL DEFAULT 'captured', -- captured | queued | processing | done | failed | skipped
  processing_error TEXT,
  processing_started_at_utc TEXT,
  processing_finished_at_utc TEXT,
  skip_reason     TEXT,
  phash           TEXT,                          -- 感知哈希，用于场景变化触发
  scene_change_score REAL,
  vlm_provider    TEXT,
  vlm_model       TEXT,
  pipeline_version TEXT NOT NULL DEFAULT 'legacy',   -- legacy | v8
  vlm_upload_authorized INTEGER NOT NULL DEFAULT 0,  -- 本次图像是否有显式云视觉授权
  UNIQUE (camera_id, device_seq)
);
CREATE INDEX IF NOT EXISTS idx_captures_time ON captures(captured_at_utc DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_captures_recv ON captures(received_at_utc DESC);
CREATE INDEX IF NOT EXISTS idx_captures_pending ON captures(id) WHERE captured_at_utc IS NULL;

CREATE TABLE IF NOT EXISTS tracks (
  id              INTEGER PRIMARY KEY,
  object_uid      TEXT,                          -- 对外稳定身份号；id 仍是数据库主键
  class_id        INTEGER NOT NULL REFERENCES object_classes(id),
  label           TEXT,
  color           TEXT,                          -- 标准中文色名（红色/黑色…）
  color_hex       TEXT,
  prototype       BLOB,                          -- float32 DINOv2 原型向量（L2 归一化）
  color_hist      BLOB,                          -- float32 HSV 颜色直方图
  prototype_n     INTEGER NOT NULL DEFAULT 0,
  first_seen_utc  TEXT,
  last_seen_utc   TEXT,
  last_bbox_norm  TEXT,                          -- 最近一次检测框（归一化），用于固定机位 IoU 先验
  last_capture_id INTEGER REFERENCES captures(id),
  last_region_id  INTEGER REFERENCES regions(id),
  status          TEXT NOT NULL DEFAULT 'active', -- active | merged | archived（档案记录状态）
  user_confirmed  INTEGER NOT NULL DEFAULT 0,
  user_created    INTEGER NOT NULL DEFAULT 0,     -- 用户主动登记的物品档案
  description     TEXT,                           -- 用户填写的描述/备注
  visual_description TEXT,                         -- VLM 可见外观描述（系统证据，非用户备注）
  attributes_json TEXT,                            -- VLM 结构化可见属性
  cover_image_path TEXT,                          -- 用户建档照片（受保护，不参与 FIFO）
  -- 永久首见证据：写入后不得被后续观测覆盖
  first_capture_id   INTEGER REFERENCES captures(id),
  first_detection_id INTEGER REFERENCES detections(id),
  first_region_id    INTEGER REFERENCES regions(id),
  first_region_name  TEXT,
  first_bbox_norm    TEXT,
  -- 生命周期与移动状态分开维护
  lifecycle_status   TEXT NOT NULL DEFAULT 'ACTIVE',  -- ACTIVE | INACTIVE（PENDING 存于 pending_links）
  lifecycle_changed_at_utc TEXT,
  movement_status    TEXT NOT NULL DEFAULT 'UNKNOWN', -- NEVER_MOVED | MOVED_STABLE | MOVING | UNKNOWN
  move_candidate_region_id   INTEGER REFERENCES regions(id),
  move_candidate_region_name TEXT,
  move_candidate_since_utc   TEXT,
  move_candidate_hits        INTEGER NOT NULL DEFAULT 0,
  move_candidate_first_detection_id INTEGER REFERENCES detections(id),
  created_at_utc  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tracks_recent ON tracks(last_seen_utc DESC) WHERE status = 'active';
CREATE INDEX IF NOT EXISTS idx_tracks_class ON tracks(class_id, last_seen_utc DESC);

CREATE TABLE IF NOT EXISTS detections (
  id              INTEGER PRIMARY KEY,
  capture_id      INTEGER NOT NULL REFERENCES captures(id) ON DELETE CASCADE,
  track_id        INTEGER REFERENCES tracks(id),   -- NULL = 灰区挂起（pending_links），尚未归属物品
  class_id        INTEGER NOT NULL REFERENCES object_classes(id),
  region_id       INTEGER REFERENCES regions(id),
  region_name     TEXT,
  bbox_norm       TEXT NOT NULL,                 -- 'x1,y1,x2,y2' 归一化
  bbox_px         TEXT NOT NULL,                 -- 'x1,y1,x2,y2' 像素
  conf            REAL NOT NULL DEFAULT 0,
  crop_path       TEXT,
  embedding       BLOB,
  color_hist      BLOB,                          -- float32 HSV 颜色直方图（挂起观测确认/拒绝建档案时需要）
  color_hex       TEXT,
  link_score      REAL,
  link_method     TEXT,                          -- new | prototype | ambiguous | pending | manual
  link_status     TEXT,                          -- matched | new | ambiguous | manual
  captured_at_utc TEXT,
  created_at_utc  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_det_capture ON detections(capture_id);
CREATE INDEX IF NOT EXISTS idx_det_track ON detections(track_id, captured_at_utc DESC);
CREATE INDEX IF NOT EXISTS idx_det_region ON detections(region_id, captured_at_utc DESC);
CREATE INDEX IF NOT EXISTS idx_det_class ON detections(class_id, captured_at_utc DESC);

CREATE TABLE IF NOT EXISTS link_candidates (
  id              INTEGER PRIMARY KEY,
  detection_id    INTEGER NOT NULL REFERENCES detections(id) ON DELETE CASCADE,
  candidate_track_id INTEGER NOT NULL REFERENCES tracks(id),
  score           REAL NOT NULL,
  created_at_utc  TEXT NOT NULL,
  UNIQUE (detection_id, candidate_track_id)
);

-- 灰区挂起：新观测与历史物品相似度处于灰区时，不新建物品档案、也不强行匹配。
-- 由下一帧更强证据或用户确认/拒绝来落定（D2 修复）。
CREATE TABLE IF NOT EXISTS pending_links (
  id              INTEGER PRIMARY KEY,
  detection_id    INTEGER NOT NULL UNIQUE REFERENCES detections(id) ON DELETE CASCADE,
  capture_id      INTEGER NOT NULL REFERENCES captures(id) ON DELETE CASCADE,
  class_id        INTEGER NOT NULL REFERENCES object_classes(id),
  best_track_id   INTEGER REFERENCES tracks(id),
  best_score      REAL NOT NULL DEFAULT 0,
  second_score    REAL,
  margin          REAL,
  reason          TEXT,
  status          TEXT NOT NULL DEFAULT 'pending',   -- pending | confirmed | rejected
  resolved_track_id INTEGER REFERENCES tracks(id),
  created_at_utc  TEXT NOT NULL,
  resolved_at_utc TEXT
);
CREATE INDEX IF NOT EXISTS idx_pending_status ON pending_links(status, id DESC);

-- 身份事件日志：创建/匹配/挂起/确认/拒绝/合并。用于审计、ID switch 分析与验收证据。
CREATE TABLE IF NOT EXISTS track_events (
  id              INTEGER PRIMARY KEY,
  track_id        INTEGER REFERENCES tracks(id),
  detection_id    INTEGER REFERENCES detections(id),
  capture_id      INTEGER REFERENCES captures(id),
  kind            TEXT NOT NULL,                    -- created | matched | pending | link_confirmed | link_rejected | merged
  from_track_id   INTEGER,
  to_track_id     INTEGER,
  score           REAL,
  detail_json     TEXT,
  created_at_utc  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_track_events_track ON track_events(track_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_track_events_kind ON track_events(kind, id DESC);

-- 多视角身份特征：同一 Object ID 保留多个不同角度/光照的 DINOv2 视图。
-- tracks.prototype 仍是主原型；匹配时取主原型与各视图的最大余弦相似度。
CREATE TABLE IF NOT EXISTS track_views (
  id                  INTEGER PRIMARY KEY,
  track_id            INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
  detection_id        INTEGER REFERENCES detections(id) ON DELETE SET NULL,
  embedding           BLOB NOT NULL,
  color_hist          BLOB,
  bbox_norm           TEXT,
  region_id           INTEGER REFERENCES regions(id) ON DELETE SET NULL,
  observed_at_utc     TEXT,
  created_at_utc      TEXT NOT NULL,
  UNIQUE (track_id, detection_id)
);
CREATE INDEX IF NOT EXISTS idx_track_views_track ON track_views(track_id, id DESC);

-- 有效观察机会：只有真实、时间可信、质量可用且检测流程成功完成的帧才计数。
-- 设备离线、遮挡/黑帧、低质量、检测服务故障都不得成为判定物品失效的证据。
CREATE TABLE IF NOT EXISTS observation_opportunities (
  id               INTEGER PRIMARY KEY,
  camera_id        INTEGER NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
  capture_id       INTEGER NOT NULL UNIQUE REFERENCES captures(id) ON DELETE CASCADE,
  observed_at_utc  TEXT,
  region_id        INTEGER REFERENCES regions(id) ON DELETE SET NULL,
  source_kind      TEXT NOT NULL,
  valid            INTEGER NOT NULL DEFAULT 0,
  invalid_reason   TEXT,
  created_at_utc   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_opportunities_time
  ON observation_opportunities(valid, observed_at_utc, id);
CREATE INDEX IF NOT EXISTS idx_opportunities_capture
  ON observation_opportunities(capture_id);

-- 生命周期事件（失效/重新出现），与移动事件分开审计。
CREATE TABLE IF NOT EXISTS lifecycle_events (
  id                    INTEGER PRIMARY KEY,
  object_id             INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
  kind                  TEXT NOT NULL,             -- became_inactive | reappeared
  from_status           TEXT,
  to_status             TEXT NOT NULL,
  event_at_utc          TEXT NOT NULL,
  evidence_detection_id INTEGER REFERENCES detections(id) ON DELETE SET NULL,
  evidence_capture_id   INTEGER REFERENCES captures(id) ON DELETE SET NULL,
  detail_json           TEXT,
  created_at_utc        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_lifecycle_object ON lifecycle_events(object_id, id DESC);

-- AI 习惯推断与真实观察事实分开保存；本版本只建立结构与统计基础，不生成预测。
CREATE TABLE IF NOT EXISTS ai_habit_inferences (
  id             INTEGER PRIMARY KEY,
  object_id      INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
  kind           TEXT NOT NULL,                    -- common_region | routine | search_hint
  payload_json   TEXT NOT NULL,
  model_version  TEXT,
  confidence     REAL,
  is_prediction  INTEGER NOT NULL DEFAULT 1,
  created_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ai_inferences_object ON ai_habit_inferences(object_id, id DESC);

-- ============================================================
-- 持续观察任务 / 解耦处理队列 / VLM 结果 / 历史图片实验室（v7）
-- ============================================================

CREATE TABLE IF NOT EXISTS capture_tasks (
  id                 TEXT PRIMARY KEY,
  state              TEXT NOT NULL,                -- STOPPED | STARTING | RUNNING | STOPPING | ERROR | DEGRADED
  interval_seconds   REAL NOT NULL,
  started_at_utc     TEXT,
  stopped_at_utc     TEXT,
  cycles             INTEGER NOT NULL DEFAULT 0,
  successes          INTEGER NOT NULL DEFAULT 0,
  failures           INTEGER NOT NULL DEFAULT 0,
  last_success_at_utc TEXT,
  last_error         TEXT,
  last_error_at_utc  TEXT,
  last_capture_id    INTEGER,
  queue_depth        INTEGER NOT NULL DEFAULT 0,
  created_at_utc     TEXT NOT NULL,
  updated_at_utc     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_capture_tasks_state ON capture_tasks(state, updated_at_utc DESC);

CREATE TABLE IF NOT EXISTS processing_jobs (
  id              INTEGER PRIMARY KEY,
  capture_id      INTEGER NOT NULL UNIQUE REFERENCES captures(id) ON DELETE CASCADE,
  task_id         TEXT,
  status          TEXT NOT NULL DEFAULT 'queued', -- queued | running | done | failed | skipped | paused
  stage           TEXT,
  attempts        INTEGER NOT NULL DEFAULT 0,
  error           TEXT,
  skip_reason     TEXT,
  queued_at_utc   TEXT NOT NULL,
  started_at_utc  TEXT,
  finished_at_utc TEXT,
  privacy_ms      INTEGER,
  superres_ms     INTEGER,
  vlm_latency_ms  INTEGER,
  identity_ms     INTEGER,
  total_ms        INTEGER
);
CREATE INDEX IF NOT EXISTS idx_processing_jobs_status ON processing_jobs(status, id);
CREATE INDEX IF NOT EXISTS idx_processing_jobs_task ON processing_jobs(task_id, id);

CREATE TABLE IF NOT EXISTS vlm_observations (
  id              INTEGER PRIMARY KEY,
  capture_id      INTEGER NOT NULL REFERENCES captures(id) ON DELETE CASCADE,
  provider        TEXT,
  model_id        TEXT,
  status          TEXT NOT NULL,                  -- ok | schema_invalid | error | skipped
  detections_json TEXT,
  latency_ms      REAL,
  cost_cny        REAL,
  error           TEXT,
  raw_text        TEXT,
  created_at_utc  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_vlm_obs_capture ON vlm_observations(capture_id, id DESC);

CREATE TABLE IF NOT EXISTS history_batches (
  id              INTEGER PRIMARY KEY,
  name            TEXT NOT NULL,
  source_dir      TEXT NOT NULL,
  time_from       TEXT,
  time_to         TEXT,
  limit_count     INTEGER NOT NULL,
  concurrency     INTEGER NOT NULL DEFAULT 1,
  mode            TEXT NOT NULL DEFAULT 'preview', -- preview | mock_vlm | cloud_vlm
  status          TEXT NOT NULL DEFAULT 'pending', -- pending | running | paused | done | failed | cancelled
  processed       INTEGER NOT NULL DEFAULT 0,
  succeeded       INTEGER NOT NULL DEFAULT 0,
  failed          INTEGER NOT NULL DEFAULT 0,
  skipped         INTEGER NOT NULL DEFAULT 0,
  cursor          INTEGER NOT NULL DEFAULT 0,
  last_error      TEXT,
  created_at_utc  TEXT NOT NULL,
  started_at_utc  TEXT,
  finished_at_utc TEXT
);
CREATE INDEX IF NOT EXISTS idx_history_batches_status ON history_batches(status, id DESC);

CREATE TABLE IF NOT EXISTS history_batch_items (
  id              INTEGER PRIMARY KEY,
  batch_id        INTEGER NOT NULL REFERENCES history_batches(id) ON DELETE CASCADE,
  source_path     TEXT NOT NULL,
  sha256          TEXT,
  status          TEXT NOT NULL,                  -- done | failed | skipped
  privacy_status  TEXT,
  superres_method TEXT,
  error           TEXT,
  result_json     TEXT,
  processed_at_utc TEXT,
  UNIQUE (batch_id, source_path)
);
CREATE INDEX IF NOT EXISTS idx_history_items_batch ON history_batch_items(batch_id, id);

CREATE TABLE IF NOT EXISTS feedback (
  id              INTEGER PRIMARY KEY,
  detection_id    INTEGER REFERENCES detections(id),
  track_id        INTEGER REFERENCES tracks(id),
  action          TEXT NOT NULL,                 -- confirm | wrong_object | wrong_region
  payload         TEXT,
  created_at_utc  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS query_log (
  id              INTEGER PRIMARY KEY,
  raw_text        TEXT NOT NULL,
  plan_json       TEXT,
  parser          TEXT NOT NULL DEFAULT 'rule',
  result_count    INTEGER,
  answer          TEXT,
  latency_ms      INTEGER,
  created_at_utc  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
  key             TEXT PRIMARY KEY,
  value           TEXT
);

-- 端到端验收运行：只记录本机真实操作与证据，供 /workbench 计算 PASS/FAIL/NOT VERIFIED。
CREATE TABLE IF NOT EXISTS acceptance_runs (
  id              INTEGER PRIMARY KEY,
  mode            TEXT NOT NULL,                 -- real_device | replay_demo
  source_kind     TEXT NOT NULL,                 -- 启动时的采集源
  source_ref      TEXT,
  started_at_utc  TEXT NOT NULL,
  finished_at_utc TEXT,
  status          TEXT NOT NULL DEFAULT 'running', -- running | finished
  summary_json    TEXT
);
CREATE INDEX IF NOT EXISTS idx_acceptance_runs_status ON acceptance_runs(status, id DESC);

CREATE TABLE IF NOT EXISTS acceptance_events (
  id              INTEGER PRIMARY KEY,
  run_id          INTEGER NOT NULL REFERENCES acceptance_runs(id) ON DELETE CASCADE,
  kind            TEXT NOT NULL,                 -- probe | capture | query | connect | service_start | service_stop
  ok              INTEGER NOT NULL,
  source_kind     TEXT,
  detail_json     TEXT,
  capture_id      INTEGER REFERENCES captures(id),
  query_log_id    INTEGER REFERENCES query_log(id),
  latency_ms      INTEGER,
  created_at_utc  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_acceptance_events_run ON acceptance_events(run_id, id);

-- 云端同步发件箱：本地观测元数据（不含图像）待上传/已上传/失败。
CREATE TABLE IF NOT EXISTS cloud_outbox (
  id              INTEGER PRIMARY KEY,
  capture_id      INTEGER REFERENCES captures(id) ON DELETE CASCADE,
  client_event_id TEXT NOT NULL UNIQUE,
  payload_json    TEXT NOT NULL,
  status          TEXT NOT NULL DEFAULT 'pending',  -- pending | sent | failed
  attempts        INTEGER NOT NULL DEFAULT 0,
  last_error      TEXT,
  created_at_utc  TEXT NOT NULL,
  updated_at_utc  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cloud_outbox_status ON cloud_outbox(status, id);

-- ============================================================
-- 位置记忆循环存储 / 长期移动事件 / 用户日志（user_version 5）
-- 设计见 docs/design/position_memory.md
-- ============================================================

-- 位置学习样本：参与 FIFO；roi_path 指向 data/memory_fifo/ 下由本模块拥有的 ROI 副本。
CREATE TABLE IF NOT EXISTS position_samples (
  id              INTEGER PRIMARY KEY,
  object_id       INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
  detection_id    INTEGER REFERENCES detections(id) ON DELETE SET NULL,
  capture_id      INTEGER REFERENCES captures(id) ON DELETE SET NULL,
  roi_path        TEXT,
  image_bytes     INTEGER NOT NULL DEFAULT 0,
  feature_bytes   INTEGER NOT NULL DEFAULT 0,
  region_id       INTEGER REFERENCES regions(id) ON DELETE SET NULL,
  region_name     TEXT,
  observed_at_utc TEXT,
  created_at_utc  TEXT NOT NULL,
  protected       INTEGER NOT NULL DEFAULT 0,
  pinned          INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_position_samples_fifo
  ON position_samples(COALESCE(observed_at_utc, created_at_utc), id);
CREATE INDEX IF NOT EXISTS idx_position_samples_object ON position_samples(object_id, id DESC);

-- 确认移动事件；status=active 时可按 gap_days 生成首页长期记忆卡片，dismissed 后不再展示。
CREATE TABLE IF NOT EXISTS memory_events (
  id                    INTEGER PRIMARY KEY,
  object_id             INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
  kind                  TEXT NOT NULL DEFAULT 'move',   -- move（移动事件；长期卡片由 gap_days 判定）
  from_region_id        INTEGER REFERENCES regions(id) ON DELETE SET NULL,
  from_region_name      TEXT,
  to_region_id          INTEGER REFERENCES regions(id) ON DELETE SET NULL,
  to_region_name        TEXT,
  previous_event_id     INTEGER REFERENCES memory_events(id) ON DELETE SET NULL,
  moved_at_utc          TEXT NOT NULL,
  confirmed_at_utc      TEXT NOT NULL,
  gap_days              REAL,
  evidence_detection_id INTEGER REFERENCES detections(id) ON DELETE SET NULL,
  evidence_capture_id   INTEGER REFERENCES captures(id) ON DELETE SET NULL,
  confidence            REAL,
  status                TEXT NOT NULL DEFAULT 'active',  -- active | dismissed
  seen_at_utc           TEXT,
  dismissed_at_utc      TEXT,
  dedupe_key            TEXT NOT NULL UNIQUE,            -- object_id:evidence_detection_id
  created_at_utc        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memory_events_object ON memory_events(object_id, moved_at_utc DESC);
CREATE INDEX IF NOT EXISTS idx_memory_events_gap ON memory_events(gap_days DESC, status);

-- 用户日志（用户内容；永不进入位置学习 FIFO）。
CREATE TABLE IF NOT EXISTS user_logs (
  id               INTEGER PRIMARY KEY,
  object_id        INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
  title            TEXT,
  body             TEXT NOT NULL,
  image_path       TEXT,
  image_sha256     TEXT,
  related_event_id INTEGER REFERENCES memory_events(id) ON DELETE SET NULL,
  is_pinned        INTEGER NOT NULL DEFAULT 0,
  created_at_utc   TEXT NOT NULL,
  updated_at_utc   TEXT NOT NULL,
  deleted_at_utc   TEXT
);
CREATE INDEX IF NOT EXISTS idx_user_logs_object ON user_logs(object_id, created_at_utc DESC);

-- 全局位置学习额度配置（单行）。
CREATE TABLE IF NOT EXISTS memory_storage_config (
  id                     INTEGER PRIMARY KEY CHECK (id = 1),
  max_storage_bytes      INTEGER NOT NULL,
  default_storage_bytes  INTEGER NOT NULL,
  warning_threshold      REAL NOT NULL DEFAULT 0.9,
  eviction_policy        TEXT NOT NULL DEFAULT 'FIFO',
  updated_at_utc         TEXT NOT NULL
);

-- 版本号由 Database.init_schema() 在迁移成功后写入，避免失败时跳过重试。
-- PRAGMA user_version = 6;

-- 采集设备登记（本地清单；不是认证）
CREATE TABLE IF NOT EXISTS devices (
  id             INTEGER PRIMARY KEY,
  device_id      TEXT NOT NULL UNIQUE,
  label          TEXT,
  source_type    TEXT NOT NULL,                 -- android | esp32 | upload | webcam
  created_at_utc TEXT NOT NULL,
  last_seen_utc  TEXT,
  status         TEXT NOT NULL DEFAULT 'active'
);
CREATE INDEX IF NOT EXISTS idx_devices_last_seen ON devices(last_seen_utc DESC);

-- ============================================================
-- v8：Object / Observation / Track / Identity Candidate 分层
-- ============================================================
-- 旧 tracks/detections 保留为历史证据和兼容投影；v8 新链路只读写以下表。
-- 旧 Track 不会被自动视为已确认 Object。

CREATE TABLE IF NOT EXISTS objects (
  object_id          INTEGER PRIMARY KEY,
  object_uid         TEXT NOT NULL UNIQUE,       -- 对外稳定身份
  display_name       TEXT NOT NULL,
  category           TEXT,
  description        TEXT,
  status             TEXT NOT NULL DEFAULT 'ACTIVE',
                     -- ACTIVE | ARCHIVED | MERGED | UNCONFIRMED_LEGACY
  user_confirmed     INTEGER NOT NULL DEFAULT 1,
  cover_path         TEXT,
  first_observation_uid TEXT,
  last_observation_uid  TEXT,
  legacy_track_id    INTEGER UNIQUE,
  created_at_utc     TEXT NOT NULL,
  updated_at_utc     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_objects_status ON objects(status, updated_at_utc DESC);
CREATE INDEX IF NOT EXISTS idx_objects_legacy ON objects(legacy_track_id);

CREATE TABLE IF NOT EXISTS observations (
  id                 INTEGER PRIMARY KEY,
  observation_uid    TEXT NOT NULL UNIQUE,       -- 对外观察 ID
  capture_id         INTEGER NOT NULL REFERENCES captures(id) ON DELETE CASCADE,
  camera_id          INTEGER REFERENCES cameras(id),
  device_id          TEXT,
  observed_at_utc    TEXT,
  image_path         TEXT,                       -- 裁切/整图证据路径
  bbox_norm          TEXT NOT NULL,
  region_id          INTEGER REFERENCES regions(id) ON DELETE SET NULL,
  region_name        TEXT,
  category           TEXT NOT NULL,
  description        TEXT,
  appearance_json    TEXT,                       -- 可解释外观特征（不依赖 DINO）
  confidence         REAL NOT NULL DEFAULT 0,
  recognition_status TEXT NOT NULL DEFAULT 'recognized',
                     -- recognized | unknown | failed
  identity_status    TEXT NOT NULL DEFAULT 'unresolved',
                     -- unresolved | candidate | linked | confirmed | rejected | legacy_unverified
  object_uid         TEXT REFERENCES objects(object_uid) ON DELETE SET NULL,
  identification_status TEXT,                    -- matched | ambiguous | new | legacy_unverified
  uncertainty_reason TEXT,
  raw_vision_json    TEXT,
  prompt_version     TEXT,
  model_version      TEXT,
  legacy_detection_id INTEGER UNIQUE,
  created_at_utc     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_observations_capture ON observations(capture_id, id);
CREATE INDEX IF NOT EXISTS idx_observations_object ON observations(object_uid, observed_at_utc DESC);
CREATE INDEX IF NOT EXISTS idx_observations_status ON observations(identity_status, id DESC);
CREATE INDEX IF NOT EXISTS idx_observations_time ON observations(observed_at_utc DESC, id DESC);

CREATE TABLE IF NOT EXISTS identity_candidates (
  id                 INTEGER PRIMARY KEY,
  candidate_uid      TEXT NOT NULL UNIQUE,
  observation_uid    TEXT NOT NULL REFERENCES observations(observation_uid) ON DELETE CASCADE,
  object_uid         TEXT REFERENCES objects(object_uid) ON DELETE CASCADE,
  candidate_type     TEXT NOT NULL DEFAULT 'existing_object',
                     -- existing_object | reassign | new_object | legacy_object
  score              REAL NOT NULL DEFAULT 0,
  margin             REAL,
  reason             TEXT,
  evidence_json      TEXT,
  status             TEXT NOT NULL DEFAULT 'pending',
                     -- pending | accepted | rejected | superseded
  created_at_utc     TEXT NOT NULL,
  resolved_at_utc    TEXT,
  resolved_by        TEXT
);
CREATE INDEX IF NOT EXISTS idx_candidates_observation ON identity_candidates(observation_uid, status);
CREATE INDEX IF NOT EXISTS idx_candidates_object ON identity_candidates(object_uid, status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_candidates_unique
  ON identity_candidates(observation_uid, COALESCE(object_uid, ''), candidate_type, status)
  WHERE status = 'pending';

CREATE TABLE IF NOT EXISTS claims (
  id                 INTEGER PRIMARY KEY,
  claim_uid          TEXT NOT NULL UNIQUE,
  observation_uid    TEXT NOT NULL REFERENCES observations(observation_uid) ON DELETE CASCADE,
  object_uid         TEXT NOT NULL REFERENCES objects(object_uid) ON DELETE CASCADE,
  user_name          TEXT,
  status             TEXT NOT NULL DEFAULT 'active',   -- active | undone
  created_at_utc     TEXT NOT NULL,
  updated_at_utc     TEXT NOT NULL,
  undone_at_utc      TEXT
);
CREATE INDEX IF NOT EXISTS idx_claims_object ON claims(object_uid, status);

CREATE TABLE IF NOT EXISTS identity_events (
  id                 INTEGER PRIMARY KEY,
  event_uid          TEXT NOT NULL UNIQUE,
  event_type         TEXT NOT NULL,
  object_uid         TEXT,
  observation_uid    TEXT,
  from_object_uid    TEXT,
  to_object_uid      TEXT,
  actor              TEXT NOT NULL DEFAULT 'system',
  payload_json       TEXT,
  created_at_utc     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_identity_events_object ON identity_events(object_uid, id DESC);
CREATE INDEX IF NOT EXISTS idx_identity_events_obs ON identity_events(observation_uid, id DESC);

CREATE TABLE IF NOT EXISTS object_tracks (
  id                 INTEGER PRIMARY KEY,
  track_uid          TEXT NOT NULL UNIQUE,
  object_uid         TEXT NOT NULL REFERENCES objects(object_uid) ON DELETE CASCADE,
  camera_id          INTEGER REFERENCES cameras(id) ON DELETE SET NULL,
  started_at_utc     TEXT,
  ended_at_utc       TEXT,
  status             TEXT NOT NULL DEFAULT 'open',     -- open | closed
  legacy_track_id    INTEGER UNIQUE,
  created_at_utc     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_object_tracks_object ON object_tracks(object_uid, started_at_utc DESC);

CREATE TABLE IF NOT EXISTS observation_tracks (
  observation_uid    TEXT NOT NULL REFERENCES observations(observation_uid) ON DELETE CASCADE,
  track_uid          TEXT NOT NULL REFERENCES object_tracks(track_uid) ON DELETE CASCADE,
  linked_at_utc      TEXT NOT NULL,
  PRIMARY KEY (observation_uid, track_uid)
);

CREATE TABLE IF NOT EXISTS object_moves (
  id                 INTEGER PRIMARY KEY,
  object_uid         TEXT NOT NULL REFERENCES objects(object_uid) ON DELETE CASCADE,
  from_observation_uid TEXT REFERENCES observations(observation_uid) ON DELETE SET NULL,
  to_observation_uid   TEXT REFERENCES observations(observation_uid) ON DELETE SET NULL,
  from_region_name   TEXT,
  to_region_name     TEXT,
  moved_at_utc       TEXT NOT NULL,
  confidence         REAL,
  evidence_json      TEXT,
  created_at_utc     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_object_moves_object ON object_moves(object_uid, moved_at_utc DESC);

CREATE TABLE IF NOT EXISTS vision_results (
  id                 INTEGER PRIMARY KEY,
  vision_result_uid  TEXT NOT NULL UNIQUE,
  capture_id         INTEGER NOT NULL REFERENCES captures(id) ON DELETE CASCADE,
  provider           TEXT,
  model_id           TEXT,
  model_version      TEXT,
  prompt_version     TEXT,
  background_json    TEXT,
  detections_json    TEXT,
  raw_text           TEXT,
  status             TEXT NOT NULL DEFAULT 'ok',       -- ok | error | schema_invalid
  latency_ms         REAL,
  cost_cny           REAL,
  error              TEXT,
  created_at_utc     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_vision_results_capture ON vision_results(capture_id, id DESC);

CREATE TABLE IF NOT EXISTS vision_jobs (
  id                 INTEGER PRIMARY KEY,
  job_uid            TEXT NOT NULL UNIQUE,
  capture_id         INTEGER NOT NULL UNIQUE REFERENCES captures(id) ON DELETE CASCADE,
  status             TEXT NOT NULL DEFAULT 'queued',   -- queued | running | done | failed | skipped
  attempts           INTEGER NOT NULL DEFAULT 0,
  error              TEXT,
  skip_reason        TEXT,
  queued_at_utc      TEXT NOT NULL,
  started_at_utc     TEXT,
  finished_at_utc    TEXT,
  metrics_json       TEXT
);
CREATE INDEX IF NOT EXISTS idx_vision_jobs_status ON vision_jobs(status, id);

CREATE TABLE IF NOT EXISTS migration_runs (
  id                 INTEGER PRIMARY KEY,
  version            TEXT NOT NULL,
  status             TEXT NOT NULL,                     -- running | done | failed
  stats_json         TEXT,
  error              TEXT,
  started_at_utc     TEXT NOT NULL,
  finished_at_utc    TEXT
);

CREATE TABLE IF NOT EXISTS legacy_id_map (
  legacy_table       TEXT NOT NULL,
  legacy_id          INTEGER NOT NULL,
  new_uid            TEXT NOT NULL,
  migration_version  TEXT NOT NULL,
  created_at_utc     TEXT NOT NULL,
  PRIMARY KEY (legacy_table, legacy_id, migration_version)
);

-- 运行配置：v8 迁移只在新库/显式迁移时执行，不在测试 create_app 时自动写正式库。
CREATE TABLE IF NOT EXISTS architecture_meta (
  key                TEXT PRIMARY KEY,
  value              TEXT
);
-- 秩序卡：整理完成后记录一次"应当的摆放"，下次对照找出不在原位的物品。
CREATE TABLE IF NOT EXISTS order_cards (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  card_uid        TEXT NOT NULL UNIQUE,
  name            TEXT NOT NULL,
  capture_id      INTEGER REFERENCES captures(id),
  item_count      INTEGER NOT NULL DEFAULT 0,
  note            TEXT,
  created_at_utc  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS order_card_items (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  card_uid        TEXT NOT NULL REFERENCES order_cards(card_uid),
  object_uid      TEXT,
  display_name    TEXT NOT NULL,
  bbox_norm       TEXT,
  region_name     TEXT,
  created_at_utc  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_order_card_items_card ON order_card_items(card_uid);
-- 外观嵌入（视觉指纹）：用于"翻面/换角度还是同一件"的判断
CREATE TABLE IF NOT EXISTS observation_embeddings (
  observation_uid TEXT PRIMARY KEY REFERENCES observations(observation_uid) ON DELETE CASCADE,
  model_id        TEXT NOT NULL,
  dim             INTEGER NOT NULL,
  vector_json     TEXT NOT NULL,
  created_at_utc  TEXT NOT NULL
);