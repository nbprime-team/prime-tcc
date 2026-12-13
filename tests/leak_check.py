#!/usr/bin/env python3
"""leak_check.py -- 固件堆泄漏回归：在 ARM 模拟器里反复“编译+运行”一个
1+1 程序，逐轮统计固件 malloc 的存活字节数。

    python3 tests/leak_check.py [cycles]          # 默认 2 轮，每轮约 1 分钟

环境变量：
    PRIMETCC_PREBUILT  tcc.elf / rt_*.o 所在目录（默认 prebuilt/）
    PRIMETCC_SDK       toolchain 仓库根目录（默认 ../toolchain），取 sdk/include/*.h
    PRIMETCC_LEAK_SRC  换一个不需要按键的程序（如 examples/queens.c）
    PRIMETCC_LEAK_EXPECT  该程序输出里必须出现的子串（默认只要求 RT_RET:0）

与计算器上 main.py 的流程一致：tcc.elf 只加载一次并常驻（tcc.slot 复用），
每轮用 main.py 的同一条命令行重新进入它编译 code.c，再把 code.elf 装到旁边
运行。模拟器的 Firmware.heap 记录每个存活块，因此这里看到的“存活字节”就是
被测代码在真实固件堆上占着不放的量。

判定：第 1 轮之后，每一轮（编译 + 运行）的存活字节增量都必须为 0。
（tcc.elf 映像本身由 main.py 用固件 malloc 分配、此处直接装入模拟内存，
不计入；它的复用由 tests/test_main_slot.py 覆盖。）
"""
import glob
import os
import shutil
import struct
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOP = os.path.dirname(HERE)
PREBUILT = os.environ.get('PRIMETCC_PREBUILT', os.path.join(TOP, 'prebuilt'))
SDK = os.environ.get('PRIMETCC_SDK', os.path.join(TOP, '..', 'toolchain'))
CYCLES = int(sys.argv[1]) if len(sys.argv) > 1 else 2

sys.path.insert(0, HERE)
import emu_arm2                              # noqa: E402
from emu_arm2 import ARMEmu, BASE            # noqa: E402

SRC = b'''#include "prime.h"
int main(void) {
    int a = 1 + 1;
    printf("1+1=%d\\n", a);
    return a == 2 ? 0 : 1;
}
'''
EXPECT = '1+1=2'
if os.environ.get('PRIMETCC_LEAK_SRC'):
    SRC = open(os.environ['PRIMETCC_LEAK_SRC'], 'rb').read()
    EXPECT = os.environ.get('PRIMETCC_LEAK_EXPECT', 'RT_RET:0')
D = 'C:\\DATA\\primetcc.hpappdir'
ARGV = ['tcc', '-nostdlib', '-shared', '-Wl,-e,hp_entry', '-I', D,
        '-o', D + '\\code.elf', D + '\\code.c', D + '\\rt_core.o',
        D + '\\rt_svc.o', D + '\\rt_aeabi.o', D + '\\rt_math.o']
USER_BASE = BASE + 0x200000


def fw(emu, num, *args):
    r = list(args) + [0] * (4 - len(args))
    emu.fw.call(num, r, emu)
    return r[0]


def live(emu):
    return sum(emu.fw.heap.values())


def build_config(emu):
    """与 calc/main.py 的 ConfigBuilder 相同的布局（固件 malloc）。"""
    allocs, ptrs = [], []
    for s in ARGV:
        b = s.encode('latin1') + b'\x00'
        a = fw(emu, 0x10037, (len(b) + 3) & ~3)
        emu.mem[a - BASE:a - BASE + len(b)] = b
        allocs.append(a)
        ptrs.append(a)
    arr = b''.join(struct.pack('<I', p) for p in ptrs)
    arr_a = fw(emu, 0x10037, len(arr))
    emu.mem[arr_a - BASE:arr_a - BASE + len(arr)] = arr
    cfg = struct.pack('<IIIII', 0xD00BC760, len(ARGV), arr_a, 0, 0)
    cfg_a = fw(emu, 0x10037, len(cfg))
    emu.mem[cfg_a - BASE:cfg_a - BASE + len(cfg)] = cfg
    return cfg_a, allocs + [arr_a, cfg_a]


