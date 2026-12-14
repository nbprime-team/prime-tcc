#!/usr/bin/env python3
"""Host-side unit tests for calc/main.py's resident-TCC slot logic and the
RT_RET exit-code parser.

Runs WITHOUT a calculator: fake uio/ustruct/hpprime modules are injected
before importing main.py, PRIMETCC_NO_AUTORUN=1 stops the import-time
main() call, and all file traffic goes through an in-memory fake FS.

    python3 tests/test_main_slot.py
"""
import importlib.util
import os
import struct
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
MAIN_PY = os.path.join(os.path.dirname(HERE), 'calc', 'main.py')


# ---- fake modules -------------------------------------------------------
class FakeFS:
    def __init__(self):
        self.files = {}

    def FileIO(self, name, mode='r'):
        return FakeFileIO(self, name, mode)

    def remove(self, name):
        if name in self.files:
            del self.files[name]
        else:
            raise OSError('no such file: ' + name)


class FakeFileIO:
    def __init__(self, fs, name, mode='r'):
        self.fs = fs
        self.name = name
        self.mode = mode
        if 'w' in mode or '+' in mode:
            self.data = bytearray(fs.files.get(name, b''))
        else:
            if name not in fs.files:
                raise OSError(2, 'No such file', name)
            self.data = bytearray(fs.files[name])
        self.pos = 0

    def read(self, n=-1):
        if n < 0:
            n = len(self.data) - self.pos
        b = bytes(self.data[self.pos:self.pos + n])
        self.pos += len(b)
        return b

    def write(self, b):
        self.data[self.pos:self.pos + len(b)] = b
        self.pos += len(b)

    def seek(self, off, whence=0):
        if whence == 0:
            self.pos = off
        elif whence == 1:
            self.pos += off
        elif whence == 2:
            self.pos = len(self.data) + off
        return self.pos

    def tell(self):
        return self.pos

    def close(self):
        if 'w' in self.mode or '+' in self.mode:
            self.fs.files[self.name] = bytes(self.data)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class FakeDbg:
    """debug interface stub: read_mem returns what we planted."""
    def __init__(self):
        self.mem = {}

    def read_mem(self, addr, size):
        b = self.mem.get(addr, b'\x00' * size)
        return b[:size]


class FakeTarget:
    """Flat-memory stand-in for the calculator behind PrimeDebug: firmware
    malloc/free with live-byte accounting, and a "shellcode loader" that
    copies the PT_LOAD segments of the named file out of the fake FS (what
    the real loader does), so ShellcodeElfLoader.load_elf runs unmodified."""
    MEM_BASE = 0x30000000
    HEAP0 = 0x30100000

    def __init__(self, fs, m, size=8 * 1024 * 1024):
        self.fs = fs
        self.m = m
        self.mem = bytearray(size)
        self.next = self.HEAP0
        self.live = {}                       # addr -> size

    def _i(self, a):
        return a - self.MEM_BASE

    def live_bytes(self):
        return sum(self.live.values())

    def write_mem(self, addr, val):
        struct.pack_into('<I', self.mem, self._i(addr), val & 0xFFFFFFFF)

    def write_mem_bytes(self, addr, data):
        self.mem[self._i(addr):self._i(addr) + len(data)] = data

    def read_mem(self, addr, size):
        return bytes(self.mem[self._i(addr):self._i(addr) + size])

    def close(self):
        pass

    def call(self, fn, *args):
        if fn == self.m.ADDR_MALLOC:
            a = self.next
            self.next = (a + args[0] + 7) & ~3
            self.live[a] = args[0]
            return a
        if fn == self.m.ADDR_FREE:
            assert args[0] in self.live, 'free of unknown block 0x%X' % args[0]
            del self.live[args[0]]
            return 0
        if self.read_mem(fn, 4) == b'\x0b\x00\x00\xea':   # shellcode loader
            path_addr, base = args
            raw = self.mem[self._i(path_addr):self._i(path_addr) + 512]
            path = bytes(raw[0::2]).split(b'\x00')[0].decode()
            elf = self.fs.files[path.split('\\')[-1]]
            phoff = struct.unpack_from('<I', elf, 28)[0]
            phent, phnum = struct.unpack_from('<HH', elf, 42)
            for i in range(phnum):
                p_type, p_off, p_vaddr, _, p_filesz, p_memsz = \
                    struct.unpack_from('<IIIIII', elf, phoff + i * phent)
                if p_type == 1:
                    d = self._i(base + p_vaddr)
                    self.mem[d:d + p_filesz] = elf[p_off:p_off + p_filesz]
                    self.mem[d + p_filesz:d + p_memsz] = \
                        b'\x00' * (p_memsz - p_filesz)
            return base + struct.unpack_from('<I', elf, 24)[0]
        raise AssertionError('unexpected call to 0x%X' % fn)


