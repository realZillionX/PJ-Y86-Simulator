# Y86-64 Simulator

复旦大学《计算机系统基础》课程项目：基于 Python 实现顺序执行（SEQ）的 Y86-64 处理器模拟器，完整支持取指（`fetch`）、译码（`decode`）、执行（`execute`）、访存（`memory_stage`）、写回（`write_back`）与更新 PC（`update_pc`）六个阶段。

## 目录结构

```text
.
├─ test/           # 测试指令文件 (.yo 机器码文件)
├─ answer/         # 指令执行的标准结果快照 (.json)
├─ test.py         # 自动化评测脚本：运行模拟器并比对结果
└─ cpu.py          # Y86-64 顺序处理器模拟器实现
```

## 运行与测试

运行全部自动化测试用例：

```bash
python3 test.py --bin "python3 cpu.py"
```

单文件标准评测输出（从标准输入读取 `.yo` 机器码，向标准输出打印每周期状态快照 JSON）：

```bash
python3 cpu.py < test/asumr.yo
```

单步轨迹与控制流演示模式（指定 `.yo` 文件路径，按周期输出汇编指令、跳转方向与寄存器变化）：

```bash
python3 cpu.py test/asumr.yo
```

## 支持指令集

- **系统控制**：`halt`, `nop`
- **数据传送与条件传送**：`rrmovq`, `cmovle`, `cmovl`, `cmove`, `cmovne`, `cmovge`, `cmovg`, `irmovq`, `rmmovq`, `mrmovq`
- **算术与逻辑运算 (`OPq`)**：`addq`, `subq`, `andq`, `xorq`（维护 `ZF`, `SF`, `OF` 条件码）
- **控制流转移与过程调用**：`jmp`, `jle`, `jl`, `je`, `jne`, `jge`, `jg`, `call`, `ret`
- **栈操作**：`pushq`, `popq`（遵循 CS:APP `%rsp` 压栈/弹栈边界语义与 `ADR`/`INS`/`HLT` 异常规范）
