# SIMPLIS Automation v4

给用 SIMetrix/SIMPLIS 的电源与模拟 IC 设计者：从第一性原理做变换器定型、综合补偿网络、无损修改原生原理图、校核环路稳定性——命令行或 AI Agent 都能驱动，零第三方依赖。

[![Tests](https://github.com/Liuxd-1230/simplis-automation/actions/workflows/tests.yml/badge.svg)](https://github.com/Liuxd-1230/simplis-automation/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](pyproject.toml)

面向 **SIMetrix/SIMPLIS 8.40** 的**电力电子架构师与原生 EDA 自动化平台**。  
从 [SKILL.md](SKILL.md) 开始，按任务按需读取 `references/`，零历史包袱、纯 Python 3.10+ 标准库核心。[English README](README.md)。

示例——Buck 解析定型（真实输出，节选）：

```bash
$ python scripts/simplis_tools.py design buck --vin 12 --vout 1.2 --iout 10 --fsw 500k --di-step 5 --dv-step 30m
{
  "topology": "buck",
  "duty": 0.1,
  "inductor": { "l_phase_h": 7.2e-07, "i_pk_phase_a": 11.5, "ccm": true },
  "capacitor": { "c_out_f": 0.00025, "binding_constraint": "load_step_energy" },
  "dynamics": { "f_lc_hz": 11862.7, "q_lc": 1.75 }
}
```

## v4 核心升级

1. **电力电子架构师顶层设计（Design-First）**：内置通用第一性原理计算器（Buck / 多相交错 / Boost / Buck-Boost / 反激 / LLC + Type-II/III / OTA / PCM 斜坡 / ACOT / 数字 PID），先定量推导规格、约束、零极点与验证矩阵，再进入绘图与仿真。
2. **L2 数字电源与三轨频域稳定性闭环**：直接驱动 8.40 内置的 `SIMPLIS_SYSTEMDESIGNER`（含 `SIMPLIS_SD_Bode_Probe_*`）、`simplis_discrete_time_filters`（Z 域）、`simplis_analog_functions`（S 域 Laplace）与 `iverilog 10.1.1 + simplis_verilog.vpi`。一份 `DigitalControllerSpec` 同源生成：① 原生 POP+AC 模型、② 定点 RTL Verilog-HDL（支持时域 Lock-In FRA 扫频与 LCO 检验）、③ Python Z 平面特征根与理论 Bode，三轨曲线同图比对归因。
3. **原生 `.sxsch` / `.sxcmp` 无损 DOM/Patch 引擎**：Span-preserving 解析与回写，对人类画好的原理图原地改参、剪线串入探针/AC 注入源、并联加器件、在空白区挂载子模块，严保未改动坐标与 `.sxcmp` 外部 `.Symbol` 零漂移，并提供改图前后 NetGraph 连通性 Diff 校核。
4. **电力电子审美绘图引擎 + Motif 积木库 + Layout Linter**：三层功能带版面语法、局部接地基线、正交可组合电路积木与毫秒级静态几何/文字压线体检。
5. **波形源头控流、压缩归档与流式电力电子量测**：支持延迟输出窗口、SIMetrix 引擎内标量计算、运行前体积预算（`--max-raw-mb`）、无损 `.gz` 压缩归档（双 SHA-256 证据链）、O(1) 内存多列流式 `measure`/`bode`/`fra`（自动全局最小 GM）以及 SIMPLIS / Verilog 错误码自动结构化诊断。
6. **轻装 8.40 架构**：`v3.1.0` 已打标签归档历史 v1/v2 契约；v4 主干全面聚焦 8.40 与原生文件唯一真源，Core Library + CLI 为主力，同时提供可选极薄 MCP Server 外挂。

## 快速上手（零第三方依赖）

```powershell
# 1. 静态检测 8.40 环境与数字/Verilog 能力（不启动仿真器）
python scripts/simplis_tools.py doctor --format text

# 2. 顶层解析定型与补偿器综合
python scripts/simplis_tools.py design buck --vin 12 --vout 1.2 --iout 40 --fsw 500k --n-phases 4 --di-step 20 --dv-step 30m

# 3. 双语器件与 .lb 模型接口查询
python scripts/simplis_tools.py find "数字PID" --official
python scripts/simplis_tools.py model-info SIMPLIS_DTF_PID_FILTER_Y__V2

# 4. 原生原理图无损体检、改参、插探针与审美检查
python scripts/simplis_tools.py schem inspect examples/native/acot_buck/buck_pop_ac.sxsch
python scripts/simplis_tools.py schem patch-params buck.sxsch --set L1.VALUE=1.5u --out outputs/buck_v2.sxsch
python scripts/simplis_tools.py schem lint outputs/buck_v2.sxsch

# 5. 多组原生仿真、流式电力电子量测、环路全局最小 GM 与压缩归档
python scripts/simplis_tools.py native buck_pop_ac.sxsch --out-dir outputs/run-01 --max-raw-mb 200 --group-vectors simplis_pop1="#VOUT,#IL" --group-vectors simplis_ac1="#FB_DIV,#FB"
python scripts/simplis_tools.py bode outputs/run-01/input.ckt.f2 --num "V(FB_DIV)" --den "V(FB)" --negate
python scripts/simplis_tools.py storage compress outputs/run-01 --apply
```

Linux / macOS（bash）同理，把 `python` 换成 `python3` 即可，例如：

```bash
python3 scripts/simplis_tools.py doctor --format text
python3 scripts/simplis_tools.py design buck --vin 12 --vout 1.2 --iout 10 --fsw 500k --di-step 5 --dv-step 30m
python3 scripts/simplis_tools.py schem inspect examples/native/acot_buck/buck_pop_ac.sxsch
```

也可安装可编辑包以直接使用 `simplis` 命令：

```powershell
python -m pip install -e . --no-build-isolation
simplis --help
```

```bash
python3 -m pip install -e . --no-build-isolation
simplis --help
```

## 测试

```powershell
$env:PYTHONPATH="src"
python -m unittest discover -s tests -p "test_*.py"
```

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py"
```

普通单元测试绝不启动 SIMetrix/SIMPLIS；详细设计文档见 [docs/v4-design-spec.md](docs/v4-design-spec.md) 与 [docs/adr/0004-v4-architect-and-native-eda.md](docs/adr/0004-v4-architect-and-native-eda.md)。
