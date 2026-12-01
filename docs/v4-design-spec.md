# SIMPLIS Automation v4 详细设计文档（v2 定稿候选）

> **状态**：已对齐核心决策，待最终确认后启动 M0 与多轨并行开发  
> **目标运行环境**：专注 **SIMetrix/SIMPLIS 8.40**（已静态核实本机 `D:\Program Files\SIMetrix840` 完整包含 `SIMPLIS_SYSTEMDESIGNER`、`simplis_discrete_time_filters`、`simplis_analog_functions`、`iverilog 10.1.1 + simplis_verilog.vpi`、`smx_dll_spec_interface.exe`）  
> **历史版本策略**：在仓库打 `v3.1.0` 归档标签封存 v1/v2 历史契约；v4 主干轻装上阵，不背 v1/v2 旧契约与 8.30 兼容包袱

---

## 1. 核心架构决策总览

| 决策项 | v4 拍板方案 | 工程理由 |
|---|---|---|
| **是否做成 MCP？** | **Core Library + CLI + Skill 为主力**；预留**可选 Thin MCP Server** 外挂层 | Core+CLI 跨平台（Antigravity / Codex / Claude Code / 终端）零配置、最省 Token、每条命令可审计复现、天然进程隔离；当需要 **SIMetrix 热会话复用** 或 **侧边栏实时预览原理图/Bode 图** 时，再以极薄的 MCP 包装同一套 Core API，不绑死主架构。 |
| **是否兼容 v3 以前（v1/v2）？** | **不兼容旧业务契约；只抽取精华基础设施** | 打 git tag `v3.1.0` 永久留档；主干彻底移除 `legacy/v1/`、v2 YAML 编译器、Catalog 强审批流水线与 8.30 兼容分支。抽取并重构 v2 中最优质的底层模块（`runtime`/`watchdog`/`execution`/`vectors`/`run_storage`/`optimization`），代码量减半、迭代速度翻倍。 |
| **唯一权威真源** | **原生 `.sxsch` / `.sxcmp` + 独立 `.ckt` + Verilog-HDL（`.v`）** | 消除 YAML ↔ 原理图双真源冲突，人类与 Agent 编辑同一份原生文件。 |
| **版本目标** | **仅聚焦 SIMetrix/SIMPLIS 8.40** | 充分利用 8.40 实机已核实的官方库（SystemDesigner、DTF、Laplace、Icarus Verilog 10.1.1），不再为 8.30 做降级妥协。 |
| **拓扑与控制律范围** | **不设限，采用可组合第一性原理架构** | 放弃“写死几个固定示例”的思路，改为 **功率拓扑核 × 控制/调制核 × 传感/注入核 × 保护/驱动核** 的正交组合体系，通用覆盖任意 DC-DC、多相交错、隔离变换器与模拟/混合/数字控制律。 |
| **数字电源与频域稳定性（重点）** | **L2 数字联仿 + Z 域 / S 域 / FRA 三轨频域稳定性闭环** | 真正打通数字控制器（DTF、SystemDesigner、Verilog-HDL）的时域大信号、极限环（LCO）与频域小信号（POP+AC / FRA / Z-plane 极点）统一验证。 |

---

## 2. 总体架构蓝图

v4 采用 **单一 Python 核心层（`simplis_v4`） + 多入口（CLI 主力 / 可选 Thin MCP） + 按需加载的 Skill 知识层**：

```mermaid
flowchart TD
    Skill["SKILL.md v4 路由入口"] --> CLI["主力入口：CLI（simplis / simplis_tools）"]
    Skill -.->|"可选外挂（热会话 / 实时图窗）"| MCP["可选 Thin MCP Server"]

    CLI --> Core
    MCP --> Core

    subgraph Core["simplis_v4 统一核心层（纯 8.40 / 无 v1-v2 历史包袱）"]
        direction TB
        C1["1. 顶层通用设计引擎（Design Architect）<br/>Spec 建模 / 通用 S-Z 解析综合 / 状态空间 / 偏差归因"]
        C2["2. 原生 EDA 与审美绘图（Native EDA）<br/>Span-preserving DOM/Patch / 通用 Motif 积木 / Layout Linter"]
        C3["3. 数字电源与三轨频域稳定性（Digital & Stability）<br/>SystemDesigner / DTF Z域 / Laplace S域 / Verilog-HDL / 时域 FRA"]
        C4["4. 全能力 SIMPLIS 控制（Simulation Engine）<br/>多Group导出 / POP→TRAN / T(s),Zout,Gvg,Zin / Multi-Step / L0-L3"]
        C5["5. 控流存储、流式量测与自诊断（Metrics & Guardrails）<br/>源头控流 / 引擎内标量 / 压缩归档 / PE流式量测 / Error ID 诊断"]
    end

    C1 --> C2
    C1 --> C3
    C2 --> C4
    C3 --> C4
    C4 --> C5
    C5 -.->|"理论 vs 实测闭环归因"| C1
```