def install_fakes():
    uio = types.ModuleType('uio')
    uio.FileIO = FakeFS().FileIO            # fresh FS per import is fine here
    uio.remove = FakeFS().remove
    sys.modules['uio'] = uio

    ustruct = types.ModuleType('ustruct')
    for n in ('pack', 'pack_into', 'unpack', 'unpack_from', 'calcsize'):
        setattr(ustruct, n, getattr(struct, n))
    sys.modules['ustruct'] = ustruct

    hpprime = types.ModuleType('hpprime')
    hpprime.ticks = lambda: 0
    sys.modules['hpprime'] = hpprime


def load_main():
    spec = importlib.util.spec_from_file_location('calc_main', MAIN_PY)
    m = importlib.util.module_from_spec(spec)
    sys.modules['calc_main'] = m
    spec.loader.exec_module(m)
    return m


# ---- tests --------------------------------------------------------------
PASS = 0


def check(name, ok, detail=''):
    global PASS
    print('%s %-46s %s' % ('OK ' if ok else 'FAIL', name, detail))
    if not ok:
        PASS = 1


def test_rt_ret_parser(m):
    check('parse RT_RET:7', m._parse_rt_ret('x\nRT_RET:7\n') == 7)
    check('parse last RT_RET wins',
          m._parse_rt_ret('RT_RET:1\nRT_RET:2\n') == 2)
    check('parse no marker', m._parse_rt_ret('nothing here') is None)
    check('parse empty digits', m._parse_rt_ret('RT_RET:\n') is None)
    check('parse junk digits', m._parse_rt_ret('RT_RET:abc') is None)
    check('parse embedded', m._parse_rt_ret('aRT_RET:42b') == 42)


