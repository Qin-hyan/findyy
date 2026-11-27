-- Findy Edge schema v9（R1 代码侧准备，**不会自动执行**）
--
-- 用途：为「变化事件」提供一等公民数据契约，替代“每帧一条 capture”的上传粒度。
-- 兼容性：
--   * 只新增表，不修改 v8 既有表（objects / observations / identity_candidates /
--     vision_results / captures 全部保持不变）；
--   * 与 R0 目标架构文档 docs/architecture/pi5_desktop_target_architecture.md
--     和 pi5_desktop_api_contract.md 的字段命名一致；
--   * 由 findy/edge/migrations.py::apply_edge_schema() 显式应用；
--     启动路径（create_app / init_schema）不会调用它。
--
-- 事件状态机（与架构文档一致）：
--   suspected -> confirming -> confirmed -> queued -> uploading -> uploaded
--                                  |           |          |
--                                  |           |          +-> failed（可重试，next_retry_at_utc）
--                                  |           +-> skipped（未授权/重复/降级）
--                                  +-> expired（关键帧保留期满仍未上传）
--   任意状态 -> archived（人工归档，不再处理）

CREATE TABLE IF NOT EXISTS change_events (
  id                  INTEGER PRIMARY KEY AUTOINCREMENT,
  event_uid           TEXT    NOT NULL UNIQUE,          -- evt-<UTCstamp>-<rand>
  camera_id           INTEGER NOT NULL REFERENCES cameras(id),
  event_type          TEXT    NOT NULL,                 -- object_added|object_removed|object_moved|
                                                        -- object_occluded|object_reappeared|mixed|
                                                        -- illumination|camera_moved|unknown
  state               TEXT    NOT NULL DEFAULT 'suspected',
  started_at_utc      TEXT    NOT NULL,                 -- 变化首次被观察到的时刻
  confirmed_at_utc    TEXT,                             -- 满足持续性/稳定性确认的时刻
  before_capture_id   INTEGER REFERENCES captures(id),  -- 变化前稳定参考帧（已打码）
  after_capture_id    INTEGER REFERENCES captures(id),  -- 变化后稳定帧（已打码）
  before_path         TEXT,                             -- 冗余路径：媒体轮转后仍可追溯
  after_path          TEXT,
  reference_frame_id  INTEGER REFERENCES reference_frames(id),
  regions_json        TEXT    NOT NULL DEFAULT '[]',    -- [{x,y,w,h,area,type,z}]
  scores_json         TEXT    NOT NULL DEFAULT '{}',    -- {region_strength,area,persistence,ssim,phash,...}
  confidence          REAL    NOT NULL DEFAULT 0.0 CHECK (confidence >= 0.0 AND confidence <= 1.0),
  trigger_reason      TEXT    NOT NULL DEFAULT '',      -- tile_z|ssim_local|persistence|revealed|...
  dedupe_key          TEXT    NOT NULL,                 -- sha256(camera+区域量化+类型+before_pHash)
  privacy_status      TEXT    NOT NULL DEFAULT 'unknown', -- passed|failed|unknown
  privacy_json        TEXT,
  upload_authorized   INTEGER NOT NULL DEFAULT 0 CHECK (upload_authorized IN (0,1)),
  processing_status   TEXT    NOT NULL DEFAULT 'pending', -- pending|queued|running|done|skipped|failed
  processing_error    TEXT,
  upload_attempts     INTEGER NOT NULL DEFAULT 0,
  next_retry_at_utc   TEXT,
  vision_job_id       INTEGER,
  vision_result_uid   TEXT,
  prompt_version      TEXT,                             -- 便于审计“双图 prompt”版本
  created_at_utc      TEXT    NOT NULL,
  updated_at_utc      TEXT    NOT NULL,
  archived_at_utc     TEXT,
  CHECK (state IN ('suspected','confirming','confirmed','queued','uploading','uploaded',
                   'skipped','failed','expired','archived')),
  CHECK (processing_status IN ('pending','queued','running','done','skipped','failed'))
);

-- 去重：同一物理变化只允许一个事件（跨重启仍有效）
CREATE UNIQUE INDEX IF NOT EXISTS idx_change_events_dedupe
  ON change_events(dedupe_key);
-- 上传队列扫描
CREATE INDEX IF NOT EXISTS idx_change_events_state
  ON change_events(state, id);
CREATE INDEX IF NOT EXISTS idx_change_events_processing
  ON change_events(processing_status, next_retry_at_utc);
-- 时间线查询
CREATE INDEX IF NOT EXISTS idx_change_events_time
  ON change_events(confirmed_at_utc DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_change_events_camera_time
  ON change_events(camera_id, started_at_utc DESC);

-- 参考帧元数据（每个相机一行；文件本体在 data/reference/<camera_id>/）
CREATE TABLE IF NOT EXISTS reference_frames (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  camera_id        INTEGER NOT NULL REFERENCES cameras(id),
  path             TEXT    NOT NULL,                    -- 已打码参考帧
  prev_path        TEXT,                                -- 上一版，便于回滚
  width            INTEGER,
  height           INTEGER,
  phash            TEXT,
  captured_at_utc  TEXT    NOT NULL,
  updated_reason   TEXT    NOT NULL,                    -- event|periodic|illumination|camera_moved|manual
  created_at_utc   TEXT    NOT NULL,
  UNIQUE (camera_id, captured_at_utc)
);
CREATE INDEX IF NOT EXISTS idx_reference_frames_camera
  ON reference_frames(camera_id, captured_at_utc DESC);