---

## 3. 核心重点专章：L2 数字控制与数字模块频域稳定性分析

这是 v4 最具差异化壁垒的能力。针对 **“让数字模块也能做 Z 域 / S 域频域仿真并分析稳定性”**，结合本机 `D:\Program Files\SIMetrix840` 已实测存在的原生库，v4 设计 **“同源数字模型 + 三轨频域稳定性闭环”**。

### 3.1 本机 SIMPLIS 8.40 已核实的数字与频域原生资产

经静态核查 `D:\Program Files\SIMetrix840`，你的 8.40 安装已完整内置四大原生武器（无需额外购买插件，v4 将直接索引并驱动它们）：

1. **`simplis_discrete_time_filters.sxslb`（连续值离散时间 Z 域库）**：
   - `SIMPLIS_DTF_1POLE_FILTER_Y__V2`（一阶 Z 域滤波器）
   - `SIMPLIS_DTF_2POLE_FILTER_Y__V2`（二阶 Z 域滤波器）
   - `SIMPLIS_DTF_PID_FILTER_Y__V2`（Z 域数字 PID 控制器）
   - `SIMPLIS_DTF_UNIT_DELAY_Y__V2`（$z^{-1}$ 单位周期延时）
   - `SIMPLIS_DTF_SNH_Y__V2` / `TNH` / `SCG`（采样保持、跟踪保持与采样时钟发生器）
2. **`SIMPLIS_SYSTEMDESIGNER*.sxslb`（官方数字电源系统级库）**：
   - 完整 32-bit 数字运算与接口：`SIMPLIS_SD_ADC_32`、`DAC_32`、`ADDER/SUBTRACTOR/MULTIPLIER/DIVIDER_32x32`、`LIMITER_32`、`SHIFT_LEFT/RIGHT_32`、`UNIT_DELAY_32`、`DATA_REG_32`、`MUX_32`；
   - 高级数字调制器：`ePWM`（Trailing、Dual-Edge、High-Res、Master/Slave 多相移相、LLC）；
   - **关键频域探针（`SIMPLIS_SYSTEMDESIGNER_PROBES.sxslb`）**：
     - `SIMPLIS_SD_Bode_Probe_Analog-SD_BUS`（模拟输入 → 数字总线输出 Bode）
     - `SIMPLIS_SD_Bode_Probe_SD_BUS-Analog`（数字总线输入 → 模拟输出 Bode）
     - `SIMPLIS_SD_Bode_Probe_SD_BUS-SD_BUS`（数字总线内部开/闭环 Bode）
3. **`simplis_analog_functions.sxslb`（连续时间 S 域库）**：
   - `SIMPLIS_LaplaceXfer1stOrder` / `2ndOrder` / `3rdOrder`（任意 1–3 阶拉普拉斯传递函数，可级联高阶 S 域控制器/滤波模型）
   - `SIMPLIS_SUMMER2..6`、`SIMPLIS_TEM_PWM_1..3`、`SIMPLIS_1SHOT`、`SIMPLIS_VCO`
4. **`iverilog 10.1.1` + `simplis_verilog.vpi` + `smx_dll_spec_interface.exe`（RTL / C-DLL 联合仿真引擎）**：
   - 直接运行真实 RTL Verilog-HDL（定点数位宽、状态机、多相交错调度、数字保护与非线性逻辑）或 C-DLL，与 SIMPLIS 模拟功率级同频闭环仿真。

### 3.2 为什么普通数字模块跑不了 `.AC`？v4 的“三轨频域稳定性闭环”

