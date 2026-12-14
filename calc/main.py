import ustruct as struct
import uio
import hpprime

SOURCE_FILE = ""
SOURCE_TEXT = ""
AUTO_RUN = False

try:
    from moreprint import p_log, p_warning, p_error, p_pass, p_out
except Exception:
    def p_log(text):
        print(text)
    def p_warning(text):
        print(text)
    def p_error(text):
        print(text)
    def p_pass(text):
        print(text)
    def p_out(text):
        print(text)

def decode_bytes(b):
    try:
        return b.decode("utf-8")
    except Exception:
        return "".join(chr(x) for x in b)

def _safe_text(s):
    out = ""
    for ch in str(s):
        o = ord(ch)
        if o < 32 or o == 127:
            out += " "
        else:
            out += ch
    out = out.strip()
    if len(out) > 160:
        out = out[:160]
    return out

def _err_text(e):
    try:
        a = getattr(e, "args", None)
        if a:
            return _safe_text(a[0])
    except Exception:
        pass
    try:
        return _safe_text(e)
    except Exception:
        return "error"

class PrimeDebug:
    def __init__(self, filename="debug", quiet=False):
        try:
            self.f = uio.FileIO("debug")
        except Exception:
            self.f = open(filename, "rb")
        if not quiet:
            p_log("[+] Debug interface opened.")

    def close(self):
        if self.f:
            self.f.close()

    def write_mem(self, addr, val):
        self.f.write(struct.pack("<III", 1, addr, val))

    def read_mem(self, addr, size):
        self.f.write(struct.pack("<III", 0, addr, 0))
        return self.f.read(size)

    def call(self, func_addr, *args):
        arg_count = len(args)
        fmt = "<III" + "I" * arg_count
        buf = bytearray(struct.calcsize(fmt))
        struct.pack_into(fmt, buf, 0, 2, func_addr, arg_count, *args)
        self.f.write(buf)
        return struct.unpack_from("<I", buf, 0)[0]

    def write_mem_bytes(self, addr, data):
        pad_len = (4 - (len(data) % 4)) % 4
        data += b"\x00" * pad_len
        for i in range(0, len(data), 4):
            val = struct.unpack("<I", data[i:i + 4])[0]
            self.write_mem(addr + i, val)

BASE = 0x307FBCAC

def get_addr(int_id):
    return BASE + 0xC * (int_id - 0x10000)

ADDR_MALLOC = get_addr(0x10037)
ADDR_FREE = get_addr(0x1003A)
ADDR_WREMOVE = get_addr(0x10274)

