# SIMPLIS Automation v4

面向 **SIMetrix/SIMPLIS 8.40** 的**电力电子架构师与原生 EDA 自动化平台**。  
从 [SKILL.md](SKILL.md) 开始，按任务按需读取 `references/`，零历史包袱、纯 Python 3.10+ 标准库核心。[English README](README.md)。

## 第一次运行：只选一条

从仓库根目录执行，Python 3.10+，不需要安装包。每次换用新的输出目录。

**没有模拟器：只检查解析器**。回放旧版 Buck 的 186 点 `.f2`，应得到约 179.83 kHz、87.61°、18.64 dB。`native_accepted=false` 是预期结果。

```powershell
python scripts/simplis_tools.py acot --offline --out-dir outputs/replay
```

**有已授权的 Windows 8.40：验证当前 ACOT 原生电路**。先自行保存并关闭已有 SIMetrix 会话。仅在副本执行预充电 POP+AC，不是冷启动、硬件稳定性或数字 Buck 验证。

```powershell
python scripts/simplis_tools.py acot --live --out-dir outputs/first
```

看 `outputs/first/acceptance.json`：`native_accepted=true` 表示通过本例回归，约 172.66 kHz、81.11°、18.86 dB。若找不到运行环境，先执行 `python scripts/simplis_tools.py doctor --format text`，再用新输出目录并加 `--install "安装根目录"`。参见[原生示例、失败对照和证据位置](examples/native/acot_buck/README.md)、[返回比和 MCP 使用边界](references/simulation.md)。

## v4 核心升级

1. **电力电子架构师顶层设计（Design-First）**：内置通用第一性原理计算器（Buck / 多相交错 / Boost / Buck-Boost / 反激 / LLC + Type-II/III / OTA / PCM 斜坡 / ACOT / 数字 PID），先定量推导规格、约束、零极点与验证矩阵，再进入绘图与仿真。
2. **L2 数字电源与三轨频域稳定性闭环**：直接驱动 8.40 内置的 `SIMPLIS_SYSTEMDESIGNER`（含 `SIMPLIS_SD_Bode_Probe_*`）、`simplis_discrete_time_filters`（Z 域）、`simplis_analog_functions`（S 域 Laplace）与 `iverilog 10.1.1 + simplis_verilog.vpi`。一份 `DigitalControllerSpec` 同源生成：① 原生 POP+AC 模型、② 定点 RTL Verilog-HDL（支持时域 Lock-In FRA 扫频与 LCO 检验）、③ Python Z 平面特征根与理论 Bode，三轨曲线同图比对归因。
3. **原生 `.sxsch` / `.sxcmp` 无损 DOM/Patch 引擎**：Span-preserving 解析与回写，对人类画好的原理图原地改参、剪线串入探针/AC 注入源、并联加器件、在空白区挂载子模块，严保未改动坐标与 `.sxcmp` 外部 `.Symbol` 零漂移，并提供改图前后 NetGraph 连通性 Diff 校核。
4. **电力电子审美绘图引擎 + Motif 积木库 + Layout Linter**：三层功能带版面语法、局部接地基线、正交可组合电路积木与毫秒级静态几何/文字压线体检。
5. **波形源头控流、压缩归档与流式电力电子量测**：支持延迟输出窗口、SIMetrix 引擎内标量计算、运行前体积预算（`--max-raw-mb`）、无损 `.gz` 压缩归档（双 SHA-256 证据链）、流式瞬态 `measure`、按频点保存的 `bode` 与多音 `fra`以及 SIMPLIS / Verilog 错误码自动结构化诊断。
6. **轻装 8.40 架构**：`v3.1.0` 已打标签归档历史 v1/v2 契约；v4 主干全面聚焦 8.40 与原生文件唯一真源，Core Library + CLI 为主力，同时提供可选极薄 MCP Server 外挂。

可选安装：保留 pip 默认构建隔离，让 pip 获取 `pyproject.toml` 指定的 setuptools。安装后可直接使用 `simplis` 命令：

```powershell
python -m pip install --no-deps -e .
simplis --help
```

## 测试

```powershell
$env:PYTHONPATH="src"
python -m unittest discover -s tests -p "test_*.py"
```

普通单元测试绝不启动 SIMetrix/SIMPLIS；详细设计文档见 [docs/v4-design-spec.md](docs/v4-design-spec.md) 与 [docs/adr/0004-v4-architect-and-native-eda.md](docs/adr/0004-v4-architect-and-native-eda.md)。