在 SIMPLIS 中，`.AC` 基于 `.POP` 对完整开关周期做**精确采样小信号线性化（Floquet/周期时变微扰）**，它天生能捕获 ZOH、采样延时、高频混叠和次谐波双极点。但**纯 RTL Verilog / 理想阶梯量化器**在稳态工作点处于量化台阶的平坦区（局部导数为 0），小信号微扰无法穿透，且外部 VPI 进程状态通常不参与 SIMPLIS 内部 POP 雅可比矩阵。

v4 用 **三轨互补闭环** 彻底打穿数字模块的频域与稳定性分析：

| 轨道 | 适用对象与载体 | 频域 / 稳定性机理 | 核心输出与价值 |
|---|---|---|---|
| **轨 1：SIMPLIS 原生采样 POP + AC** | **DTF 离散时间模块**、**SystemDesigner 数字总线控制**、**Laplace S 域模块** | DTF 连续值采样保持天然可微；SystemDesigner 的 ADC/ePWM/总线在 `.AC` 阶段提供小信号穿透，配合 `SIMPLIS_SD_Bode_Probe_*` 直接扫全闭环或纯数字块自身频响。 | **秒级**获取精确含采样延时、ZOH、高频混叠与真实开关功率级的 $T(e^{j\omega T_s})$、$Z_{out}(s)$、$G_{vg}(s)$；**连同单数字模块自身开环频响也可直接扫出验证**。 |
| **轨 2：真 RTL Verilog-HDL 时域 FRA 扫频** | **任意 Verilog-HDL / C-DLL / 强非线性数字控制**（如可变频数字 V2、非线性增益调度、定点截断、真实状态机） | 跳过对小信号线性化的依赖：在真实含 Verilog 的完整闭环电路中注入小幅正弦扫频或 **多正弦（Multi-Sine / PRBS）** 扰动，跑短时瞬态，由 Python **锁相解调（Lock-In DFT）** 直接从真实波形提取复数传递函数（与实验室 Bode100 / AP300 扫硬件完全同构）。 | 唯一能直接对 **真实定点 RTL 代码 + 非线性开关 + 量化效应** 测出实机 Bode 图的方法；同步在时域检验 **极限环振荡（LCO）**、定点溢出、多相抢拍与大信号模式切换。 |
| **轨 3：Python 解析 Z 域 / S 域稳定性引擎** | **全控制律数学模型**（设计前预测 & 仿真后归因） | 基于精确离散化（ZOH / Tustin / 前向后向欧拉）构建脉冲传递函数 $G(z)$ 与控制器 $C(z)$，直接求解：闭环特征根（单位圆 $|z| < 1$ 严格判据）、$w$-平面裕度、采样/计算/DPWM 总延时相位损失、以及数字量化 LCO 必要条件（ADC LSB vs DPWM LSB 判据）。 | 画图前给出理论零极点与稳定边界；仿真后把 **解析理论曲线 + 轨 1 POP+AC 曲线 + 轨 2 Verilog FRA 散点** 叠在同一张图上，一眼看出偏差源自延时、量化还是非线性！ |

### 3.3 同源数字控制器代码/模型生成器（Single-Source Digital Spec）

为避免“分析用一套参数、Verilog 写另一套参数”导致脱节，v4 定义统一的 **数字控制器描述格式（Digital Control Spec）**——描述采样时钟 $f_s$、ADC 量化位宽/量程、差分方程/零极点/PID 系数（支持浮点与 Q 格式定点）、计算延时拍数、DPWM 分辨率与饱和限幅——由工具一键派生三份严格对齐的产物：
1. **SIMPLIS DTF / SystemDesigner 原理图子模块（`.sxcmp`）** → 跑轨 1 `POP + AC`；
2. **可仿真 RTL Verilog-HDL（`.v`）+ SIMPLIS 封装符号** → 跑轨 2 瞬态 / LCO / 时域 FRA；
3. **Python 离散数学对象** → 跑轨 3 Z 平面极点与理论 Bode。

同时建立 **Verilog-HDL 联仿自动化管线**：自动校验 `iverilog.exe` / `vvp.exe` / `simplis_verilog.vpi` 与路径规则（含 8.40 路径空格与工作目录处理）、预编译语法检查、自动捕获 VPI 编译/运行日志进 `diagnostics.py`。

---

## 4. 其余四大核心子系统详细设计

### 4.1 控流存储、流式电力电子量测与自诊断（Track A）