def test_slot(m):
    fs = FakeFS()
    m.uio = sys.modules['uio']  # not used; keep import surface stable
    # point main's uio at our fake FS: main.py uses module-global uio
    # -> patch the module attribute with a bound fake FS
    m.uio.FileIO = fs.FileIO
    m.uio.remove = fs.remove

    # A synthetic but well-formed ELF: header + 1 PT_LOAD, so the header
    # comparison and the memory-size computation have something real to see.
    def tiny_elf(memsz, pad):
        ph = struct.pack('<IIIIIIII', 1, 0, 0, 0, 0x100, memsz, 5, 0x1000)
        eh = (b'\x7fELF' + b'\x01\x01\x01' + b'\x00' * 9 +
              struct.pack('<HHIIIIIHHHHHH', 3, 40, 1, 0x40, 52, 0, 0,
                          52, 32, 1, 40, 0, 0))
        return (eh + ph).ljust(0x100, b'\x00') + b'\x00' * pad

    dbg = FakeDbg()
    LA = 0x31001000
    BASE = 0x31010000
    MEMSZ = 0xB5334
    ENTRY = 0x3101B4C0
    LOG = 0x3101C000
    elf = tiny_elf(MEMSZ, 4096)
    fs.files['tcc.elf'] = elf
    FILESZ = len(elf)
    hdr = elf[:52 + 32]
    dbg.mem[LA] = b'\x0b\x00\x00\xea' + b'\x00' * 12
    dbg.mem[BASE] = hdr
    dbg.mem[LOG] = b'PRIMELOG'

    def slot(state=m.SLOT_IDLE, memsz=MEMSZ, filesz=FILESZ, magic=m.SLOT_MAGIC,
             la=LA, base=BASE, entry=ENTRY, log=LOG):
        return struct.pack(m.SLOT_FMT, magic, state, la, base, memsz, filesz,
                           entry, log)

    # 1. no slot -> load fresh
    loader = m.ShellcodeElfLoader(dbg)
    check('slot: missing file -> None', m._slot_load(dbg, loader) is None)

    # 2. valid slot -> reuse
    fs.files[m.TCC_SLOT] = slot()
    got = m._slot_load(dbg, loader)
    check('slot: valid slot reused', got == (ENTRY, LOG))
    check('slot: loader attrs set',
          loader.loader_addr == LA and loader.loaded_elf_base == BASE
          and loader.loaded_elf_size == MEMSZ and loader.loaded_elf_raw == 0)

    # 3. previous run left the slot BUSY (crash/reboot mid-run) -> None
    fs.files[m.TCC_SLOT] = slot(state=m.SLOT_BUSY)
    check('slot: BUSY (crashed run) -> None',
          m._slot_load(dbg, m.ShellcodeElfLoader(dbg)) is None)

    # 4. resident header no longer matches tcc.elf -> None
    fs.files[m.TCC_SLOT] = slot()
    dbg.mem[BASE] = b'\x7fELF' + b'\x00' * 80
    check('slot: resident header mismatch -> None',
          m._slot_load(dbg, m.ShellcodeElfLoader(dbg)) is None)
    dbg.mem[BASE] = hdr

    # 5. stale loader magic -> None
    dbg.mem[LA] = b'\xde\xad\xbe\xef' + b'\x00' * 12
    check('slot: stale loader magic -> None',
          m._slot_load(dbg, m.ShellcodeElfLoader(dbg)) is None)
    dbg.mem[LA] = b'\x0b\x00\x00\xea' + b'\x00' * 12

    # 6. PRIMELOG ring gone -> None
    dbg.mem[LOG] = b'\x00' * 8
    check('slot: PRIMELOG gone -> None',
          m._slot_load(dbg, m.ShellcodeElfLoader(dbg)) is None)
    dbg.mem[LOG] = b'PRIMELOG'

    # 7. old 20-byte slot (pre-fix format) / garbage / bad magic -> None
    fs.files[m.TCC_SLOT] = struct.pack('<IIIII', LA, BASE, FILESZ, ENTRY, LOG)
    check('slot: old 20-byte format -> None',
          m._slot_load(dbg, m.ShellcodeElfLoader(dbg)) is None)
    fs.files[m.TCC_SLOT] = slot(magic=0)
    check('slot: bad magic -> None',
          m._slot_load(dbg, m.ShellcodeElfLoader(dbg)) is None)

    # 8. low addresses rejected
    fs.files[m.TCC_SLOT] = slot(la=1, base=2, entry=4, log=5)
    check('slot: low addresses -> None',
          m._slot_load(dbg, m.ShellcodeElfLoader(dbg)) is None)

    # 9. tcc.elf redeployed: file size or memory size changed -> None
    fs.files[m.TCC_SLOT] = slot(filesz=FILESZ + 4096)
    check('slot: file size changed -> None',
          m._slot_load(dbg, m.ShellcodeElfLoader(dbg)) is None)
    fs.files[m.TCC_SLOT] = slot(memsz=MEMSZ + 8)
    check('slot: memory size changed -> None',
          m._slot_load(dbg, m.ShellcodeElfLoader(dbg)) is None)

    # 10. _slot_save records BOTH sizes (memory image + file) and the state
    loader6 = m.ShellcodeElfLoader(dbg)
    loader6.loader_addr = LA
    loader6.loaded_elf_base = BASE
    loader6.loaded_elf_size = MEMSZ
    loader6.entry_point = ENTRY
    m._slot_save(loader6, LOG, m.SLOT_BUSY)
    check('slot: save writes BUSY slot', fs.files.get(m.TCC_SLOT) ==
          slot(state=m.SLOT_BUSY))
    m._slot_save(loader6, LOG)
    check('slot: save writes IDLE slot', fs.files.get(m.TCC_SLOT) == slot())

    # 11. reset_tcc drops the slot
    m.reset_tcc()
    check('slot: reset_tcc removes file', m.TCC_SLOT not in fs.files)
    m.reset_tcc()   # second call: no file -> graceful


