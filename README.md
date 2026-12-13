# primeTCC

#### TCC (TinyCC) 移植到 HP Prime G1 计算器

> ⚠️ **AI 生成 / 辅助创作：DeepSeek V4.1 Flash**

运行在 **HP Prime G1** 上的 **TinyCC** 0.9.27 移植：TCC 本体交叉编译为单文件 ELF，
由计算器上的 MicroPython 加载器装入内存运行，把用户 C 源码编译成 ARM ELF
（`code.elf`）再加载执行，输出经 PRIMELOG 环形缓冲回显。

## ⚠️ 当前状态：不可构建

源码已按 `Makefile` 期望归位，但**上游从未提交 TCC 源码与其余运行时实现**，
`make all` 必然失败：

```text
make: *** 没有规则可制作目标“obj/tcc.o”，由“tcc.elf” 需求。 停止。
```

**缺失清单、源码疑误标记、补全步骤、待决策 → 全部集中在 [STATUS.md](STATUS.md)。**

## 目录结构

```text
prime-tcc/
├── README.md / STATUS.md / API.md / API_ABI_CONTRACT.md / LICENSE
├── Makefile                    构建（主机侧交叉编译）
│                               C 核心库经 `SDK ?= ../toolchain` 从 toolchain/sdk 引用
├── hp/                         TCC 本体的 Prime 侧支撑（用户程序头已移至 toolchain/sdk）
│   ├── hp_libc.h/.c  hp_vsnprintf.c  hp_svc.s  include/   [缺失]
├── calc/                       计算器端脚本与包元数据（部署源）
│   ├── main.py                 加载器
│   └── moreprint.py  icon.png  primetcc.hpapp / .hpappnote / .hpappprgm
├── src/tinycc-mob/             TCC 源码（含移植补丁）
├── tests/                      仿真与回归脚本（harness.py / emu_arm2.py / restart_check.py …）
├── examples/                   独立示例（8 个 .c）
└── prebuilt/                   预编译产物（集中于此，入库）
    ├── tcc.elf                 TCC 编译器本体
    └── rt_core.o / rt_math.o / rt_svc.o / rt_aeabi.o   运行时与软浮点辅助

primetcc.hpappdir/              构建产物（不入库）：`make deploy` 从 prebuilt/、calc/ 与
                                toolchain/sdk 重新生成；现成可上传包见 GitHub Release v1
```

C 核心库（用户程序头与运行时实现，如 `hp_rt.c`、`hp_gfx.h`）位于
[`../toolchain/sdk/`](../toolchain/sdk/)（唯一权威源）；`Makefile` 的
`RT_CORE_*` 与 `deploy` 均从该目录取用。

构建产物一律输出到 `prebuilt/`（`OUTDIR`），中间产物在 `prebuilt/obj/`
（不入库，见 `.gitignore`）；`make deploy` 从 `prebuilt/`、`calc/` 与 `toolchain/sdk/`
生成 `primetcc.hpappdir/`（该目录整体不入库）。

## 构建

```bash
source ../toolchain/scripts/env.sh   # 提供包装层与 TOOLCHAIN_ROOT
make all                             # 需先补齐 STATUS.md §2 的源码
```

`tcc.elf` 形状：ELF32 `ET_DYN`(PIE)、文本+数据+128KB 栈、156 条 `R_ARM_RELATIVE`
重定位，与 Prime shellcode loader 兼容。

对 TCC 源码的移植补丁（补齐后适用）：

1. `tcc.h`：`HP_PRIME` 启用反斜杠/盘符感知的路径处理（`IS_DIRSEP`/`IS_ABSPATH`）；
2. `arm-gen.c`：`o()` 参数类型 `uint32_t`→`unsigned int`；
3. `arm-link.c`：`R_ARM_V4BX` 归入 `NO_GOTPLT_ENTRY`；
4. `tccrun.c`：sigaction 赋值加类型转换。

## 安装到计算器