#### 源头防膨胀 4 道防线
1. **采样控流默认规范**：推广 `.TRAN <tstop> <tstart>` 延迟落盘；POP 稳态快照接短瞬态替代长冷启动；明确区分**宏观包络档**（低 `PSP_NPT`）与**微观周期档**（5–10 周期高采样）；禁止全网表盲目落盘。
2. **SIMetrix 引擎内标量计算**：`execution.py` 新增 `scalar_expressions` 选项，在 SIMetrix 脚本内直接用 `Mean1`/`RMS1`/`Maxima`/`Minima`/`GainMargin`/`PhaseMargin` 计算标量写入紧凑 JSON/TXT，大批量扫参与优化场景下可**零大波形落盘**。
3. **运行前体积预算与熔断**：根据 `PSP_NPT × 输出列数`（或 `tstop × f_sw`）静态预估 `.t2` 体积，提供 `--max-raw-mb` 告警/熔断保护，从源头杜绝硬盘被单次误配置打满。
4. **透明无损压缩归档**：`run_storage.py compress` 对已完成验证的 `.t2`/`.f2`/Show 文本无损压缩为 `.gz`（可选 `zstd`，典型压缩比 8×–15×），在 `storage.json` 同时登记原始与压缩 SHA-256，所有流式读取器原生透明读取 `.gz`。

#### 多列单遍流式量测引擎（`simplis_tools.py`）
- `measure <file.t2[.gz]>`：O(1) 内存单遍扫描多列，保留 SIMPLIS 重复时间戳跳变极限与 Kahan 补偿积分，输出：`time_mean`、`time_rms`、`min/max`、`ripple_pp/pct`、周期/频率/占空比逐周期统计与稳态漂移、阶跃过冲/下冲/调节时间、效率与功率损耗。
- `bode <file.f2 | show_pair>`：对数频率插值输出主交越频率 $f_c$、PM、**全部 $-180^\circ$ 相位穿越与全局最小 GM**、以及指定频段 $|Z_{out}|_{\max}$。
- `fra <file.t2[.gz]>`：针对轨 2 时域扫频/多正弦激励，做整周期锁相 DFT 解调，输出与 `bode` 完全一致格式的复数频响表与稳定裕度。

#### 结构化错误自诊断（`diagnostics.py`）
- 自动扫描 `.err`/`.dbg`/`.warn`/`solver.log`/`native.log`/Verilog 编译日志，提取 `Error Message ID` 与上下文，输出结构化 `root_cause` 与可执行修复动作（首批覆盖 `5020`、`1021`、`1075`、`1077/1128`、缺 `PSP_NPT`、`.NODE_MAP` 漏 `#`、拓扑奇异节点、Verilog `iverilog`/VPI 编译与端口位宽不匹配等）。

---

### 4.2 SIMPLIS 8.40 全能力仿真控制（Track A + B）

1. **多 Group 一次导出**：将 `execution.py` 原生的多 group 能力完整暴露给 `simplis native`（一次运行同时导并校验 `simplis_pop1` + `simplis_ac1` + `simplis_tran1`）。
2. **原生参数覆盖与高速批量扫参**：
   - 通过 DOM 引擎对 staged 副本无损注入参数覆盖（`--set REF.PROP=VAL` 或 `.VAR`）；
   - 支持 **原生 `.STEP` / Monte Carlo / Worst-Case** 多核批量仿真，以及 **单次 SIMetrix 会话内脚本循环扫参**（省去每次工况 10–15 s 的 GUI 冷启动开销）；
   - 独立求解器 `simplis_tools.py run` 支持递归只读 stage 相对路径的 `.inc`/`.lib`/`.v` 依赖树，配合 `batch --workers N` 受控多进程并行。
3. **高阶分析标准范式（`references/simplis-capabilities.md`）**：
   - **POP → Load-Step / Line-Step** 状态衔接流程；
   - **四维小信号矩阵模板**：环路增益 $T(s)$、闭环输出阻抗 $Z_{out}(s)$、音频敏感度 $G_{vg}(s)$、输入阻抗 $Z_{in}(s)$（Middlebrook 滤波器交互稳定判据）；
   - **L0–L3 四档建模阶梯**：L0 理想拓扑/控制律 → L1 Level 1/2 PWL MOSFET（$R_{ds(on)}$/体二极管/分段 $C_{oss}$/损耗分解）+ 饱和电感 → L2 SystemDesigner / DTF / Verilog-HDL 数字联仿 → L3 SIMPLIS ↔ SIMetrix SPICE 双引擎同图切换（纳秒级开关振铃与 EMI 细察）。

