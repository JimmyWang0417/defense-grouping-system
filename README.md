# 答辩分组系统

面向学校教务工作的师生答辩分组系统，支持导师回避、课表冲突、请假特例、教师组规则、标准时段与教室安排、人工调整、教师调时申请、教务审批、方案发布和审计追踪。

项目采用 Flet 多平台客户端、FastAPI 后端、SQLAlchemy 数据访问层和 OR-Tools CP-SAT 求解器。本机模式使用 SQLite，服务器模式可迁移到 PostgreSQL。

## 怎样修改已经录好的内容

教务可以直接在网页改一条，也可以把现有记录下载到 Excel，改好后传回来。先看要改的是谁的资料，还是哪一组的安排。

| 要改的内容 | 在网页里改 | 在 Excel 里改 |
| --- | --- | --- |
| 学生、教师、教室 | 「基础数据」点对应行，再点「保存修改」 | 「数据导入」选类型和院系，点「下载已有数据」 |
| 课程占用、请假、教室开放时间 | 「可用性管理」点对应行 | 「数据导入」下载课程、请假或教室数据。已有开放时间在教室文件的另一张表里 |
| 活动的标准时段 | 「答辩活动」→「维护当前活动」→「标准时段」→「编辑」 | 「数据导入」选「答辩时段」，下载已有数据 |
| 已经发给师生的时间、教室或分组 | 「方案管理」找到目标组，点「调整时间」 | 「方案管理」选当前已发布版，点「导出 Excel」，修改后点「上传修改版」 |

[修改基础资料](docs/wiki/数据准备与导入.md)时，预检后还要点「确认导入」。[修改已发布方案](docs/wiki/活动排组与发布.md)时，先另存为草稿，重新校验并发布后才对师生生效。长页面可以拖动右侧滚动条，或点顶部「跳到页尾」。弹窗打开时，在弹窗内滚动。

## 项目文档

- [技术报告](docs/technical-report.md)
- [本地开发](docs/operations/local-development.md)
- [桌面与 Web 打包](docs/operations/desktop-packaging.md)
- [PostgreSQL 服务器迁移](docs/operations/server-migration.md)
- [备份与恢复](docs/operations/backup-recovery.md)
- [登录状态如何保存](docs/operations/login-session.md)
- [PR 规则与自动发布](docs/operations/repository-governance.md)
- [完整中文使用手册与 Wiki 源文件](docs/wiki/Home.md)

## 现场演示（版本 2）

使用 Python 3.12–3.14 和 uv。从本目录执行以下命令，首次安装依赖需要联网。已解压演示包的同学也可以直接在包的根目录运行 `python 启动演示.py`。

```bash
uv sync --locked
PYTHONPATH=src .venv/bin/python scripts/demo.py
```

打开 [第 2 版演示](http://127.0.0.1:18501)。首次运行时，程序会建立独立的 SQLite 数据库，用虚构账号完成申请、驳回、再申请、批准、教务微调、发布和教师确认。教务打开「方案管理」，应看到 12 月 21 日第 1 组在科学馆 102，时间为 10:15–12:15。

若要自己走一遍调时流程，另开终端，在同一目录启动[第 1 版彩排](http://127.0.0.1:18505)。

```bash
DEFENSE_DEMO_INSTANCE=rehearsal01 DEFENSE_WEB_PORT=18505 DEFENSE_API_PORT=18769 PYTHONPATH=src .venv/bin/python scripts/demo.py
```

| 用途 | 登录名 | 怎样使用 |
| --- | --- | --- |
| 院系教务 | `ssad-academic` | 普通窗口。审批调时，改时间，校验并发布 |
| 白老师 | `ssad-teacher` | 隐私窗口。提出调时申请，刷新后确认安排 |
| 有例外审批权的教务 | `ssad-approver` | 审核由他人提交的例外申请 |
| 系统管理员 | `ssad-admin` | 查看账号、权限与审计 |

密码由本机随机生成。第 2 版看 `.runtime/demo/演示账号.txt`，第 1 版看 `.runtime/rehearsal01/演示账号.txt`。两个窗口使用相同的演示端口，关闭密码文件后再投屏。学生按学号在教务导出的工作簿中查找安排。

按 Ctrl+C 停止。再次启动仍保留原有数据。若要再从头演练，请将实例名换成 `rehearsal02` 等新名字。只有新实例才按 `DEFENSE_DEMO_VERSION=1` 或 `2` 初始化。未指定时，`demo` 从第 2 版开始，其余实例从第 1 版开始。请勿把含本机密码和数据库的 `.runtime` 目录发给别人。

- [从交大目录选教室、设置冬夏作息、修改名册和资源](docs/wiki/数据准备与导入.md)
- [教师申请调时、教务直接调整和 Excel 回传](docs/wiki/活动排组与发布.md)
- [升级原有数据库和核对数字编号](docs/operations/backup-recovery.md)

## 当前状态

- [x] 建立项目依赖、API 启动骨架与质量门禁
- [x] 完成首版本机实现
- [x] 完成院系级性能验收（500 学生、50 教师、20 组）
- [x] 完成基础数据、导入、活动、排组、方案、审批、教师安排、审计与系统管理界面
- [x] Web 刷新或重新打开后恢复登录，桌面端使用系统密钥环保存登录状态
- [x] 配置 PR Gate、默认分支 ruleset 与 GitHub Release 自动化

教师从「我的安排」选中已发布的答辩组，提交期望时段和原因。所属院系的教务在「调时审批」处理申请，批准后打开关联草稿，调整时段并校验发布。教师刷新后可看到新安排及审批结果。

## 开发环境

需要 Python 3.12–3.14 和 [uv](https://docs.astral.sh/uv/)。安装锁定依赖、初始化数据库并启动：

```bash
uv sync --locked
uv run alembic upgrade head
uv run defense-grouping init-admin --username admin
uv run python scripts/dev.py
```

`scripts/dev.py` 会为本地开发生成权限受限的 `.runtime/local.env`。生产或分别启动服务时，
复制 `.env.example` 为 `.env` 并替换随机密钥：

```bash
uv run uvicorn defense_grouping.api.main:create_app --factory --port 8765
```

健康检查位于 `http://127.0.0.1:8765/api/v1/health`。完整门禁：

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy src
uv run pytest -q
uv run alembic check
uv run flet build web --yes
```