TOP = os.path.dirname(HERE)
TCC_ELF = os.path.join(TOP, 'prebuilt', 'tcc.elf')


def run_tcc_load(m, tgt):
    """The tcc.elf part of compile_and_run(), step for step: reuse the slot
    or load fresh, mark BUSY, (TCC would run here), mark IDLE."""
    loader = m.ShellcodeElfLoader(tgt)
    slot = m._slot_load(tgt, loader)
    if slot is None:
        m._remove_slot()
        assert loader.upload_loader()
        entry, log = loader.load_elf('tcc.elf')
        assert entry, 'load_elf failed'
    else:
        entry, log = slot
    m._slot_save(loader, log, m.SLOT_BUSY, quiet=True)
    m._slot_save(loader, log, m.SLOT_IDLE, quiet=True)
    return slot is not None, entry, log


def test_slot_roundtrip_real_elf(m):
    """Regression for the per-run leak: load the REAL prebuilt tcc.elf
    through load_elf -> _slot_save -> _slot_load.  The old code stored the
    memory-image size but compared it with the file size, so this round
    trip never reused the slot and every run leaked a whole tcc.elf image
    (~0.71 MB)."""
    if not os.path.exists(TCC_ELF):
        check('roundtrip: prebuilt/tcc.elf present', False, TCC_ELF)
        return
    fs = FakeFS()
    m.uio.FileIO = fs.FileIO
    m.uio.remove = fs.remove
    fs.files['tcc.elf'] = open(TCC_ELF, 'rb').read()
    tgt = FakeTarget(fs, m)

    reused, entry, log = run_tcc_load(m, tgt)
    first = tgt.live_bytes()
    check('roundtrip: first run loads fresh', not reused,
          '(%d bytes resident)' % first)
    check('roundtrip: image size = ELF memory size, not file size',
          first >= m.ElfTools.get_elf_memory_size('tcc.elf')
          and first < len(fs.files['tcc.elf']))
    for _ in range(4):
        reused, e2, l2 = run_tcc_load(m, tgt)
        if not reused:
            break
    check('roundtrip: later runs reuse resident tcc.elf',
          reused and (e2, l2) == (entry, log))
    check('roundtrip: 5 runs -> firmware heap unchanged after run 1',
          tgt.live_bytes() == first,
          '(%d -> %d bytes)' % (first, tgt.live_bytes()))

    # a run that never reached its finally (crash) leaves BUSY -> reload
    loader = m.ShellcodeElfLoader(tgt)
    m._slot_load(tgt, loader)
    m._slot_save(loader, log, m.SLOT_BUSY, quiet=True)
    reused, _, _ = run_tcc_load(m, tgt)
    check('roundtrip: BUSY slot after crash -> fresh load', not reused)

    # failed load returns its buffers
    fs.files['code.elf'] = b'not an elf'
    tgt2 = FakeTarget(fs, m)
    ld = m.ShellcodeElfLoader(tgt2)
    ld.upload_loader()
    e, _ = ld.load_elf('code.elf')
    ld.unload()
    check('roundtrip: failed load leaks nothing',
          e == 0 and tgt2.live_bytes() == 0)