def main():
    work = tempfile.mkdtemp(prefix='primetcc-leak-')
    fake = os.path.join(work, 'primetcc.hpappdir')
    os.makedirs(fake)
    emu_arm2.FAKE_ROOT = fake
    for f in ('rt_core.o', 'rt_svc.o', 'rt_aeabi.o', 'rt_math.o'):
        shutil.copy(os.path.join(PREBUILT, f), fake)
    hdrs = glob.glob(os.path.join(SDK, 'sdk', 'include', '*.h'))
    if not hdrs:
        print('no headers under %s/sdk/include (set PRIMETCC_SDK)' % SDK)
        return 2
    for h in hdrs:
        shutil.copy(h, fake)
    open(os.path.join(fake, 'code.c'), 'wb').write(SRC)
    code_path = os.path.join(fake, 'code.elf')

    emu = ARMEmu()
    tcc_entry = emu.load_elf(open(os.path.join(PREBUILT, 'tcc.elf'), 'rb').read(), BASE)
    tcc_log = emu.find_magic(b'PRIMELOG', BASE)
    state = emu.find_magic(b'PRIMEIN', BASE)

    print('cycle  stage         live_before  live_after    delta')
    per_cycle = []
    for cyc in range(1, CYCLES + 1):
        cyc_start = live(emu)
        # ---- 编译（常驻 tcc.elf，重新进入）
        emu.log_addr, emu.drained = tcc_log, emu.rd32(tcc_log + 8)
        if os.path.exists(code_path):
            os.remove(code_path)
        before = live(emu)
        cfg, allocs = build_config(emu)
        emu.insn_count = 0
        t0 = time.time()
        emu.run(tcc_entry, cfg)
        out = b''.join(emu.out).decode('latin1', 'replace')
        emu.out = []
        for a in reversed(allocs):
            fw(emu, 0x1003a, a)
        print('%-6d compile      %10d  %10d  %+8d  (%.0fs)' % (
            cyc, before, live(emu), live(emu) - before, time.time() - t0))
        if 'TCC_DONE:0' not in out or not os.path.exists(code_path):
            print(out[-3000:])
            print('FAIL: compile did not succeed')
            return 1
        # ---- 运行 code.elf
        entry = emu.load_elf(open(code_path, 'rb').read(), USER_BASE)
        ulog = emu.find_magic(b'PRIMELOG', USER_BASE)
        emu.log_addr, emu.drained = ulog, emu.rd32(ulog + 8)
        before = live(emu)
        emu.insn_count = 0
        ret = emu.run(entry, state, base=USER_BASE)
        out = b''.join(emu.out).decode('latin1', 'replace')
        emu.out = []
        print('%-6d run code.elf %10d  %10d  %+8d  ret=%d' % (
            cyc, before, live(emu), live(emu) - before, ret))
        if EXPECT not in out or 'RT_RET:0' not in out:
            print(out[-2000:])
            print('FAIL: program output wrong')
            return 1
        emu.mem[USER_BASE - BASE:USER_BASE - BASE + 0x100000] = \
            b'\x00' * 0x100000
        per_cycle.append(live(emu) - cyc_start)

    shutil.rmtree(work, ignore_errors=True)
    steady = per_cycle[1:]
    if any(steady):
        print('FAIL: firmware heap grows every cycle: %r bytes' % steady)
        for a, s in sorted(emu.fw.heap.items()):
            print('  live 0x%08X  %d' % (a, s))
        return 1
    print('PASS: no per-cycle firmware heap growth (cycle deltas %r)'
          % per_cycle)
    return 0


if __name__ == '__main__':
    sys.exit(main())
