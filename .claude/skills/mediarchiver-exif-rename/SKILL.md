---
name: mediarchiver-exif-rename
description: 输入一个文件夹，根据媒体内嵌元数据生成 .rename/ 中的重命名 CSV 和元数据快照，使用自带 Python 执行器预览、执行和回退。默认仅预览；无有效日期不改名，四位编号遵循项目逻辑。
argument-hint: '"<文件夹路径>"'
---

# 根据 EXIF 生成重命名计划

## 范围与格式

```text
/mediarchiver-exif-rename "/Volumes/home/Camera Uploads/2025/001"
```

- 只处理文件夹直接子文件，忽略隐藏文件、目录、符号链接和不支持的文件。
- 计划和元数据快照统一放进 `.rename/`，使用 skill 自带执行器，不生成 Shell 包装脚本或另一套执行逻辑。默认仅预览；执行及回退须由用户明确要求，不修改产品代码、品牌规则或媒体内容。
- **没有有效内嵌日期、读取失败的文件保持原名。** 不用文件名、文件系统时间或 ICC profile 日期补日期。

```text
YYYYMMDD-HHMMSS_[设备]_[技术标签]_四位编号.原扩展名
```

日期必需；设备、标签缺失时直接省略，不显示 Unknown、空字段或多余分隔符。标签内部用 `-` 连接，扩展名保持大小写。

```text
20250117-191137_iPhone14Pro_LivePhoto_6660.HEIC
20250117-191137_iPhone14Pro_LivePhoto_6660.MOV
20250207-132035_Apple_0234.jpg
20250204-234629_0007.jpg
```

以上仅为格式示例，不代表待处理文件的真实元数据。

## 字段来源

- 日期只用 ExifTool 读取的 EXIF、XMP、IPTC、QuickTime 内嵌字段。照片优先 `SubSecDateTimeOriginal`、`DateTimeOriginal`，其次可信的 `DateCreated`、`CreateDate`、`CreationDate`；视频优先拍摄字段，如带时区的 QuickTime `CreationDate`。
- 校验完整年月日时分秒，拒绝零日期；无法解决的日期冲突直接跳过。保留字段原时间，不擅自转换时区，记录分组、原值、时区及来源文件；创建时间不能无依据称为拍摄时间。
- 设备用实际 Model 等型号字段，只有 Make 时可只显示品牌。技术标签如 `4K-25FPS-HEVC-10Bit`、HDR、Screenshot 必须有证据，不猜设备、位深或截图，不默认添加图片宽高。
- 四位编号先阅读 `mediarchiver/rename/original_id.py`，遵循 `fallback_original_id()`：stem 末尾匹配 `r"(\d{4})$"` 则直接取四位；否则对前最多 1 MiB 计算 SHA-256，取摘要前 8 字节大端整数，模 10000 并补零。失败则跳过，不用随机数或顺序号。
- 编号来源分别记录 `filename:trailing_digits`、`content_hash:full_or_first_1m`。编号采样 hash 不能代替完整文件 SHA-256；目标碰撞不改号，记录冲突。
- Live Photo 依据一致非空的 ContentIdentifier、类型与一对一关系确认；任一成员缺日期或读取失败就整组跳过。有效配对共用图片编号、目标 stem 和明确的拍摄日期，日期无法统一则跳过。
- sidecar 仅在关系确认时跟随主文件改名，不要求其自身有日期，不修改其内容。同组必须使用相同目标 stem。
- 已正确命名的文件不重复加前缀，无法安全判断时跳过。

## 生成 CSV

1. 重新扫描目录，按下述缓存规则复用 `.rename/metadata.json`，只对新增、变化或缓存无效的文件重新读取分组元数据；辅助代码从可信工作目录运行，Python 使用 `-I`，路径按数据处理，不做 shell 插值或 eval。
2. 在 `.rename/` 内生成 `rename-map.csv`（UTF-8，可带 BOM），扫描范围内每个文件都有状态；日期不明等问题项标为 skipped，不静默丢弃。
3. 对 ready 项计算完整 SHA-256，检查源重复、目标重名、已有目标、大小写及 Unicode 冲突、扩展名变化和目录越界；有冲突则整组标为 conflict。
4. 生成前确认 `.rename` 是实际目录，拒绝同名文件或符号链接。CSV、状态和日志按批次保留，已有同名产物时加批次后缀，不覆盖；`metadata.json` 是共享缓存，校验后增量更新，不为每个批次重复复制。

```text
媒体目录/
├── 照片、视频……
└── .rename/
    ├── rename-map.csv
    ├── metadata.json
    ├── rename-map.state.json       # execute 时生成
    ├── rename-map.operations.jsonl # execute 时生成
    └── rename.lock                # 执行/回退锁
```

### 元数据缓存

