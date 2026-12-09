import sys
import json
import struct

# --- 状态码、寄存器编号与指令操作码 ---
AOK, HLT, ADR, INS = 1, 2, 3, 4

RAX, RCX, RDX, RBX, RSP, RBP, RSI, RDI = 0, 1, 2, 3, 4, 5, 6, 7
R8, R9, R10, R11, R12, R13, R14, RNONE = 8, 9, 10, 11, 12, 13, 14, 15

I_HALT, I_NOP, I_RRMOVQ, I_IRMOVQ = 0, 1, 2, 3
I_RMMOVQ, I_MRMOVQ, I_ALU, I_JMP = 4, 5, 6, 7
I_CALL, I_RET, I_PUSHQ, I_POPQ = 8, 9, 10, 11

# 与教材命名对齐的别名（2 含 cmovXX，6 即 OPq，7 含全部 jXX）
I_CMOV = I_RRMOVQ
I_OPQ = I_ALU
I_JXX = I_JMP

# 四种共用栈通路 (%rsp ∓ 8) 的复合指令
STACK_OPS = (I_PUSHQ, I_POPQ, I_CALL, I_RET)

# OPq 子功能码 (ifun: 0..3)
OP_ADD, OP_SUB, OP_AND, OP_XOR = 0, 1, 2, 3

# cmovXX / jXX 条件子功能码 (ifun: 0..6)
COND_ALWAYS, COND_LE, COND_L, COND_E, COND_NE, COND_GE, COND_G = 0, 1, 2, 3, 4, 5, 6