class ElfTools:
    @staticmethod
    def get_elf_memory_size(filename):
        required_size = 0
        try:
            with uio.FileIO(filename, "rb") as f:
                ehdr = f.read(52)
                if len(ehdr) < 52 or ehdr[0:4] != b"\x7fELF":
                    p_error("[-] Invalid ELF header")
                    return 0
                e_phoff = struct.unpack_from("<I", ehdr, 28)[0]
                e_phentsize = struct.unpack_from("<H", ehdr, 42)[0]
                e_phnum = struct.unpack_from("<H", ehdr, 44)[0]
                f.seek(e_phoff)
                for i in range(e_phnum):
                    ph = f.read(e_phentsize)
                    p_type = struct.unpack_from("<I", ph, 0)[0]
                    p_vaddr = struct.unpack_from("<I", ph, 8)[0]
                    p_memsz = struct.unpack_from("<I", ph, 20)[0]
                    if p_type == 1:
                        end = p_vaddr + p_memsz
                        if end > required_size:
                            required_size = end
        except Exception as e:
            p_error("[-] Error parsing ELF: " + _err_text(e))
            return 0
        return (required_size + 3) & ~3

    @staticmethod
    def patch_shared_relocs(filename):
        try:
            with uio.FileIO(filename, "rb") as f:
                ehdr = f.read(52)
                if len(ehdr) < 52 or ehdr[0:4] != b"\x7fELF":
                    return 0
                e_phoff = struct.unpack_from("<I", ehdr, 28)[0]
                e_phentsize = struct.unpack_from("<H", ehdr, 42)[0]
                e_phnum = struct.unpack_from("<H", ehdr, 44)[0]
                loads = []
                dyn_off = None
                f.seek(e_phoff)
                for _ in range(e_phnum):
                    ph = f.read(e_phentsize)
                    p_type = struct.unpack_from("<I", ph, 0)[0]
                    p_off = struct.unpack_from("<I", ph, 4)[0]
                    p_vaddr = struct.unpack_from("<I", ph, 8)[0]
                    p_filesz = struct.unpack_from("<I", ph, 16)[0]
                    p_memsz = struct.unpack_from("<I", ph, 20)[0]
                    if p_type == 1:
                        loads.append((p_vaddr, p_off, p_memsz))
                    elif p_type == 2:
                        dyn_off = p_off
                if dyn_off is None:
                    return 0
                f.seek(dyn_off)
                dyn = f.read(256)
                tags = {}
                for j in range(0, len(dyn) - 7, 8):
                    tag, val = struct.unpack_from("<II", dyn, j)
                    if tag == 0:
                        break
                    tags[tag] = val
                if 17 not in tags or 18 not in tags or 6 not in tags:
                    return 0
                rel_off, rel_sz = tags[17], tags[18]
                sym_off = tags[6]
                syment = tags.get(11, 16)
        except Exception as e:
            p_warning("[!] reloc scan failed: " + _err_text(e))
            return 0

        def vma2file(v):
            for p_vaddr, p_off, p_memsz in loads:
                if p_vaddr <= v < p_vaddr + p_memsz:
                    return v - p_vaddr + p_off
            return None

        patched = 0
        updates = []
        try:
            with uio.FileIO(filename, "rb") as f:
                f.seek(rel_off)
                rel = f.read(rel_sz)
            for i in range(rel_sz // 8):
                r_off, r_info = struct.unpack_from("<II", rel, i * 8)
                rtype = r_info & 0xFF
                idx = r_info >> 8
                if rtype == 23 or idx == 0:
                    continue
                if rtype not in (2, 3):
                    p_warning("[!] unhandled reloc type %d at 0x%06X"
                              % (rtype, r_off))
                    continue
                with uio.FileIO(filename, "rb") as f:
                    f.seek(sym_off + idx * syment + 4)
                    st_value = struct.unpack("<I", f.read(4))[0]
                wpos = vma2file(r_off)
                if wpos is None:
                    continue
                with uio.FileIO(filename, "rb") as f:
                    f.seek(wpos)
                    word = struct.unpack("<I", f.read(4))[0]
                updates.append((rel_off + i * 8,
                                struct.pack("<II", r_off,
                                            (r_info & 0xFFFFFF00) | 23)))
                updates.append((wpos,
                                struct.pack("<I",
                                            (word + st_value) & 0xFFFFFFFF)))
                patched += 1
            if patched:
                try:
                    with uio.FileIO(filename, "r+b") as f:
                        for pos, blob in updates:
                            f.seek(pos)
                            f.write(blob)
                except Exception:
                    with uio.FileIO(filename, "rb") as f:
                        buf = bytearray(f.read())
                    for pos, blob in updates:
                        buf[pos:pos + len(blob)] = blob
                    with uio.FileIO(filename, "wb") as f:
                        f.write(buf)
        except Exception as e:
            p_error("[-] reloc patch failed: " + _err_text(e))
            return 0
        if patched:
            p_log("[*] fixed %d global-symbol reference(s) "
                  "(ABS32 -> RELATIVE)" % patched)
        return patched

    @staticmethod
    def find_magic_addr(filename, magic, loaded_base):
        try:
            with uio.FileIO(filename, "rb") as f:
                ehdr = f.read(52)
                if len(ehdr) < 52 or ehdr[0:4] != b"\x7fELF":
                    return 0
                e_phoff = struct.unpack_from("<I", ehdr, 28)[0]
                e_phentsize = struct.unpack_from("<H", ehdr, 42)[0]
                e_phnum = struct.unpack_from("<H", ehdr, 44)[0]
                f.seek(e_phoff)
                segs = []
                for i in range(e_phnum):
                    ph = f.read(e_phentsize)
                    if len(ph) < e_phentsize:
                        break
                    p_type = struct.unpack_from("<I", ph, 0)[0]
                    if p_type == 1:
                        segs.append((struct.unpack_from("<I", ph, 4)[0],
                                     struct.unpack_from("<I", ph, 8)[0],
                                     struct.unpack_from("<I", ph, 16)[0]))

                f.seek(0)
                pos = 0
                carry = b""
                while True:
                    chunk = f.read(4096)
                    if not chunk:
                        return 0
                    window = carry + chunk
                    base_pos = pos - len(carry)
                    idx = window.find(magic)
                    if idx >= 0:
                        abs_off = base_pos + idx
                        for (p_off, p_vaddr, p_filesz) in segs:
                            if p_off <= abs_off < p_off + p_filesz:
                                return loaded_base + p_vaddr + (abs_off - p_off)
                        return 0
                    carry = window[-7:]
                    pos += len(chunk)
        except Exception as e:
            p_error("[-] find_magic: " + _err_text(e))
            return 0

    @staticmethod
    def find_primerlog_addr(filename, loaded_base):
        return ElfTools.find_magic_addr(filename, b"PRIMELOG", loaded_base)
class ShellcodeElfLoader:
    def __init__(self, dbg):
        self.dbg = dbg
        self.loader_addr = 0
        self.loaded_elf_base = 0
        self.loaded_elf_raw = 0
        self.loaded_elf_size = 0
        self.entry_point = 0
        self.loader_code = (
            b"\x0b\x00\x00\xea\x04\x00\x2d\xe5\x04\xe0\x2d\xe5\x6f\x02\x01\xef\x04\x00\x2d\xe5\x04\xe0\x2d\xe5\xca\x00\x01\xef\x04\x00\x2d\xe5\x04\xe0\x2d\xe5\xd4\x00\x01\xef\x04\x00\x2d\xe5\x04\xe0\x2d\xe5"
            b"\xcf\x00\x01\xef\x68\x32\x9f\xe5\xf0\x4f\x2d\xe9\x03\x30\x8f\xe0\x00\x20\xa0\xe1\x01\x60\xa0\xe1\x03\x00\x93\xe8\x64\xd0\x4d\xe2\x04\x00\x8d\xe5\xb8\x10\xcd\xe1\x02\x00\xa0\xe1\x04\x10\x8d\xe2"
            b"\xe7\xff\xff\xeb\x00\x40\x50\xe2\x73\x00\x00\x0a\x04\x30\xa0\xe1\x01\x20\xa0\xe3\x34\x10\xa0\xe3\x2c\x00\x8d\xe2\xe6\xff\xff\xeb\x01\x00\x50\xe3\x6a\x00\x00\x1a\xbc\x22\xdd\xe1\x14\x32\x9f\xe5"
            b"\x03\x00\x52\xe1\x66\x00\x00\x1a\x48\x10\x9d\xe5\x00\x20\xa0\xe3\x04\x00\xa0\xe1\xdf\xff\xff\xeb\xb8\x35\xdd\xe1\x00\x00\x53\xe3\x78\x00\x00\x0a\x00\x50\xa0\xe3\x05\x70\xa0\xe1\x0c\xa0\x8d\xe2"
            b"\x04\x00\x00\xea\xb8\x35\xdd\xe1\x02\x00\x5b\xe3\x14\x70\x9d\x05\x05\x00\x53\xe1\x19\x00\x00\xda\x04\x30\xa0\xe1\x01\x20\xa0\xe3\x20\x10\xa0\xe3\x0a\x00\xa0\xe1\xcb\xff\xff\xeb\x0c\xb0\x9d\xe5"
            b"\x01\x50\x85\xe2\x01\x00\x5b\xe3\xf1\xff\xff\x1a\x1c\x30\x9d\xe5\x14\x80\x9d\xe5\x48\x90\x9d\xe5\x00\x00\x53\xe3\x08\x80\x86\xe0\x85\x92\x89\xe0\x4b\x00\x00\x1a\x20\x20\x9d\xe5\x03\x00\x52\xe1"
            b"\x55\x00\x00\x8a\x09\x10\xa0\xe1\x00\x20\xa0\xe3\x04\x00\xa0\xe1\xbc\xff\xff\xeb\xb8\x35\xdd\xe1\x05\x00\x53\xe1\xe5\xff\xff\xca\x04\x00\xa0\xe1\xb1\xff\xff\xeb\x00\x00\x57\xe3\x2f\x00\x00\x0a"
            b"\x07\x30\x96\xe7\x07\x70\x86\xe0\x00\x00\x53\xe3\x2b\x00\x00\x0a\x00\x20\xa0\xe3\x08\xc0\xa0\xe3\x02\x00\xa0\xe1\x02\xe0\xa0\xe1\x11\x00\x53\xe3\x04\xe0\x97\x05\x04\x00\x00\x0a\x12\x00\x53\xe3"
            b"\x04\x00\x97\x05\x01\x00\x00\x0a\x13\x00\x53\xe3\x04\xc0\x97\x05\x08\x30\xb7\xe5\x01\x20\x82\xe2\x00\x00\x53\xe3\x64\x00\x52\x13\x01\x10\xa0\x13\x00\x10\xa0\x03\xf0\xff\xff\x1a\x00\x00\x5e\xe3"
            b"\x00\x00\x50\x13\x15\x00\x00\x0a\x00\x00\x5c\xe3\x08\xc0\xa0\x03\x0c\x00\x50\xe1\x11\x00\x00\x3a\x0c\x00\x40\xe0\x00\x00\x5c\xe1\x01\x10\x81\xe2\xfb\xff\xff\x9a\x00\x00\x51\xe3\x0b\x00\x00\x0a"
            b"\x81\x11\x86\xe0\x0e\x30\x86\xe0\x0e\x10\x81\xe0\x04\x20\xd3\xe5\x08\x30\x83\xe2\x17\x00\x52\xe3\x08\x00\x13\x05\x00\x20\x96\x07\x02\x20\x86\x00\x00\x20\x86\x07\x01\x00\x53\xe1\xf6\xff\xff\x1a"
            b"\x00\x30\xa0\xe3\x7e\xff\x17\xee\xfd\xff\xff\x1a\x9a\x3f\x07\xee\x15\x3f\x07\xee\x44\x30\x9d\xe5\x03\x00\x86\xe0\x64\xd0\x8d\xe2\xf0\x8f\xbd\xe8\x04\x00\xa0\xe1\x74\xff\xff\xeb\x00\x00\xa0\xe3"
            b"\x64\xd0\x8d\xe2\xf0\x8f\xbd\xe8\x10\x10\x9d\xe5\x00\x20\xa0\xe3\x04\x00\xa0\xe1\x73\xff\xff\xeb\x1c\x20\x9d\xe5\x04\x30\xa0\xe1\x0b\x10\xa0\xe1\x08\x00\xa0\xe1\x6b\xff\xff\xeb\x1c\x30\x9d\xe5"
            b"\x20\x20\x9d\xe5\x03\x00\x52\xe1\xa9\xff\xff\x9a\x03\x30\x88\xe0\x02\x80\x88\xe0\x00\x20\xa0\xe3\x01\x20\xc3\xe4\x08\x00\x53\xe1\xfc\xff\xff\x1a\xa2\xff\xff\xea\x04\x00\xa0\xe1\x5b\xff\xff\xeb"
            b"\xda\xff\xff\xea\x68\x02\x00\x00\x7f\x45\x00\x00\x72\x00\x62\x00\x00\x00"
        )

    def upload_loader(self):
        size = len(self.loader_code)
        if size == 0:
            p_error("[!] loader_code is empty!")
            return False
        p_log("[*] Allocating loader shellcode ({} bytes)...".format(size))
        self.loader_addr = self.dbg.call(ADDR_MALLOC, (size + 3) & ~3)
        if self.loader_addr == 0:
            p_error("[-] Malloc failed for loader")
            return False
        self.dbg.write_mem_bytes(self.loader_addr, self.loader_code)
        return True

    def load_elf(self, filename):
        mem_size = ElfTools.get_elf_memory_size(filename)
        p_log("[*] ELF requires memory: {} bytes".format(mem_size))
        if mem_size == 0:
            return 0, 0
        self.loaded_elf_size = mem_size

        raw = self.dbg.call(ADDR_MALLOC, mem_size + 16)
        if raw == 0:
            p_error("[-] Target malloc failed")
            return 0, 0
        self.loaded_elf_raw = raw
        self.loaded_elf_base = (raw + 15) & ~7
        p_log("[*] Allocated Target Memory at: 0x{:08X} (raw 0x{:08X}, 8-aligned)".format(
            self.loaded_elf_base, raw))
        path_bytes = str_to_utf16le_bytes("C:\\DATA\\primetcc.hpappdir\\" + filename)
        path_addr = self.dbg.call(ADDR_MALLOC, len(path_bytes))
        if path_addr == 0:
            p_error("[-] Target malloc failed (path)")
            self.free_image()
            return 0, 0
        self.dbg.write_mem_bytes(path_addr, path_bytes)
        try:
            self.entry_point = self.dbg.call(self.loader_addr, path_addr,
                                             self.loaded_elf_base)
            p_log("[+] Shellcode returned Entry Point: 0x{:08X}".format(self.entry_point))
            if self.entry_point == 0 or self.entry_point < 0x30000000:
                p_error("[-] Loading failed")
                self.free_image()
                return 0, 0

            log_addr = ElfTools.find_primerlog_addr(filename, self.loaded_elf_base)
            p_log("[+] PRIMELOG ring at: 0x{:08X}".format(log_addr))
            return self.entry_point, log_addr
        finally:
            if path_addr:
                self.dbg.call(ADDR_FREE, path_addr)

    def free_image(self):
        if self.loaded_elf_raw:
            self.dbg.call(ADDR_FREE, self.loaded_elf_raw)
            self.loaded_elf_raw = 0
            self.loaded_elf_base = 0

    def unload(self):
        self.free_image()
        if self.loader_addr:
            self.dbg.call(ADDR_FREE, self.loader_addr)
            self.loader_addr = 0

def str_to_utf16le_bytes(s):
    res = bytearray()
    for ch in s:
        val = ord(ch)
        res.append(val & 0xFF)
        res.append((val >> 8) & 0xFF)
    res.append(0)
    res.append(0)
    return bytes(res)

class LogReader:
    def __init__(self, dbg, log_addr, color_fn=p_log, classify=False, start=0):
        self.dbg = dbg
        self.addr = log_addr
        self.local = start
        self.ring = 32768
        self.pend = ""
        self.color_fn = color_fn
        self.classify = classify

    @staticmethod
    def head(dbg, log_addr):
        if not log_addr:
            return 0
        return struct.unpack("<I", dbg.read_mem(log_addr + 8, 4))[0]

    def process(self):
        if not self.addr:
            return
        head = LogReader.head(self.dbg, self.addr)
        if head < self.local:
            self.local = head
        if head - self.local > self.ring:
            self.local = head - self.ring
        if head > self.local:
            n = head - self.local
            pos = self.local % self.ring
            take = min(n, self.ring - pos)
            chunk = self.dbg.read_mem(self.addr + 12 + pos, take)
            if n > take:
                chunk += self.dbg.read_mem(self.addr + 12, n - take)
            txt = None
            try:
                txt = chunk.decode("utf-8", "ignore")
            except Exception:
                txt = str(chunk)

            self.pend += txt
            while "\n" in self.pend:
                line, self.pend = self.pend.split("\n", 1)
                if not line:
                    continue
                try:
                    if self.classify:
                        low = line.lower()
                        if "error" in low:
                            p_error(line)
                        elif "warning" in low:
                            p_warning(line)
                        else:
                            self.color_fn(line)
                    else:
                        self.color_fn(line)
                except Exception:
                    print(line)
            self.local = head
            return txt
        return None

CONFIG_MAGIC = 0xD00BC760
RING = 32768

INPUT_ENABLE = True

class ConfigBuilder:
    def __init__(self, dbg):
        self.dbg = dbg
        self.allocations = []

    def _str(self, s):
        b = s.encode("utf-8") + b"\x00"
        size = (len(b) + 3) & ~3
        addr = self.dbg.call(ADDR_MALLOC, size)
        self.dbg.write_mem_bytes(addr, b)
        self.allocations.append(addr)
        return addr

    def build(self, argv):
        ptrs = [self._str(a) for a in argv]
        arr = b"".join(struct.pack("<I", p) for p in ptrs)
        arr_addr = self.dbg.call(ADDR_MALLOC, len(arr))
        self.dbg.write_mem_bytes(arr_addr, arr)
        self.allocations.append(arr_addr)
        cfg = struct.pack("<IIIII", CONFIG_MAGIC, len(argv), arr_addr, 0, 0)
        cfg_addr = self.dbg.call(ADDR_MALLOC, len(cfg))
        self.dbg.write_mem_bytes(cfg_addr, cfg)
        self.allocations.append(cfg_addr)
        return cfg_addr

    def free_all(self):
        for a in reversed(self.allocations):
            self.dbg.call(ADDR_FREE, a)
        self.allocations = []

def _parse_rt_ret(text):
    i = text.rfind("RT_RET:")
    if i < 0:
        return None
    j = i + len("RT_RET:")
    num = ""
    while j < len(text) and text[j].isdigit():
        num += text[j]
        j += 1
    try:
        return int(num) if num else None
    except Exception:
        return None

TCC_SLOT = "tcc.slot"
SLOT_MAGIC = 0x32534354
SLOT_FMT = "<IIIIIIII"
SLOT_LEN = 32
SLOT_IDLE = 0
SLOT_BUSY = 1
LOADER_MAGIC = b"\x0b\x00\x00\xea"

def _tcc_file_size():
    try:
        with uio.FileIO("tcc.elf", "rb") as f:
            f.seek(0, 2)
            return f.tell()
    except Exception:
        return 0

def _tcc_elf_header():
    try:
        with uio.FileIO("tcc.elf", "rb") as f:
            ehdr = f.read(52)
            if len(ehdr) < 52 or ehdr[0:4] != b"\x7fELF":
                return b""
            e_phoff = struct.unpack_from("<I", ehdr, 28)[0]
            e_phentsize = struct.unpack_from("<H", ehdr, 42)[0]
            e_phnum = struct.unpack_from("<H", ehdr, 44)[0]
            n = min(e_phoff + e_phentsize * e_phnum, 512)
            f.seek(0)
            return f.read(n)
    except Exception:
        return b""

def _slot_load(dbg, loader):
    try:
        with uio.FileIO(TCC_SLOT, "rb") as f:
            b = f.read(SLOT_LEN)
    except Exception:
        return None
    try:
        if len(b) < SLOT_LEN:
            why = "old slot format"
        else:
            (magic, state, la, base, mem_size, file_size, entry,
             log_addr) = struct.unpack(SLOT_FMT, b)
            why = None
            if magic != SLOT_MAGIC:
                why = "bad slot magic"
            elif state != SLOT_IDLE:
                why = "previous run did not finish (crash/restart?)"
            elif min(la, base, entry, log_addr) < 0x30000000:
                why = "bad addresses"
            elif (file_size != _tcc_file_size() or
                  mem_size != ElfTools.get_elf_memory_size("tcc.elf")):
                why = "tcc.elf on disk changed"
            elif dbg.read_mem(la, 4) != LOADER_MAGIC:
                why = "loader shellcode gone"
            else:
                hdr = _tcc_elf_header()
                if not hdr or dbg.read_mem(base, len(hdr)) != hdr:
                    why = "resident image does not match tcc.elf"
                elif dbg.read_mem(log_addr, 8) != b"PRIMELOG":
                    why = "PRIMELOG ring gone"
        if why:
            p_log("[*] tcc.slot not reused (%s); loading tcc.elf" % why)
            return None
        loader.loader_addr = la
        loader.loaded_elf_raw = 0
        loader.loaded_elf_base = base
        loader.loaded_elf_size = mem_size
        loader.entry_point = entry
        p_log("[+] reusing resident tcc.elf at 0x{:08X} (tcc.slot)".format(base))
        return entry, log_addr
    except Exception as e:
        p_warning("[!] tcc.slot unusable (" + _err_text(e) +
                  "); reloading tcc.elf")
        return None

def _slot_save(loader, log_addr, state=SLOT_IDLE, quiet=False):
    try:
        b = struct.pack(SLOT_FMT, SLOT_MAGIC, state, loader.loader_addr,
                        loader.loaded_elf_base, loader.loaded_elf_size,
                        _tcc_file_size(), loader.entry_point, log_addr)
        with uio.FileIO(TCC_SLOT, "wb") as f:
            f.write(b)
        if not quiet:
            p_log("[+] tcc.slot saved (tcc.elf stays resident)")
        return True
    except Exception as e:
        p_warning("[!] could not write tcc.slot: " + _err_text(e))
        return False

def _remove_slot(dbg=None):
    return _remove_file(TCC_SLOT, dbg)

def reset_tcc():
    if _remove_slot():
        p_log("[+] tcc.slot removed; next run reloads tcc.elf")
    else:
        p_log("[!] no tcc.slot to remove")

TRACE_DIR = "C:\\DATA\\primetcc.hpappdir"

def _open_file_dbg():
    try:
        return PrimeDebug(quiet=True)
    except Exception:
        return None

def _delete_path(path, dbg):
    b = str_to_utf16le_bytes(path)
    p = dbg.call(ADDR_MALLOC, (len(b) + 3) & ~3)
    if not p:
        return False
    try:
        dbg.write_mem_bytes(p, b)
        return dbg.call(ADDR_WREMOVE, p) == 0
    finally:
        try:
            dbg.call(ADDR_FREE, p)
        except Exception:
            pass

def _delete_name(name, dbg):
    for p in (TRACE_DIR + "\\" + name, name):
        try:
            if _delete_path(p, dbg):
                return True
        except Exception:
            pass
    return False

def _remove_file(name, dbg=None):
    if dbg is not None:
        if _delete_name(name, dbg):
            return True
    else:
        d = _open_file_dbg()
        if d is not None:
            try:
                if _delete_name(name, d):
                    return True
            finally:
                try:
                    d.close()
                except Exception:
                    pass
    for p in (TRACE_DIR + "\\" + name, name):
        try:
            uio.remove(p)
            return True
        except Exception:
            pass
    return False

def _append_trace(line):
    for path in (TRACE_DIR + "\\crash.log", "crash.log"):
        try:
            with uio.FileIO(path, "ab") as f:
                f.write(line)
            return
        except Exception:
            pass
    try:
        with uio.FileIO(TRACE_DIR + "\\crash.log", "rb") as f:
            old = f.read()
        with uio.FileIO(TRACE_DIR + "\\crash.log", "wb") as f:
            f.write(old + line)
    except Exception:
        pass

def _clear_trace_files(dbg=None):
    d = dbg
    own = False
    if d is None:
        d = _open_file_dbg()
        own = d is not None
    try:
        _remove_file("stage.txt", d)
        _remove_file("tcc.log", d)
        _remove_file("crash.log", d)
    finally:
        if own:
            try:
                d.close()
            except Exception:
                pass

def _read_any(name):
    for p in (TRACE_DIR + "\\" + name, name):
        try:
            with uio.FileIO(p, "rb") as f:
                return f.read()
        except Exception:
            pass
    return b""

def _trace_logs_exist():
    have = False
    st = _read_any("stage.txt")
    if st:
        have = True
        p_log("--- previous stage marker: %s ---" % decode_bytes(st).strip())
    prev = _read_any("tcc.log")
    if prev:
        have = True
        p_warning("--- previous tcc.log (crash trace) ---")
        p_warning(decode_bytes(prev))
        p_log("--- end previous log ---")

    cr = _read_any("crash.log")
    if cr:
        have = True
        p_warning("--- last crash.log step: %s ---" %
                  decode_bytes(cr).strip())
    return have

def _handle_stale_logs():
    if not _trace_logs_exist():
        return True
    p_warning("[!] The previous run did not finish cleanly; the program")
    p_warning("    will NOT be recompiled until the trace logs are cleared.")
    try:
        ans = input("[?] Delete trace logs and compile? [y/N]: ")
    except Exception:
        ans = ""
    if ans.strip().lower().startswith("y"):
        _clear_trace_files()
        p_pass("[+] trace logs deleted; compiling now")
        return True
    p_log("[-] trace logs kept; not compiling.  Fix the program, re-run,")
    p_log("    and answer y to clear the logs (the logs stay readable).")
    return False

def tcc_argv(extra=None):
    argv = [
        "tcc",
        "-nostdlib", "-shared", "-Wl,-e,hp_entry",
        "-I", "C:\\DATA\\primetcc.hpappdir",
    ]
    if extra:
        argv.extend(extra)
    argv.extend([
        "-o", "C:\\DATA\\primetcc.hpappdir\\code.elf",
        "C:\\DATA\\primetcc.hpappdir\\code.c",
        "C:\\DATA\\primetcc.hpappdir\\rt_core.o",
        "C:\\DATA\\primetcc.hpappdir\\rt_svc.o",
        "C:\\DATA\\primetcc.hpappdir\\rt_aeabi.o",
        "C:\\DATA\\primetcc.hpappdir\\rt_math.o",
    ])
    return argv

def _read_source(source_text, source_file):
    if source_text is not None:
        return source_text
    if source_file is not None:
        try:
            with uio.FileIO(source_file, "rb") as f:
                return decode_bytes(f.read())
        except Exception:
            p_error("[-] cannot open " + _safe_text(source_file))
            return None
    try:
        with uio.FileIO("main.py", "rb") as f:
            txt = decode_bytes(f.read())
    except Exception:
        p_error("[-] cannot open main.py")
        return None
    start = txt.rfind("/* PRIME-C-CODE-BEGIN */")
    end = txt.rfind("/* PRIME-C-CODE-END */")
    if start < 0 or end < 0:
        p_error("[-] no PRIME-C-CODE markers found")
        return None
    return txt[start + len("/* PRIME-C-CODE-BEGIN */"):end]

def compile_and_run(source_text=None, source_file=None, extra=None):
    p_log("--- primetcc: TCC on HP Prime ---")

    if not _handle_stale_logs():
        return

    code = _read_source(source_text, source_file)
    if code is None:
        return
    if not code.strip():
        p_error("[-] source is empty")
        return

    dbg = None
    loader = None
    loader2 = None
    cfg_b = None
    _run_ok = False
    _prog_started = False
    _prog_ok = False
    _tcc_running = False
    _slot_busy = False
    _slot_log_addr = 0
    STEP = "init"
    try:
        STEP = "write code.c"
        with uio.FileIO("code.c", "wb") as f:
            f.write(code.encode("utf-8"))

        p_log("[*] source written to code.c")

        STEP = "debug interface"
        dbg = PrimeDebug()

        _remove_file("code.elf", dbg)
        STEP = "load tcc.elf"

        loader = ShellcodeElfLoader(dbg)
        slot = _slot_load(dbg, loader)
        if slot is not None:
            entry, log_addr = slot
        else:
            _remove_slot(dbg)
            if not loader.upload_loader():
                return
            entry, log_addr = loader.load_elf("tcc.elf")
            if not entry:
                p_error("[-] failed to load tcc.elf")
                loader.unload()
                return

        _slot_log_addr = log_addr
        _slot_busy = _slot_save(loader, log_addr, SLOT_BUSY,
                                quiet=slot is not None)

        STEP = "run TCC"
        cfg_b = ConfigBuilder(dbg)
        cfg_addr = cfg_b.build(tcc_argv(extra))
        p_log("[*] starting TCC...")

        log_start = LogReader.head(dbg, log_addr)

        _tcc_running = True
        ret = dbg.call(entry, cfg_addr, 0)
        p_log("[+] entry returned: 0x{:08X}".format(ret))
        reader = LogReader(dbg, log_addr, color_fn=p_log, classify=True,
                           start=log_start)
        t0 = hpprime.ticks()
        exit_code = None
        text = ""
        p_log("[*] streaming TCC output...")
        while True:
            chunk = reader.process()
            if chunk:
                text += chunk
                i = text.find("TCC_DONE:")
                if i >= 0:
                    rest = text[i + len("TCC_DONE:"):]
                    num = ""
                    for c in rest:
                        if c.isdigit():
                            num += c
                        else:
                            break
                    try:
                        exit_code = int(num) if num else 0
                    except Exception:
                        exit_code = 0
                    _tcc_running = False
                    break
            if hpprime.ticks() - t0 > 120000:
                p_warning("\n[!] timeout waiting for TCC")
                break
            t = hpprime.ticks()
            while hpprime.ticks() - t < 20:
                pass
        if reader.pend.strip():
            try:
                reader.color_fn(reader.pend)
            except Exception:
                print(reader.pend)
        fin = "\n[+] TCC finished, exit code: {}".format(exit_code)
        if exit_code == 0:
            p_pass(fin)
        else:
            p_error(fin)
        if cfg_b:
            cfg_b.free_all()

        if exit_code is None:
            p_error("[-] TCC did not finish (timeout); aborting")
            return
        if exit_code != 0:
            p_error("[-] compilation failed; not running any program")
            return
        try:
            with uio.FileIO("code.elf", "rb") as f:
                f.read(4)
            exists = True
        except Exception:
            exists = False
        if not exists:
            p_error("[-] code.elf was not produced; TCC failed")
            return

        ElfTools.patch_shared_relocs("code.elf")

        STEP = "load code.elf"
        loader2 = ShellcodeElfLoader(dbg)
        if not loader2.upload_loader():
            return
        entry2, log_addr2 = loader2.load_elf("code.elf")
        if not entry2:
            p_error("[-] failed to load code.elf")
            return

        state_addr = ElfTools.find_magic_addr("tcc.elf", b"PRIMEIN",
                                              loader.loaded_elf_base)
        if state_addr == 0:
            p_error("[-] PRIMEIN input state not found in tcc.elf; "
                    "cannot install input hook")
            return
        if not INPUT_ENABLE:
            p_warning("[!] INPUT_ENABLE=False: running WITHOUT the input "
                      "hook (isolation test -- calc keys must still work)")
            state_addr = 0
        STEP = "run user program"
        p_log("[*] running user program (input state 0x{:08X})..."
              .format(state_addr))
        reader2 = LogReader(dbg, log_addr2, color_fn=p_out, classify=False)
        _prog_started = True
        ret2 = dbg.call(entry2, state_addr, 0)

        _prog_ok = True
        _append_trace(b"M0 python-regained r0=0x%08X\n" % (ret2 & 0xFFFFFFFF))

        tail = ""
        for _ in range(16):
            chunk = reader2.process()
            if chunk:
                tail += chunk
            else:
                break
        if reader2.pend.strip():
            try:
                reader2.color_fn(reader2.pend)
            except Exception:
                print(reader2.pend)
        tail += reader2.pend

        real_ret = _parse_rt_ret(tail)
        if real_ret is not None:
            retline = "\n[+] user program returned: {} (RT_RET; debug interface said 0x{:08X})".format(
                real_ret, ret2)
            ok_code = real_ret
        else:
            retline = "\n[+] user program returned: 0x{:08X} (debug interface; no RT_RET seen)".format(ret2)
            ok_code = ret2
        if ok_code == 0:
            p_pass(retline)
        else:
            p_error(retline)

        try:
            loader2.unload()
            p_log("[+] code.elf freed (resident input hook)")
        except Exception as e:
            p_warning("[!] unload failed: " + _err_text(e))
        _run_ok = True
    except KeyboardInterrupt:
        p_warning("\n[!] Interrupted")
    except Exception as e:
        p_error("[!!] " + STEP + ": " + _err_text(e))
    finally:
        if not _prog_ok:
            _append_trace(b"M1 entering-finally\n")
        if cfg_b is not None:
            try:
                cfg_b.free_all()
            except Exception:
                pass
        if not _prog_ok:
            _append_trace(b"M2 cfg-freed\n")

        if loader2 is not None and (_prog_ok or not _prog_started):
            try:
                loader2.unload()
            except Exception:
                pass

        if _slot_busy and not _tcc_running and loader is not None:
            _slot_save(loader, _slot_log_addr, SLOT_IDLE, quiet=True)
        if not _prog_ok:
            _append_trace(b"M3 tcc-kept-resident\n")

        if _run_ok:
            _clear_trace_files(dbg)
        elif _prog_ok:
            _remove_file("crash.log", dbg)
        if dbg is not None:
            try:
                dbg.close()
            except Exception:
                pass
        if not _prog_ok:
            _append_trace(b"M4 dbg-closed\n")
        p_pass("--- done ---")

def _local_file(path):
    p = path.replace("/", "\\")
    i = p.rfind("\\")
    if i >= 0:
        p = p[i + 1:]
    return p

def compile_file(path, extra=None):
    return compile_and_run(source_file=_local_file(path), extra=extra)

def compile_text(text, extra=None):
    return compile_and_run(source_text=text, extra=extra)

def run_file(path):
    return compile_file(path)

def run_default():
    if SOURCE_TEXT:
        return compile_text(SOURCE_TEXT)
    if SOURCE_FILE:
        return compile_file(SOURCE_FILE)
    return compile_and_run()

def _shell_run(args):
    if args and args[0] == "-run":
        args = args[1:]
    src = None
    extra = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "-o":
            i += 2
            continue
        if a in ("-I", "-D", "-U", "-L", "-l"):
            extra.append(a)
            if i + 1 < len(args):
                extra.append(args[i + 1])
                i += 1
        elif a.startswith("-"):
            extra.append(a)
        elif src is None:
            src = a
        else:
            extra.append(a)
        i += 1
    if src is None:
        p_error("[-] usage: tcc -run file.c")
        return
    compile_file(src, extra)

def _shell_command(line):
    parts = line.split()
    cmd = parts[0].lower()
    if cmd in ("exit", "quit"):
        return False
    if cmd in ("clear", "cls"):
        try:
            hpprime.eval('print()')
        except Exception:
            pass
        return True
    if cmd == "help":
        p_log("tcc -run file.c")
        p_log("run file.c")
        p_log("run")
        p_log("reset")
        p_log("clear")
        p_log("exit")
        return True
    if cmd == "reset":
        reset_tcc()
        return True
    if cmd == "run":
        if len(parts) > 1:
            compile_file(parts[1])
        else:
            run_default()
        return True
    if cmd == "tcc":
        _shell_run(parts[1:])
        return True
    if cmd.endswith(".c"):
        compile_file(cmd)
        return True
    p_error("[-] unknown command: " + cmd)
    return True

def shell():
    p_log("primetcc shell")
    while True:
        try:
            line = input("tcc> ")
        except KeyboardInterrupt:
            p_log("")
            continue
        except EOFError:
            break
        line = line.strip()
        if not line:
            continue
        try:
            if not _shell_command(line):
                break
        except KeyboardInterrupt:
            p_warning("[!] interrupted")
        except Exception as e:
            p_error("[!!] " + _err_text(e))
    p_log("bye")

def main():
    try:
        hpprime.eval('print()')
    except Exception:
        pass
    if AUTO_RUN:
        run_default()
    shell()

_AUTORUN = True
try:
    import os as _os0
    if _os0.environ.get("PRIMETCC_NO_AUTORUN"):
        _AUTORUN = False
except Exception:
    pass

if _AUTORUN:
    main()

"""

/* PRIME-C-CODE-BEGIN */
#include "prime.h"

int main(void) {
    return 0;
}
/* PRIME-C-CODE-END */

"""
