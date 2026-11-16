# 本地备份与恢复（物品档案 / 用户日志 / 位置记忆）

- 日期：2026-11-17
- 代码：`findy/backup.py`、`findy/api.py`（`POST /api/backup`、`GET /api/backup/list`）、`web/settings.html`、`web/static/app.js`
- 测试：`tests/test_backup.py`（5 项）+ 浏览器 42/42
- 设计原则：SQLite 在线备份；用户内容优先；恢复必须显式确认；默认不备份原始抓拍大图。

## 1. 备份内容

| 内容 | 是否备份 | 说明 |
|---|---|---|
| `data/findy.sqlite` | ✅ | 使用 SQLite backup API（运行中也可安全备份） |
| `data/user_logs/` | ✅ | 用户日志图片（用户内容，永不参与 FIFO） |
| `data/object_covers/` | ✅ | 用户登记物品的建档照片 |
| `data/memory_fifo/` | ✅（可 `--no-memory`） | 位置学习 ROI 副本；丢失可重建但可能影响历史样本 |
| `data/images/`、`data/crops/` | ❌ | 原始抓拍大图，避免备份无限膨胀；仍保留在本机 |
| API Key / 环境变量 | ❌ | 从不写入备份/清单 |

每个备份目录含 `manifest.json`（kind=`findy_local_backup_v1`、创建时间、DB sha256、包含目录文件数）。
默认保留最近 **5** 份（`--keep` 可调）；只清理本模块创建、带 manifest 的目录。

## 2. 使用

```powershell
# 创建（默认 data/findy.sqlite + data/）
python -m findy.backup create --label manual

# 列表 / 校验
python -m findy.backup list
python -m findy.backup verify data/backups/findy_backup_...

# 恢复（覆盖前自动创建 safety backup；必须显式 --yes）
python -m findy.backup restore data/backups/findy_backup_... --yes
```

网页：`/settings` → “本地备份” → “立即备份”；只创建，不提供 HTTP 恢复（避免误操作/未授权覆盖）。

## 3. 安全与边界

1. **恢复是覆盖操作**：先 `create(label="before_restore")` 安全备份，再用 SQLite backup API 写回目标库，避免旧 WAL/SHM 回放导致恢复失效；测试覆盖“删日志后恢复”。
2. **服务应停止后恢复**：CLI 不强制检查进程，但生产操作应先停服务；恢复后重启。
3. **校验**：恢复前检查 manifest、DB sha256、`PRAGMA integrity_check`；篡改/外来目录拒绝。
4. **无远端上传**：备份只写本地 `data/backups/`；不接云盘/对象存储。
5. **NOT VERIFIED**：长时间/大数据库恢复耗时、磁盘写满、备份期间并发写入压力未测；真机长期运行未验证。

## 4. 回滚

- 恢复失败：使用自动 `before_restore` 备份回滚；或手动复制备份目录中 `findy.sqlite` 与三个内容目录。
- 回滚不删除用户日志/建档照片；旧代码可读取这些目录（新增列可空）。
