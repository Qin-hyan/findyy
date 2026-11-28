# 历史未打码照片盘点与备份报告（R0）

> 生成时间：2026-11-27 20:10（Asia/Shanghai）
> 范围：`D:\Findyy\data\originals\`（旧链路 `privacy.store_original=true` 时期保存的**未打码原始帧**）
> 方式：**只读**扫描 + SHA-256 计算 + 只读 SQLite 查询；备份使用 robocopy 复制（不移动、不删除、不重编码原文件）
> 结论状态：**备份已完成并通过逐文件 SHA-256 校验；隔离（移动/加密/删除）未执行，等待用户决策 —— `BLOCKED / AWAITING USER INPUT`**

---

## 1. 盘点结果

| 项目 | 数值 | 方法/来源 |
|---|---|---|
| 文件数 | **5,944** | `os.walk(data/originals)` |
| 总字节数 | **535,900,904 B（511.07 MiB）** | `os.stat` 求和 |
| 文件格式 | **全部 `.jpg`**（5,944/5,944） | 扩展名统计；PIL 全部可解码 |
| 目录分布 | `2026/11/22` = **5,094**；`2026/11/23` = **850** | 按 `YYYY/MM/DD` 路径统计 |
| 单文件大小 | 最小 29,561 B；中位 89,242 B；最大 124,078 B | 排序统计 |
| 空文件 / 损坏文件 | **0 / 0** | `PIL.Image.verify()` 全部通过 |
| 重复文件（SHA-256 相同） | **0 组**（5,944 个唯一哈希） | 全量 SHA-256 分组 |
| 文件权限 | 5,944 个均可读写（非只读） | `os.stat` 权限位 |
| 目录结构 | `data/originals/YYYY/MM/DD/<UTC时间戳>_<sha8>.jpg` | 命名规则与 `findy/continuous.py:125` 一致 |

> 说明：这批文件产生于 **2026-11-22T15:58:10Z → 2026-11-23T01:11:35Z**（约 9 小时窗口），是旧链路在 `privacy.store_original=true` 且 `retain_original=false` 组合下写出的"处理前原图"。`findy/continuous.py:126-127` 决定是否落盘；v8 链路（`findy/refactor/capture.py:76-84`）仅在 `retain_original=true` 时落盘，默认 false。

## 2. 与数据库的引用关系

只读查询 `data/findy.sqlite`（`mode=ro`）：

| 项目 | 数值 |
|---|---|
| `captures.original_path` 非空行数 | **5,934**（唯一值 5,934，即一对一） |
| 引用文件实际存在 | **5,934 / 5,934 = 100%**（无断链） |
| 未被数据库引用的文件 | **10**（疑似清理脚本删除 DB 行后遗留的孤儿文件） |
| 数据库中引用但文件缺失 | **0** |
| 引用行的时间范围 | 2026-11-22T15:58:10Z → 2026-11-23T01:11:35Z |
| 引用行的 `source_kind` | 全部 `esp32`（5,934） |
| 引用行的 `privacy_status` | 全部 `passed`（5,934）—— 注意：这是**处理结果**的状态，不代表原图本身已打码 |
| 引用行的 `processing_status` | `skipped` 3,865 / `failed` 1,965 / `done` 104 |

其他表检查：全库 43 表中只有 `captures.original_path` 一个列名包含 `original`；`detections.crop_path`、`observations.image_path`、`objects.cover_path` 指向的是**已打码**的 crops/images，不指向本目录。

**路径形态**：数据库里存的是**相对路径 + Windows 反斜杠**（例如 `data\originals\2026\11\23\20261123T011135Z_6e38ce2e.jpg`），不含盘符。因此：

- ✅ 不存在"绝对路径绑定 D 盘"的问题（迁移到 Pi 只需把 `\` 换成 `/`）；
- ⚠️ 但**移动或重命名文件会使 5,934 条 `captures.original_path` 立即断链**（当前断链数为 0，任何移动都会打破它）。

## 3. 访问与上传入口审计（只读代码检查）

| 入口 | 是否可能触达这批原图 | 证据 |
|---|---|---|
| 云端 VLM 上传 | **不会** | 上传走 `findy/refactor/vision.py:96-221`，输入来自 `V8CaptureEngine.prepare_for_vision()` 读取 `capture["file_path"]` / `enhanced_path`（`findy/refactor/capture.py:215-293`），不读 `original_path` |
| Edge/Web API 图片端点 | **不会** | `/api/v2/captures/{id}/image` 只服务 `file_path`/`enhanced_path`（`findy/refactor/api.py:243-260`）；`/api/history/items/{id}/image?kind=original` 服务的是 history_lab 的 `source_path`（`findy/api.py:1239-1259`），不是 `data/originals` |
| Cloud 同步 | **不会** | `findy/cloud_sync.py` 只同步类别/位置/时间等元数据；默认 `cloud.enabled=false` |
| 本地文件系统 | **可读** | 当前无 ACL 隔离、无加密；任何能读仓库目录的本机进程都可访问 |
| 未来新增原图 | **可能** | `POST /api/capture?retain_original=true`（`findy/api.py:83,93`）、上传入口 `retain_original` 表单（`findy/api.py:110,131`）；旧链路 `privacy.store_original=true`（`findy/config.py:143`，默认 true）会继续写 `data/originals` |

**结论**：这批历史原图当前**不会**被自动上传或通过 API 对外提供；主要风险是**本地明文可读** + **未来配置下继续产生新原图** + **迁移时被误拷贝/误提交**。Git 侧已通过 `.gitignore`（`/data/` 早已忽略）确保不会入库。

## 4. 备份执行情况（已完成并校验）

| 项目 | 内容 |
|---|---|
| 备份时间 | 2026-11-27 20:06（Asia/Shanghai） |
| 来源 | `D:\Findyy\data\originals\` |
| 目标 | `D:\Findy_R0_protection\20261127T1935\privacy_originals\`（**仓库外**，不上云） |
| 方式 | `robocopy /E /COPY:DAT /DCOPY:DAT`（保留相对目录结构与文件时间戳；**复制，不移动，不重编码**） |
| 文件数 | 来源 **5,944** → 备份 **5,944**（robocopy：Files 5944/5944，FAILED 0） |
| 字节数 | 来源 **535,900,904** → 备份 **535,900,904**（robocopy：Bytes 511.07 m / 511.07 m，FAILED 0） |
| SHA-256 校验 | 对 5,944 个文件逐一计算来源与备份的 SHA-256 并比对：**5,944 PASS / 0 FAIL / 0 MISSING** |
| 校验清单 | `docs/privacy/historical_media_backup_manifest.csv`（5,944 行，列：`rel_path,size_bytes,sha256,mtime_utc,db_reference_count,backup_rel_path,backup_verified`）；同文件副本存于备份目录 `manifests/` |
| 当前归置 | **原文件保持原位**（未移动、未改名、未改权限、未删除） |

> 备份完整性判定：**PASS**（数量、字节数、逐文件 SHA-256 三项全部一致）。若任一不一致本报告会标记为 FAIL 并停止，本次不存在该情况。

## 5. 隔离方案（设计，未执行）

用户已授权"隔离、盘点、备份"，但**未授权删除、移动、重编码或上传**。由于移动文件会立即造成 5,934 条数据库引用断链，且会改变用户既有数据目录结构，本轮**不执行破坏性隔离**，仅提供三个可选方案供确认：

### 方案 A（推荐，零断链）：文件系统只读封存 + 应用层不再产生新原图

| 步骤 | 内容 | 影响 | 回滚 |
|---|---|---|---|
| A1 | 把 `data/originals` 目录 ACL 改为：当前用户**只读**（移除写权限），SYSTEM/Administrators 保留 | 不影响读取与 DB 引用；阻止误写 | 恢复继承权限 |
| A2 | 配置固化 `privacy.retain_original=false`、`privacy.store_original=false`（两份 yaml 都改），并在 v8 入口校验 | 不再产生新原图 | 改回 |
| A3 | 迁移到 Pi 时**不复制** `data/originals`（或复制到加密离线介质） | 无 | 重新复制 |

- 优点：零断链、零数据改动、可回滚；缺点：文件仍在本机明文可读。

### 方案 B（断链可控）：移动到隔离目录 + 数据库映射

| 步骤 | 内容 | 影响 |
|---|---|---|
| B1 | 移动到 `data/quarantine/originals_unredacted/`（保持 `YYYY/MM/DD` 结构） | 5,934 条 `original_path` 需一次性更新为新前缀 |
| B2 | 在同一事务内 `UPDATE captures SET original_path = replace(original_path,'data\originals','data\quarantine\originals_unredacted')` | 需数据库写权限与备份；本轮未授权执行 |
| B3 | 校验：行数不变、断链数回到 0、原文件数与字节数不变 | — |

- 优点：集中管理；缺点：**必须改数据库**，属于迁移动作，需要单独授权与回滚预案。

### 方案 C（合规最强，延迟）：加密归档后删除在线副本

- 用归档工具打包并加密（AES），存离线介质，验证哈希后删除在线目录，同时把 `captures.original_path` 置空或写入"已归档"标记。
- 缺点：**不可逆、改变用户数据**；必须用户书面确认后才可执行。

**当前状态（2026-11-27 20:42 更新）：用户已选择方案 A 并授权执行；封存与校验已完成，见 §8。**

## 6. 未验证与待确认

| 项 | 状态 |
|---|---|
| 这批原图是否包含人脸/屏幕等敏感内容 | `NOT VERIFIED`（本轮未做内容识别，也未查看图像；出于隐私最小化，不做人工抽检） |
| 是否存在磁盘/云备份之外的第三份副本 | `AWAITING USER INPUT` |
| 是否允许方案 B/C 的数据库改动 | `AWAITING USER INPUT` |
| 加密归档的密钥保管方式 | `AWAITING USER INPUT` |
| 迁移到 Pi 时是否随迁该目录 | `AWAITING USER INPUT`（建议：不随迁） |

## 7. 本报告（初始盘点部分）的边界声明

> 本节描述的是 §1–§5 **初始盘点阶段**的操作边界；方案 A 的权限变更记录在 §8，两者不冲突。

- 初始盘点阶段：未删除、未移动、未改名、未改权限、未重编码任何原图；
- 未上传任何原图到云端或第三方；
- 未将任何原图加入 Git；
- 备份只写到仓库外的本机目录（`D:\Findy_R0_protection\...`）；
- 盘点为只读操作，唯一写入是备份副本、SHA-256 清单与本报告。

## 8. 方案 A 执行记录（2026-11-27 20:42，用户已授权）

用户选择 **方案 A：只读封存，不移动文件**。执行内容与验证结果：

| 步骤 | 操作 | 结果 |
|---|---|---|
| A0 封存前校验 | 对 5,944 个文件重新计算 SHA-256，与 R0 备份清单逐条比对 | **5,944/5,944 一致，0 mismatch，535,900,904 B 不变** |
| A1 记录原始 ACL | `(Get-Acl data\originals).Sddl` 存档 | 已记录，用于回滚核对 |
| A2 应用只读封存 | `icacls data\originals /deny "<用户>:(WD,AD,DE,DC)" /T` | 成功，**5,949 个对象**（5,944 文件 + 5 目录），失败 0 |
| A3 权限探测 | 对真实样本文件做**不写入内容**的打开探测（`r+b` / `ab` / 新建） | 写入 **BLOCKED**、追加 **BLOCKED**、新建 **BLOCKED**；读取 **OK**（106,013 B 正常读出） |
| A4 封存后校验 | 再次全量 SHA-256 + 文件数/字节数 | **5,944 / 535,900,904 B / 0 mismatch**（内容未被改动） |
| A5 业务引用校验 | 只读查询 `captures.original_path` 5,934 条并逐条 `exists()` | **5,934/5,934 命中，0 断链**（数据库未改动） |
| A6 标记文件 | `data/protected_media/originals_unredacted.marker.json`（忽略目录） | 已写入；副本 `docs/privacy/originals_protection_record.json` 入库留存 |
| A7 运行期守卫 | `findy/privacy_guard.py`：`assert_not_uploadable()` 命中受保护目录即抛 `ProtectedMediaError`；已接入 `V8CaptureEngine.prepare_for_vision()` | 单测覆盖（v8 路径返回 `stage=privacy_guard`） |
| A8 上传入口审计 | 检查 VLM / API / cloud 三条外发路径 | VLM 只读 `file_path`/`enhanced_path`；图片端点不服务该目录；cloud 只同步元数据 → **原图不会进入上传队列** |
| A9 服务影响 | 只读健康检查 `GET /api/v2/health` | `ok:true`、`architecture:v8`；运行中的 v8 服务不受影响 |

**回滚方式（已记录在 Marker 中，并在临时夹具上验证过）**：

```powershell
icacls "D:\Findyy\data\originals" /remove:d "<本机用户>" /T
```

## 9. 保护措施的真实边界（不得夸大）

| 措施 | 已实现 | 说明 |
|---|---|---|
| 仓库外备份 + 逐文件 SHA-256 | ✅ | 5,944 文件全部校验通过 |
| 只读封存（ACL DENY 写/追加/删除/建子项） | ✅ | 当前用户对本机这批文件不可写、不可删；**Administrators / SYSTEM 仍可改**（本机管理员权限可绕过） |
| 运行期上传守卫 | ✅ | 只覆盖 v8 的 `prepare_for_vision` 路径；未来新增外发路径需同样接入 |
| **加密** | ❌ **未加密** | 文件仍是明文 JPEG；能读文件内容即可看到画面。方案 C 未执行，需用户另行授权 |
| 磁盘级保护（BitLocker/文件系统加密） | ❌ | 未启用，是否启用需用户决定 |
| 新原图产生的阻断 | ⚠️ 部分 | ACL 会让 `retain_original=true` / 旧链路 `store_original=true` 写盘失败（**按设计失败**）；配置项本身未改（避免影响业务） |

**结论**：当前保护 = **备份 + 只读封存 + 运行期上传守卫**；**不等于加密**，也不防本机管理员。
如需更强保护，请选择方案 C（加密归档）或启用磁盘加密，并单独授权。

## 10. 关于"加密 / BitLocker"的说明（用户已明确：不启用 BitLocker）

上一轮报告里"可选加强"那条提到加密，容易误解，这里用大白话重说一遍。

### 10.1 现在这三个措施分别挡住什么

| 措施 | 挡住什么 | 挡不住什么 |
|---|---|---|
| **仓库外备份 + SHA-256** | 误删、磁盘坏、误覆盖（有副本可恢复） | 不防"有人看到" |
| **只读封存（ACL 拒绝写/删）** | Findy 自己或你的手滑误写、误删这批文件 | 不防"有人读"；不防管理员 |
| **运行期上传守卫** | 代码把原图误送进云端识别队列 | 不防你自己手动复制上传 |

**关键点**：这三个都在防"事故"，**没有防"偷看"**。文件本身还是普通 JPEG，双击就能看图。

### 10.2 "加密"指什么，代价是什么

加密 = 把文件变成没有密码就打不开的一坨乱码。代价是：
- 任何程序（包括 Findy 自己）要用这批图，都得先解密 → 现在"历史记录能读"这条就断了；
- 密码丢了 = 数据永久报废（不可逆）；
- 每次读写都要解密/加密，速度变慢。

因为这批原图**当前没有任何业务在读取**（只有 `captures.original_path` 一条记录），加密的实际收益是"万一电脑丢了/被别人拿到硬盘，看不到画面"。

### 10.3 BitLocker 是什么，为什么不用它

BitLocker 是 Windows 自带的**整盘加密**：整块硬盘加密，开机用你的账户登录就自动解锁，对程序透明。优点是不用改任何业务；缺点是：
- 换主板/重装系统/密钥丢失 → **整盘数据全废**（包括 Findy 数据库、你的其他文件）；
- 需要 TPM 或保存恢复密钥；
- 企业/学校策略可能禁用（你这台就是被策略限制的）。

你已明确 **不启用 BitLocker**，本轮不再提，也不会去动它。

### 10.4 不加密、也不动 BitLocker 的情况下，还剩什么手段

| 手段 | 效果 | 代价 | 是否需要你做 |
|---|---|---|---|
| **保持现状（推荐）** | 只防事故；文件明文可读 | 无 | 不需要 |
| 7z AES-256 加密归档（不删原件） | 防"拿到硬盘翻文件"；但原件仍明文，除非删原件 | 需要你保管密码 | 要你给密码策略 |
| 挪到 U 盘/移动硬盘离线保存 | 主机关机时就"物理不在场" | 要插拔 | 需要你操作 |
| 只在使用时插、平时拔掉 | 同上 | 同上 | 需要你操作 |
| 物理锁：机箱/抽屉上锁 | 防别人碰这台机器 | 无软件风险 | 需要你买锁 |

**当前选择：保持现状（用户 2026-11-28 确认）**：不加密、不启用 BitLocker、不动原件；
依赖"备份 + 只读封存 + 上传守卫 + 本机不出借"这一组合。等 R5 数据迁移时再一起决定是否随迁/加密。