---

### 4.3 原生 `.sxsch`/`.sxcmp` 无损 DOM/Patch 与审美绘图引擎（Track C）

#### 无损 DOM/Patch 引擎（`schematic_dom.py`，纯标准库）
- **Span-Preserving AST**：解析 Header、外部 `.Symbol`、`.SymbolLibrary`、`.Instance`、Wire+`.Wire` 对象对、`Text` 分析卡，未触碰块**逐字节原样回写**；编辑 `.sxcmp` 时强制锁存外部 `.Symbol` 接口，彻底杜绝丢符号。
- **真实连通图（NetGraph）与空闲画布计算**：复用真实引脚坐标旋转变换 + 导线交点 + `term`/`modport`/`gnd`，推算真实电气网表和所有空白安全矩形区。
- **五大原子操作**（`simplis_tools.py schem ...`）：
  1. `inspect`：导出层级树、器件参数、真实连通表与空闲画布区域；
  2. `patch-params`：跨层级按 `REF.PROP=VAL` 原地改参，零布局破坏；
  3. `insert-series`：在指定导线/引脚段自动剪线并串入元件（电流探针、AC 注入源、ESR、寄生电感等），线段不足时自动生成规范 U 型旁路；
  4. `insert-shunt`：在目标节点引出短支路并挂接并联元件与局部 `gnd`；
  5. `attach-module`：在安全空白区放置 `.sxcmp` 或 Motif 块，通过整齐对齐的 `term` 标签绑定到目标网络。
- **改图连通性不变式校验（`diff-net`）**：每次修改自动比对修改前后 NetGraph，确保未声明改动的原有网络 100% 未被误断或短路。

#### 电力电子审美版面语法 + 通用 Motif 积木库 + 静态体检（`layout_lint.py`）
- **Schematic Grid Grammar（`references/schematic-aesthetics.md`）**：
  - 上带功率主干严格左→右水平贯通；中带传感与注入紧贴功率节点；下带控制与驱动分区排布；
  - 全部采用**局部就近接地并对齐隐形地基线**，严禁跨全图拉蜘蛛网黑地线；
  - 跨功能区反馈一律使用对齐的命名 `term` 标签；文字朝向按水平/垂直器件自动避让导线与符号本体；单 Sheet 超过复杂度阈值自动建议拆 `.sxcmp`。
- **正交可组合 Motif 积木库（`assets/motifs/`）**：不局限于单一 Buck，按电力电子基本功能原语建设：
  - **功率级原语**：同步半桥、四开关 H 桥/Buck-Boost、电感/耦合电感/变压器隔离级、多相单通道可阵列切片、输入 EMI 滤波、输出多并联电容+ESR 组；
  - **测量/注入原语**：电压/电流环路注入 + `Bode_Probe2`、$Z_{out}$ 并联电流注入、$G_{vg}$ 输入串联注入、POP 触发器、SystemDesigner 数字 Bode 探针组；
  - **控制/调制原语**：Type-II/III 运放与 OTA 补偿网、Laplace S 域传函块、DTF Z 域 PID/IIR 块、SystemDesigner ADC+数字运算+ePWM 核、Verilog-HDL 封装壳、ACOT/COT 定时与纹波注入、峰值电流斜坡补偿+锁存、死区互补驱动。
- **静态审美体检器（`layout_lint.py`）**：毫秒级拦截符号重叠、导线穿体、四线歧义交叉、文字压线、过长跨区绕线与悬空引脚，在开 SIMetrix 截图前消灭 90% 的丑图问题。

---

### 4.4 通用第一性原理电源架构师引擎（Track C）

不局限于预设的 2-3 个固定拓扑，而是把电力电子设计方法论抽象为**通用物理与控制工程引擎**：

1. **架构师 5 步设计指南（`references/power-design.md`）**：
   - **Step 1 · 规格与边界建模（Spec Sheet）** → **Step 2 · 拓扑与控制律权衡**（导通/开关损耗、纹波抵消、RHPZ 限制、斜坡补偿 $S_e \ge 0.5 S_f$、COT 等效 ESR/纹波注入稳定条件、数字总延时相位预算、多相均流与相数优化）→ **Step 3 · 解析一阶定型** → **Step 4 · 工况验证矩阵**（POP 全角点、四维小信号矩阵、冷启动与双向阶跃、L1 损耗、L2 量化与 LCO、Corner/MC）→ **Step 5 · 理论 vs 实测偏差归因**。
