# 黄金波浪研究台 0.13.0

[药明康德第二轮复盘与独立验证](docs/0.13.0-scenarios.md) · [Windows 研究预览版与交互报告](https://github.com/xxx439279-ctrl/elliott-wave-workbench/releases/tag/v0.13.0)

[药明康德首轮验证与算法说明](docs/0.12.0-equity.md) · [Windows 与离线交互报告](https://github.com/xxx439279-ctrl/elliott-wave-workbench/releases/tag/v0.12.0)

[多方案取舍与消融验证](docs/0.11.0-selection.md) · [Windows 研究预览版](https://github.com/xxx439279-ctrl/elliott-wave-workbench/releases/tag/v0.11.0)

[递归子浪、评分和独立复验](docs/0.10.0-recursion.md) · [Windows x64](https://github.com/xxx439279-ctrl/elliott-wave-workbench/releases/tag/v0.10.0)

[桌面版统一评分、对照研究与验证结果](docs/0.9.9-ranking.md)

Windows 本地桌面应用，用于艾略特波浪数浪、PIT 历史回放、候选评分拆解和跨源行情核对。此仓库包含 0.9.8 冻结引擎、桌面层、归档样本及回归测试。

## 使用

从 GitHub Releases 下载 Windows 压缩包并解压整个目录，再打开 WaveWorkbench.exe。Windows 需要 Microsoft Edge WebView2 Runtime。操作说明见 [桌面版使用说明](desktop/quickstart.md)。

## 从源码启动与打包

在 Windows 的 PowerShell 中运行。推荐 Python 3.12。

~~~powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[test]" -r desktop\requirements.txt
.\.venv\Scripts\python.exe desktop\desktop.py
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m PyInstaller --distpath dist desktop\desktop.spec
~~~

程序使用打包在 desktop/assets 中的历史行情和冻结策略。需要在线取数时从工作台选择数据源并同步。Stooq 的密钥由本机环境变量 STOOQ_API_KEY 提供。

标普 500 指数使用 Yahoo Finance 的 `^GSPC`。Stooq 当前目录里的 `^USLC` 是美国大盘 CFD，适用不同的行情口径。黄金可使用 Stooq 的 `XAUUSD` 日线，也可从 AkShare 同步。

- [0.9.8 开发验收与交接文档](docs/0.9.8-handoff.docx)
- [0.9.8 内部验收记录](docs/0.9.8-internal-acceptance.md)