现成的完整包发布在 **GitHub Release `v1`**（资产 `primetcc.hpappdir.zip`），解压后即
`primetcc.hpappdir/`，整个目录拷入计算器 `C:\DATA\`：

```bash
gh release download v1 -R nbprime-team/prime-tcc -p 'primetcc.hpappdir.zip' -D .
unzip -o primetcc.hpappdir.zip      # -> primetcc.hpappdir/
```

也可以在本地生成（产物已入库时无需先 `make all`）：

```bash
make deploy                         # -> primetcc.hpappdir/（整体不入库）
```

在 Python 应用中 `import main`（或按**清除**金刚键自动运行）。目录内平铺 `tcc.elf`、
`main.py`、`rt_*.o`、`prime.h`、`hp_*.h`；`code.c`/`code.elf` 在运行时生成，
`tcc.slot` 记录常驻 TCC 地址。

## 已知限制

- **TCC 自身用 -O0 构建**：`tcc.o` 在 -O1/-O2 下预定义阶段报
  `struct/union/enum already defined`；
- **结构体不能按值传参/返回**：TCC-ARM 的 struct-by-value 有缺陷，一律用指针；
- **TCC-ARM 无原生浮点**：软浮点运行时正确，但不识别 `1.5f` 之类常量细节；
- **禁用尾调用优化**：`rt_core.o` 用 `-fno-optimize-sibling-calls`；尾调用配合固件
  SVC 的返回机制（svc 从栈弹 lr）会让执行流错乱；
- **回调必须走 `hp_icall2`**：TCC 生成的代码不保留 r4–r11（AAPCS 违例），
  GCC 运行时调用 TCC 函数指针前须经 `hp_icall2` 保存/恢复寄存器——
  详见 [API_ABI_CONTRACT.md](API_ABI_CONTRACT.md) §2。

## 测试

示例在 `examples/`（清单见 [examples/readme.md](examples/readme.md)）。真机崩溃排查：

- **PRIMELOG**：`main.py` 彩色回显，崩溃重启后 TCC 阶段输出持久化在 `tcc.log`；
- **crash.log 分层**：demo 写 S1–S21，`hp_entry` 退出写 E1，`main.py` 收尾写 M1–M4；
  重启后再 `import main` 会显示 `last crash.log step`。

## 固件接口

### 内存：每轮"编译+运行"后固件堆应回到同一水位

此前"每轮编译+运行后自由内存减少约 0.71MB"（跑几次后固件堆耗尽、计算器
崩溃）的根因已定位并修复：

| # | 位置 | 每轮泄漏 | 原因 |
|---|---|---|---|
| 1 | `calc/main.py` `tcc.slot` | **742,904 B**（tcc.elf 映像 742,212 + 加载器 692） | 槽里存的是**内存映像**大小（`max p_vaddr+p_memsz` = 742,196），复用时却与**磁盘文件**大小（867,452，含调试信息）比较，永不相等 → 槽从未复用，每轮重新 malloc 一份 tcc.elf，旧的因常驻输入钩子而永不释放 |
| 2 | `toolchain/sdk/src/hp_rt.c` `hp_entry` | **16,464 B** | 每次运行 malloc 16KB+64 的程序栈，退出时从不释放（注释里写着"接受每次运行 16KB 的固件 heap 开销"） |
| 3 | `toolchain/sdk/src/hp_libc.c` `hp_log_write` | 1 个固件文件句柄 | `tcc.log` 句柄存在 static 里永不关闭；旧流程下每份被遗弃的 tcc.elf 映像各占一个 |

修复后：tcc.elf 只在首次（或槽失效时）加载一次；槽里同时记录内存映像大小与
文件大小，并校验常驻映像的 ELF 头与磁盘文件一致；本轮开始前把槽标为 BUSY、
`main.py` 收尾时改回 IDLE——上一轮崩溃/重启没走到收尾，下次就重新加载而不是
跳进已回到固件堆的旧内存。程序栈在 `hp_entry` 切回 debug 栈后校验并释放；
`tcc.log` 每轮编译打开、结束即关闭。

因为 tcc.elf 现在真正常驻，它的 PRIMELOG 环计数跨运行累计：`LogReader` 必须从
本轮开始前的 head 读起，否则会读到上一轮的 `TCC_DONE` 而提前收工（已修复）。

验证：`python3 tests/test_main_slot.py`（含真实 tcc.elf 的 load→save→load 往返，
5 轮后固件堆不增长）与 `python3 tests/leak_check.py`（模拟器里反复编译+运行
1+1，每轮存活字节增量必须为 0）。

局限：计算器在两次运行**之间**被复位且 RAM 内容恰好保留时，槽校验可能误通过；
怀疑常驻映像损坏时在 Python 里执行 `main.reset_tcc()`。重新部署不同的 tcc.elf
时旧映像会留到下次复位（一次性，不是每轮）。

## 相关文档

| 文件 | 内容 |
|---|---|
| [STATUS.md](STATUS.md) | **未完成集中**：缺失源码、源码疑误、补全步骤、待决策 |
| [API_ABI_CONTRACT.md](API_ABI_CONTRACT.md) | TCC 与 PC gcc 的 C API/ABI 统一契约与实测验证 |
| [API.md](API.md) | 用户程序 API 速查 |
| [examples/readme.md](examples/readme.md) | 示例清单与验证顺序 |
| [../toolchain/README.md](../toolchain/README.md) | 交叉工具链 |
| [../toolchain/sdk/](../toolchain/sdk/) | C 核心库（头与实现） |
| [../toolchain/examples/api-probe/](../toolchain/examples/api-probe/) | 接口示例：API/ABI 探针 |