2. **通用解析计算引擎（`scripts/design_calc.py`，纯 stdlib）**：
   - **通用功率级定型器**：支持 Buck、Boost、反相/四开关 Buck-Boost、N 相交错（自动算纹波抵消系数 $K_c(D, N)$）、反激/正激/LLC 谐振槽一阶定型；同时校核稳态纹波、ESR 与大信号动态储能下界（$\Delta V_{os}/\Delta V_{us}$）及开关/导通损耗分解。
   - **通用 S 域 & Z 域控制综合引擎**：支持任意有理传递函数 $G(s)$ / $G(z)$ 频率响应评估、ZOH/Tustin 离散化、延时项 $e^{-s T_d}$、Type-II/III 与数字 PID/2P2Z/3P3Z 极零点综合、闭环 Z 平面极点求解（$|z|<1$ 稳定性检验）及理论 vs SIMPLIS 实测误差对齐报告。

---

## 5. 精简后的仓库目录结构

归档 `v3.1.0` 后，v4 主干目录高度干净清晰（零 v1/v2 冗余包袱）：

```text
simplis-automation/
├── SKILL.md                         # v4 精简路由入口
├── plugin.json                      # 跨平台插件清单（Antigravity / Codex / Claude）
├── pyproject.toml                   # 精简后的 simplis-v4 包配置（保留 `simplis` CLI 名）
├── CONTEXT.md                       # v4 领域术语表
├── docs/adr/
│   └── 0004-v4-architect-and-native-eda.md
├── references/
│   ├── power-design.md              # 电源架构师 5 步通用设计法与控制稳定性手册
│   ├── digital-stability.md         # L2 数字联仿（SystemDesigner / DTF / Verilog）与 Z/S/FRA 频域分析
│   ├── simplis-capabilities.md      # 8.40 全能力指南（POP→TRAN / Zout / Multi-Step / L0-L3）
│   ├── schematic-aesthetics.md      # 电力电子版面语法、Motif 装配与无损改图指南
│   ├── devices.md                   # 8.40 器件库 + .lb 模型接口检索指南
│   ├── simulation.md                # 控流采样、多 group、引擎内标量与量测指南
│   ├── run-storage.md               # 体积预算、证据保留与无损压缩归档
│   └── evidence.md                  # 8.40 官方手册映射与实机观测清单
├── assets/
│   ├── device-reference/            # 8.40 精选器件库（补齐脉冲源/PWL MOS/二极管/DTF/SD/Verilog壳）
│   └── motifs/                      # 正交可组合电力电子视觉积木库
├── src/simplis_v4/                  # 重构后的统一核心库（纯 8.40）
│   ├── runtime.py                   # 8.40 静态发现（含 iverilog/VPI 校验）
│   ├── watchdog.py                  # 任务 PID 隔离与轻量进程监控
│   ├── execution.py                 # SIMetrix 8.40 脚本生成（多 group / 引擎内标量 / .STEP）
│   ├── native_runner.py             # 原生 .sxsch/.sxcmp 多组执行、参数覆盖与单会话批跑
│   ├── deck_runner.py               # 独立 simplis.exe 依赖树 staging 与受控并发批跑
│   ├── verilog_bridge.py            # Verilog-HDL 预编译、同源模型生成与 VPI 联仿桥接
│   ├── schematic_dom.py             # 原生 .sxsch/.sxcmp 无损 DOM/Patch 与 NetGraph 引擎
│   ├── layout_engine.py             # Motif 装配引擎 + Layout Linter
│   ├── measurements.py              # 流式 measure / bode / FRA 锁相解调（透明支持 .gz）
│   ├── design_calc.py               # 通用功率级定型 + S/Z 域传函与极点稳定性计算器
│   ├── diagnostics.py               # SIMPLIS / Verilog 错误码结构化诊断引擎
│   ├── device_lookup.py             # 中英双语器件库 + .lb 参数化模型接口检索
│   ├── run_storage.py               # 空间预算、证据保护与无损压缩归档
│   ├── optimization.py              # 接入新高速执行层的参数优化器
│   ├── cli.py                       # 统一 CLI 入口（simplis ...）
│   └── mcp_server.py                # [可选] 极薄 MCP 包装层（调用上述 Core API）
├── scripts/
│   └── simplis_tools.py             # 零第三方依赖的 stdlib 快捷入口（直调核心纯 stdlib 模块）
├── tests/                           # 单元测试（绝不启动模拟器）+ 显式 opt-in 8.40 实机验证脚本
└── evals/                           # Agent 行为级回归评测集
```

