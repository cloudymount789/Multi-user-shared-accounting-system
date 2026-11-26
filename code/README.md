# 共享账本（多人共享记账系统）

实验三交付：把实验二的 UML 设计实现为可运行的桌面应用。亮色主题、蓝色主色，PySide6 界面，SQLite 单文件存储。

## 功能

- 个人账本与共享账本，账本切换与数据隔离
- 邀请加入、账主 / 管理员 / 普通成员三类角色、账主转让、退出检查
- 收支录入、均分与自定义分摊、尾分按成员顺序分配
- 共享记录待审核，通过 / 驳回 / 撤回 / 修改重提
- 已生效记录的更正与作废，保留版本历史
- 关联原支出的部分退款，按剩余份额比例分配
- 成员净额结算、转账建议、锁定快照、还款登记与收款确认
- 组合条件查询、个人消费与分类统计、成员往来统计
- 月度与活动预算，80% / 100% 阈值提醒去重
- 关键操作日志与查询、CSV 导出、数据库备份脚本

## 环境

- Python 3.14（3.12 及以上）
- PySide6 6.12（唯一运行期第三方依赖）
- SQLite 由标准库 `sqlite3` 提供

## 安装

```powershell
cd code
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip
.\.venv\Scripts\python.exe -m pip install -e .
```

国内网络可用镜像：

```powershell
.\.venv\Scripts\python.exe -m pip install -e . --index-url https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn
```

## 运行

```powershell
.\.venv\Scripts\python.exe -m ledger seed    # 写入演示数据（可重复执行）
.\.venv\Scripts\python.exe -m ledger         # 启动桌面界面
```

命令行验证（无界面）：

```powershell
.\.venv\Scripts\python.exe -m ledger demo
```

演示账号：`13800000001` / `13800000002` / `13800000003`，密码均为 `Passw0rd!`，分别对应甲、乙、丙。

数据库默认在 `data/ledger.db`，可用环境变量 `LEDGER_DB` 指定其他路径。

## 测试与质量

```powershell
$env:PYTHONPATH="src"
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pytest --cov=ledger --cov-report=term-missing
.\.venv\Scripts\python.exe -m pylint src/ledger --rcfile=.pylintrc
```

离屏界面冒烟：

```powershell
$env:QT_QPA_PLATFORM="offscreen"
$env:QT_QPA_FONTDIR="C:\Windows\Fonts"
.\.venv\Scripts\python.exe -m pytest tests/test_ui_smoke.py -q
```

## 构建

```powershell
.\.venv\Scripts\python.exe -m build
.\.venv\Scripts\python.exe -m pip install --force-reinstall dist\shared_ledger-0.1.0-py3-none-any.whl
.\.venv\Scripts\ledger.exe version
```

## 目录

```text
src/ledger/
  core/      金额、尾分、枚举、状态机、权限、事件
  domain/    领域对象与领域服务
  infra/     SQLite 建库、仓储、种子数据、附件
  services/  应用服务（用例编排）
  ui/        主题、控件、页面、主窗口
tests/
scripts/backup.py
```

## 设计说明

- 金额一律以“分”为单位的整数存储，避免浮点误差；尾分按成员加入顺序分配
- 聚合更新带版本号，旧页面提交返回冲突提示；重复请求用幂等键拦截
- 服务入口统一校验角色与账本可见性，界面隐藏只作为体验优化
- 结账后新增的退款或补账只生成后续差额，不修改已归档方案
- 更完整的实现与 UML 对照见实验报告