def test_logreader_resident_ring(m):
    """The resident tcc.elf keeps ONE PRIMELOG ring across runs and its
    count is cumulative: a reader must start at the current head, never at
    0, or it re-reads the previous run's TCC_DONE and stops early."""
    fs = FakeFS()
    tgt = FakeTarget(fs, m)
    ring = 0x30080000
    RING = 32768

    def emit(s):
        cnt = struct.unpack_from('<I', tgt.mem, tgt._i(ring) + 8)[0]
        for ch in s.encode():
            tgt.mem[tgt._i(ring) + 12 + (cnt % RING)] = ch
            cnt += 1
        struct.pack_into('<I', tgt.mem, tgt._i(ring) + 8, cnt)

    tgt.write_mem_bytes(ring, b'PRIMELOG')
    emit('x' * 40000 + '\nTCC_DONE:0\n')           # previous runs, wrapped
    start = m.LogReader.head(tgt, ring)
    r = m.LogReader(tgt, ring, color_fn=lambda s: None, start=start)
    check('ring: nothing new -> no output', r.process() is None)
    emit('compiling...\n')
    out = r.process() or ''
    check('ring: only this run is read',
          'compiling' in out and 'TCC_DONE' not in out, repr(out[:40]))
    emit('TCC_DONE:3\n')
    check('ring: this run\'s TCC_DONE seen', 'TCC_DONE:3' in (r.process() or ''))
    stale = m.LogReader(tgt, ring, color_fn=lambda s: None, start=0)
    out = stale.process() or ''
    check('ring: reader far behind reads at most one ring', len(out) <= RING)


def test_clear_trace(m):
    fs = FakeFS()
    m.uio.FileIO = fs.FileIO
    m.uio.remove = fs.remove
    for name in ('stage.txt', 'tcc.log', 'crash.log'):
        fs.files[name] = b'stale content from a previous run'
    m._clear_trace_files()
    check('clear: removes stale stage.txt/tcc.log/crash.log',
          all(n not in fs.files for n in ('stage.txt', 'tcc.log', 'crash.log')))
    m._clear_trace_files()          # nothing left -> must be graceful
    check('clear: second call graceful', True)


def test_stale_logs_gate(m):
    fs = FakeFS()
    m.uio.FileIO = fs.FileIO
    m.uio.remove = fs.remove

    # no logs -> proceed
    check('gate: no logs -> proceed', m._handle_stale_logs() is True)

    # logs present, user answers y -> deleted, proceed
    for name in ('stage.txt', 'tcc.log', 'crash.log'):
        fs.files[name] = b'crash trace'
    m.input = lambda p: 'y'
    check('gate: logs + y -> proceed', m._handle_stale_logs() is True)
    check('gate: logs + y -> deleted',
          all(n not in fs.files for n in ('stage.txt', 'tcc.log', 'crash.log')))

    # logs present, user answers n -> kept, abort
    for name in ('stage.txt', 'tcc.log', 'crash.log'):
        fs.files[name] = b'crash trace'
    m.input = lambda p: 'n'
    check('gate: logs + n -> abort', m._handle_stale_logs() is False)
    check('gate: logs + n -> kept',
          all(n in fs.files for n in ('stage.txt', 'tcc.log', 'crash.log')))

    # logs present, input() raises (no interactive console) -> abort, kept
    m.input = lambda p: (_ for _ in ()).throw(OSError('no input'))
    check('gate: logs + input-fail -> abort', m._handle_stale_logs() is False)
    check('gate: logs + input-fail -> kept', 'tcc.log' in fs.files)

    # empty log files -> treated as no logs
    for name in ('stage.txt', 'tcc.log', 'crash.log'):
        fs.files[name] = b''
    check('gate: empty logs -> proceed', m._handle_stale_logs() is True)

    # _trace_logs_exist: detects content
    fs.files['tcc.log'] = b'boom'
    check('gate: detect tcc.log content', m._trace_logs_exist() is True)
    del fs.files['tcc.log']
    check('gate: detect none', m._trace_logs_exist() is False)


def main():
    install_fakes()
    m = load_main()
    print('imported calc/main.py (autorun skipped: PRIMETCC_NO_AUTORUN)')
    test_rt_ret_parser(m)
    test_slot(m)
    test_slot_roundtrip_real_elf(m)
    test_logreader_resident_ring(m)
    test_clear_trace(m)
    test_stale_logs_gate(m)
    print('PASS' if PASS == 0 else 'FAIL')
    sys.exit(PASS)


if __name__ == '__main__':
    main()