---

## 6. 多轨同步推进计划

为高效并行推进且每步都可实机验证，拆分为 **M0 启动基线 → 3 条主线并行推进 → M-Final 闭环整合**：

### M0 · 归档切线与 8.40 轻装基座（1 个快速 PR，先打通底座）
- 同步本机插件仓库到 GitHub `main`，打 `v3.1.0` 归档 tag；
- 落地 `docs/adr/0004-v4-architect-and-native-eda.md` 与跨平台 `plugin.json`；
- 在 `v4` 开发分支创建干净的 `src/simplis_v4/` 骨架，迁移精华底层（`runtime`/`watchdog`/`execution`/`vectors`/`run_storage`），剔除 `legacy/v1`、v2 YAML 编译器与 8.30 兼容分支；
- `runtime.py` 增加 `iverilog.exe` / `simplis_verilog.vpi` 与 `SIMPLIS_SYSTEMDESIGNER` / `simplis_discrete_time_filters` 静态就绪检测。

### 并行推进三轨（可在 M0 完成后同步开发）

| 主线 | 交付模块 | 8.40 实机验收门槛 |
|---|---|---|
| **Track A · 控流、量测、多组仿真与自诊断** | `measurements.py`（`measure`/`bode`/`fra`）、`diagnostics.py`、`run_storage.py`（预算+`.gz` 压缩）、`execution.py`（引擎内标量 + `.STEP`）、`native_runner.py`（多 group + 单会话批跑）、`deck_runner.py`（`.inc`/`.lib` staging + 并发） | 在 8.40 实机上一次 `simplis native` 同时跑通 POP+AC 双组校验；大波形压缩比 ≥ 5× 且 SHA-256 完整；实测 5020/1021/缺失 `PSP_NPT` 自动精准归因。 |
| **Track B · L2 数字控制与三轨频域稳定性** | `verilog_bridge.py`、同源 Digital Spec 生成器、`references/digital-stability.md`、DTF + SystemDesigner（含 `SIMPLIS_SD_Bode_Probe_*`）+ Verilog-HDL 端到端闭环验证、时域 FRA 锁相解调、Z 域极点/Bode 对齐 | 在 8.40 实机上用**同一套数字控制器参数**跑通：① DTF/SystemDesigner POP+AC 闭环 Bode；② 真实 RTL Verilog-HDL 瞬态 + LCO 检查 + 时域 FRA 扫频 Bode；③ Python Z 域解析 Bode——三者曲线在主频段吻合！ |
| **Track C · 无损改图、审美绘图与通用架构设计** | `schematic_dom.py`（5 大原子改图原语 + `diff-net`）、`layout_engine.py`（Motif 装配 + `layout_lint`）、`assets/motifs/`、`design_calc.py`（通用拓扑定型 + S/Z 综合）、`device_lookup.py`（双语 + `.lb` 检索）、`references/power-design.md` & `schematic-aesthetics.md` | ① 对已有原生 `.sxsch`/`.sxcmp` 执行改参/串入探针/挂载新模块，8.40 打开无报错、未改区域零漂移、`.sxcmp` 符号完好；② 用 Motif 生成一套全新美观原理图，`layout_lint` 0 Error 且实机渲染清晰可仿真。 |

### M-Final · 整合封版、Evals 与可选 MCP 评估
- 汇总更新精简版 `SKILL.md` v4.0 路由与全部 `references/`；
- 完成 15 条 `evals/` Agent 行为回归测试；
- 端到端跑完一个综合实机验证案例（从 Spec → `design_calc` → Motif 建图 → POP+AC+$Z_{out}$ → 数字 Verilog 联仿 + FRA 稳定性核对 → 理论/实测归因）；
- 按实际交互需求决定是否同步启用 `mcp_server.py`（热会话/交互图窗）。