class Y86Simulator:
    def __init__(self, mem_size=8192):
        self.REG_NAMES = {
            0: "rax", 1: "rcx", 2: "rdx", 3: "rbx", 4: "rsp", 5: "rbp", 6: "rsi", 7: "rdi",
            8: "r8", 9: "r9", 10: "r10", 11: "r11", 12: "r12", 13: "r13", 14: "r14"
        }
        # 跨周期保存的 5 项 ISA 状态
        self.mem_size = mem_size
        self.memory = bytearray(mem_size)
        self.PC = 0
        self.STAT = AOK

        self.REG = {i: 0 for i in range(15)}
        self.REG[RNONE] = 0  # 空寄存器编号 15 固定为 0，便于未用读端口直接读出 0

        self.CC = {"ZF": 1, "SF": 0, "OF": 0}

        # 单周期内各阶段之间传递的连线信号
        self.icode = I_NOP
        self.ifun = 0
        self.rA = RNONE
        self.rB = RNONE
        self.valC = 0
        self.valP = 0
        self.valA = 0
        self.valB = 0
        self.valE = 0
        self.valM = 0
        self.Cnd = False

        self.trace = []

    # ---------------- 辅助方法 ----------------
    def uint64(self, val):
        """截断保留低 64 位无符号整数"""
        return val & 0xFFFFFFFFFFFFFFFF

    def sign_extend(self, val, bits=64):
        """按补码定义还原有符号数（最高位符号位权重为 -2^63）"""
        sign_bit = 1 << (bits - 1)
        return (val & (sign_bit - 1)) - (val & sign_bit)

    def to_signed64(self, val):
        """截断至 64 位并转为 Python 有符号整数"""
        return self.sign_extend(self.uint64(val), 64)

    def read_mem(self, addr, size):
        """按小端序读取 1 或 8 字节内存，越界则触发 ADR"""
        if addr < 0 or addr + size > self.mem_size:
            self.STAT = ADR
            return 0
        data = self.memory[addr:addr + size]
        if size == 1:
            return data[0]
        if size == 8:
            return struct.unpack('<Q', data)[0]
        return 0

    def write_mem(self, addr, size, val):
        """按 8 字节小端序写入内存，越界则触发 ADR 并拦截写入"""
        if addr < 0 or addr + size > self.mem_size:
            self.STAT = ADR
            return
        if size == 8:
            self.memory[addr:addr + size] = struct.pack('<Q', self.uint64(val))

    def check_cond(self, ifun):
        """根据条件码 CC 判断跳转或条件传送是否成立"""
        zf, sf, of = self.CC["ZF"], self.CC["SF"], self.CC["OF"]
        less = bool(sf ^ of)   # 有符号小于 (<)：溢出时 SF 符号反转，故与 OF 异或
        equal = bool(zf)       # 等于 (==)

        if ifun == COND_ALWAYS: return True
        if ifun == COND_LE:     return less or equal
        if ifun == COND_L:      return less
        if ifun == COND_E:      return equal
        if ifun == COND_NE:     return not equal
        if ifun == COND_GE:     return not less
        if ifun == COND_G:      return (not less) and (not equal)
        return False

    # ---------------- SEQ 六阶段数据通路 ----------------
    def fetch(self):
        """1. 取指阶段：拆解指令字节与常数，校验编码合法性，计算顺序地址 valP"""
        if self.PC < 0 or self.PC >= self.mem_size:
            self.STAT = ADR
            return

        byte0 = self.read_mem(self.PC, 1)
        if self.STAT != AOK:
            return

        # 首字节高 4 位为 icode，低 4 位为 ifun
        self.icode = byte0 >> 4
        self.ifun = byte0 & 0x0F

        # 校验操作码与子功能码范围
        if not (I_HALT <= self.icode <= I_POPQ):
            self.STAT = INS
            return
        if self.icode in (I_CMOV, I_JXX):
            valid_ifun = (COND_ALWAYS <= self.ifun <= COND_G)
        elif self.icode == I_OPQ:
            valid_ifun = (OP_ADD <= self.ifun <= OP_XOR)
        else:
            valid_ifun = (self.ifun == 0)
        if not valid_ifun:
            self.STAT = INS
            return

        if self.icode == I_HALT:
            self.STAT = HLT
            return

        has_reg_byte = self.icode in (
            I_CMOV, I_IRMOVQ, I_RMMOVQ, I_MRMOVQ, I_OPQ, I_PUSHQ, I_POPQ
        )
        has_valC_bytes = self.icode in (
            I_IRMOVQ, I_RMMOVQ, I_MRMOVQ, I_JXX, I_CALL
        )

        self.rA = RNONE
        self.rB = RNONE
        self.valC = 0
        cursor = self.PC + 1  # 取指游标，随指令字段向后推进

        if has_reg_byte:
            reg_byte = self.read_mem(cursor, 1)
            if self.STAT != AOK:
                return
            self.rA = reg_byte >> 4
            self.rB = reg_byte & 0x0F

            # 校验寄存器槽位合法性（rmmovq/mrmovq 允许 rB=RNONE 支持无基址寻址）
            if self.icode == I_IRMOVQ and (self.rA != RNONE or self.rB == RNONE):
                self.STAT = INS
                return
            if self.icode in (I_PUSHQ, I_POPQ) and (self.rA == RNONE or self.rB != RNONE):
                self.STAT = INS
                return
            if self.icode in (I_CMOV, I_OPQ) and (self.rA == RNONE or self.rB == RNONE):
                self.STAT = INS
                return
            if self.icode in (I_RMMOVQ, I_MRMOVQ) and self.rA == RNONE:
                self.STAT = INS
                return
            cursor += 1

        if has_valC_bytes:
            self.valC = self.read_mem(cursor, 8)
            if self.STAT != AOK:
                return
            cursor += 8

        self.valP = cursor

    def decode(self):
        """2. 译码阶段：选择读端口 srcA、srcB，从寄存器堆读出 valA、valB"""
        srcA = RNONE
        srcB = RNONE

        if self.icode in (I_CMOV, I_RMMOVQ, I_OPQ, I_PUSHQ):
            srcA = self.rA
        elif self.icode in (I_POPQ, I_RET):
            srcA = RSP  # 弹栈先将未加 8 的旧 %rsp 存入 valA 供访存段寻址

        if self.icode in (I_OPQ, I_RMMOVQ, I_MRMOVQ):
            srcB = self.rB
        elif self.icode in STACK_OPS:
            srcB = RSP  # 栈指令与 call/ret 隐式读取 %rsp 送往 ALU 算 ±8

        # 未用端口保持 RNONE(15)，直接从 REG[15] 读出 0
        self.valA = self.REG[srcA]
        self.valB = self.REG[srcB]

    def execute(self):
        """3. 执行阶段：选择 aluA、aluB 计算 valE；仅 OPq 更新 CC；计算开关 Cnd"""
        self.valE = 0
        self.Cnd = False

        # 选择 ALU 左输入 aluA
        aluA = 0
        if self.icode in (I_CMOV, I_OPQ):
            aluA = self.valA
        elif self.icode in (I_IRMOVQ, I_RMMOVQ, I_MRMOVQ):
            aluA = self.valC
        elif self.icode in (I_PUSHQ, I_CALL):
            aluA = -8
        elif self.icode in (I_POPQ, I_RET):
            aluA = 8

        # 选择 ALU 右输入 aluB（片上传送令 aluB=0，借 ALU 算 0+aluA 变成 valE 写回）
        aluB = 0
        if self.icode in (I_OPQ, I_RMMOVQ, I_MRMOVQ) or self.icode in STACK_OPS:
            aluB = self.valB
        elif self.icode in (I_CMOV, I_IRMOVQ):
            aluB = 0

        # 只有 OPq 执行四类运算并改写条件码 CC；其余指令仅做无符号地址/透传加法
        if self.icode == I_OPQ:
            signed_a = self.sign_extend(aluA)
            signed_b = self.sign_extend(aluB)

            if self.ifun == OP_ADD:
                raw_res = signed_b + signed_a
            elif self.ifun == OP_SUB:
                raw_res = signed_b - signed_a  # subq rA, rB 定义为 R[rB] - R[rA]
            elif self.ifun == OP_AND:
                raw_res = signed_b & signed_a
            else:
                raw_res = signed_b ^ signed_a

            self.valE = self.uint64(raw_res)
            signed_res = self.sign_extend(self.valE)

            self.CC["ZF"] = int(signed_res == 0)
            self.CC["SF"] = int(signed_res < 0)
            if self.ifun == OP_ADD:
                # 同号相加但结果符号翻转 -> 有符号溢出
                same_sign = (signed_b < 0) == (signed_a < 0)
                res_flipped = (signed_res < 0) != (signed_b < 0)
                self.CC["OF"] = int(same_sign and res_flipped)
            elif self.ifun == OP_SUB:
                # 异号相减但结果与被减数 b 符号相反 -> 有符号溢出
                diff_sign = (signed_b < 0) != (signed_a < 0)
                res_flipped = (signed_res < 0) != (signed_b < 0)
                self.CC["OF"] = int(diff_sign and res_flipped)
            else:
                self.CC["OF"] = 0
        else:
            self.valE = self.uint64(aluB + aluA)

        if self.icode in (I_CMOV, I_JXX):
            self.Cnd = self.check_cond(self.ifun)

    def memory_stage(self):
        """4. 访存阶段：选新地址 valE 或旧栈顶 valA，执行 8 字节内存读写"""
        self.valM = 0
        mem_addr = 0

        # 压栈与普通访存用新地址 valE；弹栈用译码锁存的旧栈顶 valA
        if self.icode in (I_RMMOVQ, I_MRMOVQ, I_PUSHQ, I_CALL):
            mem_addr = self.valE
        elif self.icode in (I_POPQ, I_RET):
            mem_addr = self.valA

        if self.icode in (I_RMMOVQ, I_PUSHQ):
            self.write_mem(mem_addr, 8, self.valA)
        elif self.icode == I_CALL:
            self.write_mem(mem_addr, 8, self.valP)  # 压入返回地址 valP
        elif self.icode in (I_MRMOVQ, I_POPQ, I_RET):
            self.valM = self.read_mem(mem_addr, 8)

    def write_back(self):
        """5. 写回阶段：选择写端口 dstE、dstM，将 valE、valM 写回寄存器堆"""
        dstE = RNONE
        dstM = RNONE

        if self.icode == I_CMOV and self.Cnd:
            dstE = self.rB
        elif self.icode in (I_IRMOVQ, I_OPQ):
            dstE = self.rB
        elif self.icode in STACK_OPS:
            dstE = RSP

        if self.icode in (I_MRMOVQ, I_POPQ):
            dstM = self.rA

        # 拦截 RNONE 保护 REG[15]=0；先写 dstE 后写 dstM（popq %rsp 时 valM 覆盖 valE）
        if dstE != RNONE:
            self.REG[dstE] = self.valE
        if dstM != RNONE:
            self.REG[dstM] = self.valM

    def update_pc(self):
        """6. 更新 PC 阶段：在跳转目标 valC、弹出地址 valM 与顺序地址 valP 间三选一"""
        if self.icode == I_CALL or (self.icode == I_JXX and self.Cnd):
            self.PC = self.valC
        elif self.icode == I_RET:
            self.PC = self.valM
        else:
            self.PC = self.valP

    # ---------------- 主循环、快照导出与加载器 ----------------
    def step(self):
        """执行单条指令周期：在取指后与写回后分设异常停机拦截点"""
        self.fetch()
        if self.STAT != AOK:
            return
        self.decode()
        self.execute()
        self.memory_stage()
        self.write_back()
        if self.STAT != AOK:  # 访存 ADR 时已完成本周期写回，停在当前 PC 不执行 update_pc
            return
        self.update_pc()

    def dump_state(self):
        """导出当前周期的 5 项 ISA 状态快照"""
        mem_dump = {}
        for addr in range(0, self.mem_size, 8):
            val = struct.unpack('<q', self.memory[addr:addr + 8])[0]
            if val != 0:
                mem_dump[str(addr)] = val

        state = {
            "CC": dict(self.CC),
            "MEM": mem_dump,
            "PC": self.PC,
            "REG": {
                self.REG_NAMES[k]: self.to_signed64(v)
                for k, v in sorted(self.REG.items())
                if k != RNONE
            },
            "STAT": self.STAT
        }
        self.trace.append(state)

    def load_program(self, file_obj):
        """加载 .yo 机器码至内存，并记录汇编文本供轨迹演示模式输出"""
        listing = {}
        pending_label = {}
        for line in file_obj:
            idx = line.find('|')
            code_part = line[:idx].strip() if idx != -1 else line.strip()
            asm_part = line[idx + 1:].split('#')[0].strip() if idx != -1 else ""
            asm_part = " ".join(asm_part.split())
            if ':' not in code_part:
                continue
            addr_str, data_str = code_part.split(':', 1)
            addr_str, data_str = addr_str.strip(), data_str.strip()
            if not addr_str:
                continue
            addr = int(addr_str, 16)
            if data_str:
                data_bytes = bytes.fromhex(data_str)
                for i, b in enumerate(data_bytes):
                    if 0 <= addr + i < self.mem_size:
                        self.memory[addr + i] = b
                prefix = pending_label.pop(addr, "")
                listing[addr] = f"{prefix} {asm_part}".strip()
            elif asm_part.endswith(':'):
                pending_label[addr] = asm_part
        return listing

    def run(self):
        """评测模式：循环执行并输出 JSON 状态序列"""
        while self.STAT == AOK:
            self.step()
            self.dump_state()
        print(json.dumps(self.trace, indent=4))

    def run_trace(self, listing):
        """演示模式：按周期打印指令轨迹、控制流跳转与寄存器变化"""
        stat_names = {AOK: "AOK", HLT: "HLT", ADR: "ADR", INS: "INS"}
        print(f"{'Step':>4}  {'PC -> Next':<14}  {'Instruction':<34}  State / Control Flow")
        print("-" * 88)
        step_idx = 0
        while self.STAT == AOK:
            pc = self.PC
            asm = listing.get(
                pc,
                f".byte 0x{self.memory[pc]:02x}" if 0 <= pc < self.mem_size else "<out-of-bounds>"
            )
            prev_reg = dict(self.REG)
            self.step()
            step_idx += 1

            notes = []
            if self.STAT == AOK:
                if self.icode == I_CALL:
                    notes.append(f"[call -> 0x{self.PC:03x}]")
                elif self.icode == I_RET:
                    notes.append(f"[ret -> 0x{self.PC:03x}]")
                elif self.icode == I_JXX:
                    tag = "taken" if self.Cnd else "fall-through"
                    notes.append(
                        f"[{tag} -> 0x{self.PC:03x}, ZF={self.CC['ZF']} SF={self.CC['SF']} OF={self.CC['OF']}]"
                    )
                elif self.icode == I_CMOV and self.ifun != COND_ALWAYS:
                    notes.append("[cmov taken]" if self.Cnd else "[cmov skipped]")

            for k, name in self.REG_NAMES.items():
                if prev_reg[k] != self.REG[k]:
                    notes.append(f"%{name}=0x{self.REG[k]:x}")

            if self.STAT != AOK:
                notes.append(f"STAT={stat_names[self.STAT]}")

            arrow = f"0x{pc:03x} -> 0x{self.PC:03x}"
            print(f"{step_idx:>4}  {arrow:<14}  {asm:<34}  {'  '.join(notes)}")

        print("-" * 88)
        rax_u = self.REG[RAX]
        rax_s = self.to_signed64(rax_u)
        print(
            f"Summary: {step_idx} steps | STAT={stat_names[self.STAT]} | "
            f"PC=0x{self.PC:03x} | %rsp=0x{self.REG[RSP]:x} | %rax=0x{rax_u:x} ({rax_s})"
        )


if __name__ == "__main__":
    sim = Y86Simulator()
    if len(sys.argv) > 1:
        with open(sys.argv[1], "r", encoding="utf-8") as f:
            prog_listing = sim.load_program(f)
        sim.run_trace(prog_listing)
    else:
        sim.load_program(sys.stdin)
        sim.run()