- `metadata.json` 保留分组元数据、相对路径、文件大小、`mtime_ns`、已计算的完整 SHA-256，以及缓存格式版本和读取选项。缺少校验信息的元数据快照不能直接作为缓存。
- 路径、大小、修改时间及读取选项一致时可以复用；若已计算的完整 SHA-256 不同，必须重新读取。失败记录下次重试，删除文件不参与计划；改名后仅可按已验证的执行记录关联缓存，不凭同 stem 猜测。
- 缓存损坏、版本不兼容或无法确认有效性时重新读取。更新前检查缓存，写入临时文件后原子替换，保留有效数据；读取期间文件发生变化则停止。
- 缓存只减少元数据工具调用，不替代执行前的完整 SHA-256 校验，也不作为回退依据。执行器只依赖 CSV、冻结状态和日志。

### CSV 约定

使用 [templates/rename-map.csv](templates/rename-map.csv) 的中文列名。模板包含 Live Photo 配对、无日期跳过、已命名及目标冲突示例；生成时替换所有示例行和 SHA-256 占位符，不能直接执行模板。

- 必须包含 `状态`、`原文件名`、`新文件名`、`完整SHA256`、`分组`。`原因`、`日期来源`、`编号来源` 建议保留；来源可用字段名或 JSON 文本，优先用 `csv.DictWriter` 正确转义。
- 状态仅为 `ready`、`skipped`、`unchanged`、`conflict`；执行器只处理 ready。
- 源/目标必须是目录内的单个非隐藏文件名，不能是绝对路径或含目录分隔符。非 ready 项可留空新文件名和摘要，原因应明确。
- 每行必须显式填写非空分组，同组不能混合 ready 与不可执行状态。配对文件每行使用自身完整 SHA-256，共用分组、目标 stem 与从图片计算的四位编号。
- 用户可以在首次 execute 前检查、编辑 CSV 的目标名和状态，再预览。执行器只使用 CSV 映射，不重新读取 EXIF 或计算名称；缺日期不改名由计划生成阶段保证。

## 使用自带执行器

`scripts/rename_from_csv.py` 只依赖 Python 标准库，支持 macOS/Linux。检查目标占用后使用 `os.rename()` 在同目录改名，不复制媒体、不设置媒体权限、ACL、扩展属性或时间戳，无需额外的媒体副本空间。

权限要求：能读取媒体文件和列出媒体目录，具备媒体目录及共享盘 ACL 所要求的改名权限，并能在 `.rename/` 中创建、写入状态、日志和锁文件。通常不需要写入媒体内容，但只读挂载、共享盘 ACL、文件锁或系统隐私限制仍可能阻止改名。权限不足时停止并报告，不自动使用 `sudo`、`chmod` 或 `chown`。

```bash
python3 -I "/skill绝对路径/scripts/rename_from_csv.py" "/媒体目录"                 # 默认预览
python3 -I "/skill绝对路径/scripts/rename_from_csv.py" "/媒体目录" execute         # 执行
python3 -I "/skill绝对路径/scripts/rename_from_csv.py" "/媒体目录" rollback        # 回退
python3 -I "/skill绝对路径/scripts/rename_from_csv.py" "/媒体目录" --csv ".rename/批次.csv" # 指定 CSV
```

计划文件仅接受 `.rename/<批次名>.csv`，默认 `.rename/rename-map.csv`；CSV 中的媒体文件名始终相对媒体目录，而非 `.rename/`。交付命令使用执行器、媒体目录绝对路径，非默认批次显式带上 `--csv`。

执行器的安全边界：

- 预览不写状态或操作日志。执行前全量验证 CSV、源文件完整 SHA-256 和目标占用；每次改名前再次检查目标，改名后校验内容、大小及修改时间。已发现的目标冲突直接拒绝。
- **普通 `os.rename()` 不提供原子不覆盖保证。** 检查与改名之间，若其他程序或共享盘用户创建同名目标，仍可能被覆盖。执行及回退期间必须避免其他工具或用户并发写入这些源/目标路径；目录锁只协调使用同一锁的执行器，不能约束外部程序。
- 状态、日志名称按 CSV stem 派生，冻结 CSV 摘要、映射及文件指纹，逐步记录操作。所有批次共享 `.rename/rename.lock`。不要删除或修改状态文件和日志。
- 开始执行后修改计划需使用新 CSV 名。未列入映射的文件不操作。
- 同组失败尝试恢复该组；部分批次执行可依据日志回退，重复执行/回退安全跳过或拒绝。两端同时存在、文件变化或状态不明时停止，不自动删除媒体文件。
- rollback 使用冻结状态和实际日志，不依赖后来修改的 CSV。

## 验证与交付

- 用自带执行器只读预览 CSV；源文件缺失或变化时停止，不重用旧映射。
- 行为测试仅使用临时自建文件，不对真实素材执行或回退。元数据可能含 GPS 等隐私，不上传外部服务。
- 汇报 ready/跳过/冲突数量、命名示例、产物路径及预览/执行/回退命令。默认流程明确“尚未重命名任何素材”后停止；用户明确要求执行或回退时，按实际结果汇报。
