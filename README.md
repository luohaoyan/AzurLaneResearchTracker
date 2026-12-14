# 碧蓝航线科研装备统计器

自动统计碧蓝航线科研装备数量和欧非值的桌面工具。

## 功能特点

- PySide6 桌面 GUI（9 页面 + 6 套阵营皮肤 + matplotlib 趋势图 + 日志抽屉 + 秘书舰）
- Wiki 装备爬虫（752 件装备 + 752 张图片 + S0 至 S9，自动同步至正式表）
- 装备库管理（增删改查 / 批量导入 / 图片映射 / 稀有度筛选 / 科研期筛选）
- 科研进度追踪（按期保存目标彩装数 + 开始时间 + 官方日期 PR1-PR9 + 金彩比 + 欧非评价）
- 历史趋势分析（matplotlib 折线图 / 金彩比趋势 / 装备碎片趋势 / 多装备叠加 / 悬停提示）
- 碎片等值自动计算（8 种装备类别，int 整数运算）
- 欧非值计算（按期汇总 + 期数范围均值 + 历史趋势，Decimal 精确 3 位小数）
- 用户数据按日管理 + 日期范围查询
- 特殊装备独立管理
- 公式可配置化（等值映射 + 欧非阈值，修改后持久化）
- CLI 命令行交互（交互菜单 + 子命令模式）
- CSV / Excel 数据导出（一键全套报告）
- 统一后台任务管理器（QThread + 单长任务锁 + 任务取消预留 + 独立任务抽屉）
- 爬虫同步安全（原子写入 + 旧行保留，防半成品覆盖正式表）
- v0.6.0 ADB / OCR 接口预留

## 当前版本：v0.5.2

## v0.5.2 — 稳定性与数据安全维护版

**测试：626 收集 / 625 通过 / 1 跳过（Windows 真实符号链接）**

### 首次建档与初始零库存
- GUI 首次启动需显式确认建档；初始库存为零，不再自动创建空目录绕过历史校验
- CLI 录入、分配新编号前必须先完成建档
- 新装时解压源码包，将独立种子包的 `data/` 合入全新的项目，保留种子包及清单。启动 `python -m ui.main_window` 确认首次建档。
- 已有用户先备份整个旧 `data/`。历史缺失时选“否”并恢复原档案。不要把种子包或源码包的 `data/` 覆盖到已有库。
- 旧 754 条库升级时，先在独立副本中将旧 `data/` 与新版代码配套，种子包在副本的同级目录 `seed/` 单独解压。关闭 GUI，在副本根目录用 Python 预览。

```python
from pathlib import Path
from core.data.seed_migration import migrate_legacy_seed
print(migrate_legacy_seed(Path.cwd(), Path("../seed")))
```

仅在 `preview` 通过且确认备份后，执行 `migrate_legacy_seed(Path.cwd(), Path("../seed"), apply=True)`。出现历史引用冲突时保留旧库并人工核对。`no_legacy` 表示没有目标旧行，无需此迁移。

### 数据安全
- 导出默认目录独占创建，避免同秒覆盖已有工作簿
- 单 CSV 清理需可验证的程序归属与内容摘要；私人同名文件保留
- 爬虫同步：公式缓存、身份保护、失败回滚与四表+图片一致性
- 种子包 756 文件（四表 752/752/10/3 + 752 张图片），通过显式迁移使用

### 其他修复
- 日志抽屉长文本换行与日志处理器生命周期
- 任务抽屉/GUI 刷新与手动录入修正
- 配置写入隔离：独立临时文件、替换前校验、失败保留旧配置
- 计算层：欧非单期单位与排名评价对齐

### 测试入口
- `python -m pytest --collect-only -q`（pytest.ini 按版本目录收集）
- 在独立副本用 `python -B -m pytest -q -rs --basetemp=bt`，设置 `QT_QPA_PLATFORM=offscreen`。Qt 混合测试曾超时，可将 GUI、迁移、手动记录和其他模块分进程复验，每组独立 basetemp。
- 完整验收含 5 项依赖历史离线夹具的测试，普通发行包缺少夹具时会跳过。根目录旧手工脚本和 `qa_tests/` 不计入默认回归。

### v0.6.0 范围（不在本维护版）
- 设计图识别、人工复核、按日期保存、装备库存对接
- ADB / OCR / 集成分支保持独立，不合并进本维护版

---

已完成基础设施层、数据层、计算层、CLI 入口、GUI 界面和 Wiki 装备爬虫，
10-J 共收集 626 项，625 通过，1 项因环境跳过。

新特性：Wiki统计学排名制欧非公式 + 测试体系版本化重组。

下一步：v0.6.0 ADB 自动化 + PaddleOCR 识别。

## 技术栈

| 类别 | 技术 |
|------|------|
| 语言 | Python 3.12 |
| 数据存储 | CSV（utf-8-sig） |
| 配置格式 | JSON |
| GUI | PySide6（LGPL）+ matplotlib |
| 爬虫 | requests + BeautifulSoup4 |
| 图像处理 | OpenCV + Pillow |
| OCR | PaddleOCR 3.x（v0.6.0） |
| CLI | argparse + prettytable |
| Excel 导出 | openpyxl |
| 测试 | pytest + unittest |
| 模拟器控制 | ADB（雷电优先，v0.6.0） |

## 项目架构

| 目录 | 模块 | 状态 | 说明 |
|------|------|------|------|
| core/utils/ | logger / path_manager / config_loader | ✅ | 日志 / 路径 / 配置 |
| core/data/ | rarity / equipment / research manager | ✅ | 稀有度 / 装备 / 科研期数 |
| core/data/ | special_equipment / equipment_updater | ✅ | 特殊装备 / 批量导入 |
| core/data/ | export_manager | ✅ | CSV / Excel 导出 |
| core/calculation/ | formula / user_data manager | ✅ | 公式配置 / 用户数据 |
| core/calculation/ | fragment / luck calculator | ✅ | 碎片等值 / 欧非值 |
| core/calculation/ | trend_analyzer / research_progress | ✅ | 趋势分析 / 科研进度 |
| core/cli/ | app | ✅ | CLI 交互菜单 + 子命令 |
| crawler/ | equipment / research / sync / integration | ✅ | Wiki 爬虫 + 同步器 |
| ui/ | main_window / theme / widgets / pages | ✅ | PySide6 桌面界面 |
| ui/ | automation_bridge / secretary_pack | ✅ | 自动化桥接 / 秘书舰 |
| core/state/ | runtime_state / task_manager | ✅ | 运行状态 / 任务管理 |
| core/automation/ | — | 📋 | ADB 模拟器控制 |
| core/recognition/ | — | 📋 | OpenCV + PaddleOCR |
| config/ | games / simulators / ui / crawler | ✅ | 全部配置文件 |
| data/ | CSV + user_records + exports + images | ✅ | 装备库 + 用户记录 + 导出 |
| pytest.ini | 626 项测试 | ✅ | 625 通过，1 跳过 |

## 快速开始

```bash
pip install -r requirements.txt

python -m ui.main_window          # 启动 GUI
python main.py                    # CLI 交互模式
python main.py status             # CLI 子命令
python main.py record             # 数据录入
python main.py export             # 数据导出
python -m core.data.crawler_update  # 更新装备库

python -m pytest -q -rs         # 运行全部测试
```

### 首次使用

用 `python -m ui.main_window` 启动图形界面。程序先检查 `data/user_records/`。首次使用时选择“是”创建本地档案，程序会在后台从碧蓝航线 Wiki 更新装备、图片和科研期。装备数和碎片数默认显示为 0，第一次录入后才生成日期记录。Wiki 只提供公共资料。

已有档案会沿用今天或最近一次有效记录。如果程序意外提示创建新档案，请选“否”，恢复原记录与配套装备库后重新启动。首次下载失败时可继续使用本地装备库，点击状态栏的“重试 Wiki 更新”或进入“用户数据”中的装备库点击“更新装备表”。CLI 录入前也可先通过图形界面完成建档。

发布包应排除整个 `data/user_records/`。仓库的 `.gitattributes` 为 `git archive` 设置了这一规则，直接复制工作目录或克隆仓库仍需检查是否带有个人记录。
