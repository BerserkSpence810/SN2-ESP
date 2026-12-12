import ctypes
import json
import math
import os
import struct
import sys
import threading
import time

try:
    import pymem
    import pymem.process
except ImportError:
    sys.exit("pymem is missing. Run:  pip install -r requirements.txt")

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "config.json")
VERSION = "1.0.0"

DEFAULT_CONFIG = {
    "process_hint": "Subnautica2",
    "include_parents": [
        "UWEWorldPopResourceBaseActor",
        "BP_SN2DynamicResourceDestructibleParent_C",
        "BP_BasePickupItem_C"
    ],
    "include": [],
    "exclude": ["Proxy", "DataStorage", "Spawner", "Manager"],
    "show_deposits": True,
    "show_nodes": True,
    "show_pickups": True,
    "max_distance_m": 300,
    "nearest_count": 10,
    "scan_interval_s": 1.5,
    "colors": {
        "Titanium": "#c8c8c8", "Copper": "#ff8c3a", "Quartz": "#9fe7ff",
        "Gold": "#ffd700", "Silver": "#f0f0f0", "Lithium": "#b28cff",
        "Lead": "#9a9ab5", "Sulfur": "#f4f442", "Salt": "#ffffff",
        "Celestine": "#6fb6ff", "Fulgurite": "#ff6ad5", "Medigel": "#ff5a5a",
        "Rotsac": "#a0ff5a", "Default": "#39ff88"
    }
}

TYPE_CLASSES = {"Class", "ScriptStruct", "BlueprintGeneratedClass",
                "WidgetBlueprintGeneratedClass", "AnimBlueprintGeneratedClass",
                "UserDefinedStruct", "DynamicClass"}


def _plain_log(msg):
    print(msg)


log = _plain_log


def set_logger(fn):
    global log
    log = fn


def load_config():
    if not os.path.exists(CONFIG_PATH):
        save_config(DEFAULT_CONFIG)
    with open(CONFIG_PATH) as f:
        cfg = json.load(f)
    for k, v in DEFAULT_CONFIG.items():
        cfg.setdefault(k, v)
    return cfg


def save_config(cfg):
    with open(CONFIG_PATH, "w") as f:
        json.dump(cfg, f, indent=2)


def valid(p):
    return 0x10000 < p < 0x7FFFFFFFFFFF and (p & 7) == 0


class Mem:
    def __init__(self, hint):
        self.pid, self.exe = self._find(hint)
        self.pm = pymem.Pymem()
        self.pm.open_process_from_id(self.pid)
        mod = pymem.process.module_from_name(self.pm.process_handle, self.exe)
        self.base = mod.lpBaseOfDll
        log(f"[+] attached to {self.exe} (pid {self.pid}) base 0x{self.base:X}")

    @staticmethod
    def _find(hint):
        best = None
        for p in pymem.process.list_processes():
            name = p.szExeFile.decode(errors="ignore")
            low = name.lower()
            if hint.lower() in low and low.endswith(".exe"):
                score = 2 if "shipping" in low else 1
                if best is None or score > best[0]:
                    best = (score, p.th32ProcessID, name)
        if not best:
            sys.exit(f"[-] Game not running (no process with '{hint}' in its name). "
                     "Load into your save first.")
        return best[1], best[2]

    def read(self, a, n):
        try:
            return self.pm.read_bytes(a, n)
        except Exception:
            return b""

    def u64(self, a):
        b = self.read(a, 8)
        return struct.unpack("<Q", b)[0] if len(b) == 8 else 0

    def u32(self, a):
        b = self.read(a, 4)
        return struct.unpack("<I", b)[0] if len(b) == 4 else 0

    def i32(self, a):
        b = self.read(a, 4)
        return struct.unpack("<i", b)[0] if len(b) == 4 else 0

    def u16(self, a):
        b = self.read(a, 2)
        return struct.unpack("<H", b)[0] if len(b) == 2 else 0

    def f32(self, a):
        b = self.read(a, 4)
        return struct.unpack("<f", b)[0] if len(b) == 4 else 0.0

    def sections(self, flag):
        e = self.u32(self.base + 0x3C)
        nt = self.base + e
        n = self.u16(nt + 6)
        opt = self.u16(nt + 0x14)
        sec = nt + 0x18 + opt
        out = []
        for i in range(n):
            h = self.read(sec + i * 40, 40)
            if len(h) != 40:
                continue
            name = h[:8].rstrip(b"\0").decode(errors="ignore")
            vsize, va = struct.unpack_from("<II", h, 8)
            chars = struct.unpack_from("<I", h, 36)[0]
            if chars & flag:
                out.append((name, self.base + va, vsize))
        return out

    def writable_sections(self):
        return self.sections(0x80000000)

    def dump_region(self, addr, size, step=0x100000):
        size &= ~7
        out = bytearray(size)
        good = 0
        for o in range(0, size, step):
            n = min(step, size - o)
            b = self.read(addr + o, n)
            if len(b) == n:
                out[o:o + n] = b
                good += n
                continue
            for po in range(o, o + n, 0x1000):
                pn = min(0x1000, size - po)
                pb = self.read(addr + po, pn)
                if len(pb) == pn:
                    out[po:po + pn] = pb
                    good += pn
        return bytes(out), good


GOBJ_LAYOUTS = [
    ("UE4.21-5.7 default", 0x00, 0x10, 0x14, 0x18, 0x1C),
    ("UE5.7 variant",      0x10, 0x20, 0x24, 0x04, 0x08),
    ("UE5.8 dev",          0x00, 0x0C, 0x08, 0x14, 0x10),
    ("Back4Blood",         0x10, 0x00, 0x04, 0x08, 0x0C),
    ("Multiversus",        0x18, 0x10, 0x00, 0x14, 0x20),
    ("MindsEye",           0x18, 0x00, 0x14, 0x10, 0x04),
]


class UE:
    def __init__(self, m):
        self.m = m
        self._names = {}
        self._chains = {}
        self._props = {}
        self.types = {}
        self.all_types = []
        self.worlds = set()
        self.actors_off = None
        self.regions = []
        for name, va, size in m.writable_sections():
            buf, good = m.dump_region(va, size)
            self.regions.append((name, va, buf))
            log(f"    section {name:<8} exe+0x{va - m.base:X} size 0x{size:X} "
                  f"read {100 * good // max(size, 1)}%")
        self._find_gobjects()
        self._find_uobject_layout()
        self._find_gnames()
        self._find_name_offset()
        self._index()
        self._calibrate()
        self._find_gworld()
        self.regions = None

    def readable(self, p):
        return 0x10000 < p < 0x7FFFFFFFFFFF and len(self.m.read(p, 8)) == 8


    def _find_gobjects(self):
        log("[*] searching GObjects (Dumper-7 layouts)...")
        for sname, va, buf in self.regions:
            d = memoryview(buf).cast("i")
            n = len(d)
            for lname, oo, om, on, omc, onc in GOBJ_LAYOUTS:
                om4, on4, omc4, onc4 = om // 4, on // 4, omc // 4, onc // 4
                span = (max(oo + 8, om + 4, on + 4, omc + 4, onc + 4) + 3) // 4
                for j in range(0, n - span):
                    nc = d[j + onc4]
                    if nc < 1 or nc > 0x14:
                        continue
                    mc = d[j + omc4]
                    if mc < 6 or mc > 0x5FF or nc > mc:
                        continue
                    mx, num = d[j + om4], d[j + on4]
                    if num <= 0x800 or mx <= 0x10000 or num > mx or mx % 0x10:
                        continue
                    per = mx // mc
                    if per % 0x10 or per < 0x8000 or per > 0x80000:
                        continue
                    if num // per + 1 != nc or mx // per != mc:
                        continue
                    objs = struct.unpack_from("<Q", buf, j * 4 + oo)[0]
                    if not self.readable(objs):
                        continue
                    raw = self.m.read(objs, nc * 8)
                    if len(raw) != nc * 8:
                        continue
                    chunks = struct.unpack(f"<{nc}Q", raw)
                    if not all(self.readable(c) for c in chunks):
                        continue
                    self.gobj = va + j * 4
                    self.L_OBJ, self.L_NUM = oo, on
                    self.per_chunk = per
                    log(f"[+] GObjects  exe+0x{self.gobj - self.m.base:X} layout '{lname}' "
                          f"num={num} max={mx} per_chunk=0x{per:X}")
                    self._find_item_layout(chunks[0])
                    return
        raise RuntimeError("GObjects not found (no Dumper-7 layout matched)")

    def _find_item_layout(self, chunk0):
        first = self.m.read(chunk0, 0x80)
        q = lambda o: struct.unpack_from("<Q", first, o)[0]
        self.I_OFF = next((i for i in range(0, 0x20, 4) if self.readable(q(i))), None)
        if self.I_OFF is None:
            raise RuntimeError("FUObjectItem object pointer not found")
        self.I_SIZE = None
        for i in range(self.I_OFF + 8, 0x39, 4):
            j = i * 2 - self.I_OFF
            if j + 8 > len(first):
                break
            a, b = q(i), q(j)
            if self.readable(a) and self.readable(self.m.u64(a)) and \
                    self.readable(b) and self.readable(self.m.u64(b)):
                self.I_SIZE = i - self.I_OFF
                break
        if not self.I_SIZE:
            raise RuntimeError("FUObjectItem size not found")
        log(f"[+] FUObjectItem: object at +0x{self.I_OFF:X}, size 0x{self.I_SIZE:X}")

    def num_objects(self):
        return self.m.i32(self.gobj + self.L_NUM)

    def obj_at(self, idx):
        m = self.m
        chunks = m.u64(self.gobj + self.L_OBJ)
        chunk = m.u64(chunks + (idx // self.per_chunk) * 8)
        return m.u64(chunk + (idx % self.per_chunk) * self.I_SIZE + self.I_OFF)

    def objects(self):
        m = self.m
        chunks = m.u64(self.gobj + self.L_OBJ)
        num = self.num_objects()
        for c in range((num + self.per_chunk - 1) // self.per_chunk):
            chunk = m.u64(chunks + c * 8)
            cnt = min(self.per_chunk, num - c * self.per_chunk)
            raw = m.read(chunk, cnt * self.I_SIZE)
            if len(raw) != cnt * self.I_SIZE:
                continue
            for k in range(cnt):
                o = struct.unpack_from("<Q", raw, k * self.I_SIZE + self.I_OFF)[0]
                if valid(o):
                    yield o


    def _find_uobject_layout(self):
        m = self.m
        a, b = self.obj_at(0x55), self.obj_at(0x123)
        self.O_INDEX = next((o for o in range(8, 0x40, 4)
                             if m.i32(a + o) == 0x55 and m.i32(b + o) == 0x123), None)
        self.O_CLASS = None
        for o in range(8, 0x48, 8):
            if self.O_INDEX is not None and o <= self.O_INDEX < o + 8:
                continue
            ca, cb = a, b
            for _ in range(16):
                na, nb = m.u64(ca + o), m.u64(cb + o)
                if not (self.readable(na) and self.readable(nb)):
                    break
                if na == ca and nb == cb:
                    self.O_CLASS = o
                    break
                ca, cb = na, nb
            if self.O_CLASS is not None:
                break
        if self.O_INDEX is None or self.O_CLASS is None:
            raise RuntimeError(f"UObject layout not found (index={self.O_INDEX}, class={self.O_CLASS})")
        log(f"[+] UObject: Index +0x{self.O_INDEX:X}, Class +0x{self.O_CLASS:X}")


    def _find_gnames(self):
        log("[*] searching GNames...")
        for sname, va, buf in self.regions:
            q = memoryview(buf).cast("Q")
            n = len(q)
            for k in range(n - 2):
                v = q[k]
                for cur, start, cur_off in ((v & 0xFFFFFFFF, k + 1, 0), (v >> 32, k + 2, 4)):
                    if not 1 <= cur <= 0x10000 or start + cur + 1 >= n:
                        continue
                    if not valid(q[start]):
                        continue
                    if not all(valid(q[start + i]) for i in range(cur + 1)):
                        continue
                    if q[start + cur + 1] != 0:
                        continue
                    if self._try_namepool(va + k * 8 + cur_off, va + start * 8, q[start]):
                        return
        raise RuntimeError("GNames not found")

    def _try_namepool(self, cur_addr, blocks_addr, block0):
        blk = self.m.read(block0, 0x1000)
        if len(blk) != 0x1000:
            return False
        s = blk.find(b"None")
        if s < 0 or s > 0x10 or blk.find(b"CoreUObj") < 0:
            return False
        str_off = s
        hdr_off = 4 if str_off == 6 else 0
        p = str_off + 4
        for _ in range(4):
            if blk[p + str_off:p + str_off + 4] == b"Byte":
                break
            p += 1
        else:
            return False
        h = struct.unpack_from("<H", blk, p + hdr_off)[0]
        shift = 0
        while h != 12 and shift < 16:
            h >>= 1
            shift += 1
        if shift >= 16:
            return False
        self.N_CUR, self.N_BLOCKS = cur_addr, blocks_addr
        self.N_STR, self.N_HDR, self.N_SHIFT = str_off, hdr_off, shift
        self.N_STRIDE = 2 if str_off == 2 else 4
        self.N_BITS = 16
        log(f"[+] GNames    exe+0x{blocks_addr - self.m.base:X} (blocks), "
              f"header 0x{hdr_off:X} string 0x{str_off:X} stride {self.N_STRIDE} "
              f"len-shift {shift}")
        return True

    def fname(self, idx, number=0):
        s = self._names.get(idx)
        if s is None:
            m = self.m
            block = m.u64(self.N_BLOCKS + (idx >> self.N_BITS) * 8)
            entry = block + (idx & ((1 << self.N_BITS) - 1)) * self.N_STRIDE
            h = m.u16(entry + self.N_HDR)
            wide, ln = h & 1, h >> self.N_SHIFT
            if not valid(block) or ln <= 0 or ln > 1024:
                s = f"<bad:{idx}>"
            else:
                raw = m.read(entry + self.N_STR, ln * (2 if wide else 1))
                s = raw.decode("utf-16-le" if wide else "latin-1", errors="ignore")
            self._names[idx] = s
        return f"{s}_{number - 1}" if number else s

    def _find_name_offset(self):
        m = self.m
        skip = {0, 4, self.O_CLASS, self.O_CLASS + 4, self.O_INDEX}
        firsts = [self.obj_at(i) for i in range(16)]
        self.O_NAME = None
        for o in range(8, 0x48, 4):
            if o in skip:
                continue
            if any(self.fname(m.u32(f + o)) == "/Script/CoreUObject" for f in firsts if valid(f)):
                self.O_NAME = o
                break
        if self.O_NAME is None:
            raise RuntimeError("UObject name offset not found")

        cur = m.i32(self.N_CUR)
        num = self.num_objects()
        hi = 0
        for i in range(max(0, num - 4096), num):
            o = self.obj_at(i)
            if valid(o):
                hi = max(hi, m.u32(o + self.O_NAME))
        for bits in range(14, 24):
            if (hi >> bits) == cur:
                self.N_BITS = bits
                break
        self._names.clear()
        log(f"[+] UObject: Name +0x{self.O_NAME:X}; name block bits {self.N_BITS}")

    def cls(self, obj):
        return self.m.u64(obj + self.O_CLASS)

    def obj_name(self, obj):
        b = self.m.read(obj + self.O_NAME, 8)
        if len(b) != 8:
            return "<none>"
        idx, num = struct.unpack("<II", b)
        return self.fname(idx, num)

    def _index(self):
        log("[*] indexing objects (a few seconds)...")
        cls_names = {}
        for o in self.objects():
            c = self.cls(o)
            cn = cls_names.get(c)
            if cn is None:
                cn = cls_names[c] = self.obj_name(c) if valid(c) else ""
            if cn in TYPE_CLASSES:
                n = self.obj_name(o)
                self.all_types.append((o, n, cn))
                self.types.setdefault(n, o)
            elif cn == "World":
                if not self.obj_name(o).startswith("Default__"):
                    self.worlds.add(o)
        log(f"[+] {len(self.all_types)} classes/structs, {len(self.worlds)} world(s)")


    def _calibrate(self):
        m, t = self.m, self.types
        need = ["Struct", "Field", "Class", "Guid", "Vector", "Color", "Actor"]
        missing = [x for x in need if x not in t]
        if missing:
            raise RuntimeError(f"core types missing: {missing}")

        self.SUPER = next((o for o in range(0x28, 0x90, 8)
                           if m.u64(t["Struct"] + o) == t["Field"]
                           and m.u64(t["Class"] + o) == t["Struct"]), None)
        if self.SUPER is None:
            raise RuntimeError("UStruct.SuperStruct not found")

        self.CHILD = self.F_NAME = None
        for co in range(self.SUPER + 8, 0x98, 8):
            ga, va_ = m.u64(t["Guid"] + co), m.u64(t["Vector"] + co)
            if not (self.readable(ga) and self.readable(va_)):
                continue
            for no in range(8, 0x48, 4):
                if self.fname(m.u32(ga + no)) in ("A", "D") and \
                        self.fname(m.u32(va_ + no)) in ("X", "Z"):
                    self.CHILD, self.F_NAME = co, no
                    break
            if self.CHILD:
                break
        if self.CHILD is None:
            raise RuntimeError("UStruct.ChildProperties / FField.Name not found")
        ga = m.u64(t["Guid"] + self.CHILD)
        first = self.fname(m.u32(ga + self.F_NAME))
        want = "B" if first == "A" else "C"
        self.F_NEXT = next((o for o in range(8, 0x50, 8)
                            if o != self.F_NAME and self.readable(m.u64(ga + o))
                            and self.fname(m.u32(m.u64(ga + o) + self.F_NAME)) == want), None)
        if self.F_NEXT is None:
            raise RuntimeError("FField.Next not found")

        def member(st, name):
            p = m.u64(t[st] + self.CHILD)
            for _ in range(64):
                if not valid(p):
                    return 0
                if self.fname(m.u32(p + self.F_NAME)) == name:
                    return p
                p = m.u64(p + self.F_NEXT)
            return 0
        cg, gb, gc = member("Color", "G"), member("Guid", "B"), member("Guid", "C")
        self.F_OFF = next((o for o in range(0x20, 0x90, 4)
                           if m.i32(cg + o) == 1 and m.i32(gb + o) == 4 and m.i32(gc + o) == 8), None)
        if self.F_OFF is None:
            raise RuntimeError("FProperty.Offset_Internal not found")
        log(f"[+] UStruct: Super +0x{self.SUPER:X}, ChildProperties +0x{self.CHILD:X}; "
              f"FField: Next +0x{self.F_NEXT:X}, Name +0x{self.F_NAME:X}; "
              f"FProperty.Offset +0x{self.F_OFF:X}")
        self._camera_layout()

    def _camera_layout(self):
        self.POV = self.sprop("CameraCacheEntry", "POV")
        self.LOC = self.sprop("MinimalViewInfo", "Location")
        self.ROT = self.sprop("MinimalViewInfo", "Rotation")
        self.FOV = self.sprop("MinimalViewInfo", "FOV")
        self.double = (self.ROT - self.LOC) == 24
        log(f"[+] vectors are {'double' if self.double else 'float'}")

    def prop(self, st, name):
        key = (st, name)
        if key in self._props:
            return self._props[key]
        m, s = self.m, st
        for _ in range(64):
            if not valid(s):
                break
            p = m.u64(s + self.CHILD)
            for _ in range(4096):
                if not valid(p):
                    break
                if self.fname(m.u32(p + self.F_NAME)) == name:
                    off = m.i32(p + self.F_OFF)
                    self._props[key] = off
                    return off
                p = m.u64(p + self.F_NEXT)
            s = m.u64(s + self.SUPER)
        raise KeyError(f"property '{name}' not found")

    def oprop(self, obj, name):
        return self.prop(self.cls(obj), name)

    def sprop(self, sname, name):
        return self.prop(self.types[sname], name)

    def chain(self, cls):
        c = self._chains.get(cls)
        if c is None:
            c, s = [], cls
            for _ in range(64):
                if not valid(s):
                    break
                c.append(self.obj_name(s))
                s = self.m.u64(s + self.SUPER)
            self._chains[cls] = c
        return c

    def is_actor(self, obj):
        return "Actor" in self.chain(self.cls(obj))

    def read_vec(self, a):
        n = 24 if self.double else 12
        b = self.m.read(a, n)
        if len(b) != n:
            return None
        return struct.unpack("<3d" if self.double else "<3f", b)


    def _find_gworld(self):
        cands = []
        for sname, va, buf in self.regions:
            for i, v in enumerate(memoryview(buf).cast("Q")):
                if v in self.worlds:
                    cands.append(va + i * 8)
        for c in cands:
            w = self.m.u64(c)
            try:
                if valid(self.m.u64(w + self.oprop(w, "OwningGameInstance"))):
                    self.gworld = c
                    break
            except KeyError:
                continue
        else:
            if not cands:
                raise RuntimeError("GWorld not found - load into a save first")
            self.gworld = cands[0]
        log(f"[+] GWorld    exe+0x{self.gworld - self.m.base:X}")

    def level_actors_off(self, lvl):
        if self.actors_off is not None:
            return self.actors_off
        m = self.m
        for off in range(0x28, 0x400, 8):
            data, num, mx = m.u64(lvl + off), m.i32(lvl + off + 8), m.i32(lvl + off + 12)
            if not (valid(data) and 0 < num <= mx < 2_000_000):
                continue
            raw = m.read(data, min(num, 16) * 8)
            ptrs = [p for p in struct.unpack(f"<{len(raw) // 8}Q", raw) if p]
            if ptrs and all(valid(p) and self.is_actor(p) for p in ptrs):
                self.actors_off = off
                log(f"[+] ULevel.Actors 0x{off:X}")
                return off
        return None

    def levels(self):
        m = self.m
        world = m.u64(self.gworld)
        if not valid(world):
            return []
        out = {m.u64(world + self.oprop(world, "PersistentLevel"))}
        lo = self.oprop(world, "Levels")
        data, n = m.u64(world + lo), m.i32(world + lo + 8)
        if valid(data) and 0 < n < 10000:
            raw = m.read(data, n * 8)
            if len(raw) == n * 8:
                out.update(struct.unpack(f"<{n}Q", raw))
        return [l for l in out if valid(l)]

    def level_actor_ptrs(self, lvl):
        off = self.level_actors_off(lvl)
        if off is None:
            return []
        m = self.m
        data, n = m.u64(lvl + off), m.i32(lvl + off + 8)
        if not valid(data) or not 0 < n < 2_000_000:
            return []
        raw = m.read(data, n * 8)
        if len(raw) != n * 8:
            return []
        return [a for a in struct.unpack(f"<{n}Q", raw) if valid(a)]

    def camera(self):
        m = self.m
        try:
            world = m.u64(self.gworld)
            gi = m.u64(world + self.oprop(world, "OwningGameInstance"))
            if not valid(gi):
                return None
            lp = m.u64(m.u64(gi + self.oprop(gi, "LocalPlayers")))
            if not valid(lp):
                return None
            pc = m.u64(lp + self.oprop(lp, "PlayerController"))
            if not valid(pc):
                return None
            pcm = m.u64(pc + self.oprop(pc, "PlayerCameraManager"))
            if not valid(pcm):
                return None
            base = pcm + self.oprop(pcm, "CameraCachePrivate") + self.POV
            loc, rot = self.read_vec(base + self.LOC), self.read_vec(base + self.ROT)
            fov = m.f32(base + self.FOV)
            if loc is None or rot is None:
                return None
            return loc, rot, (fov if 5 < fov < 170 else 90.0)
        except KeyError:
            return None


CATEGORY_PARENTS = {
    "node": "BP_SN2DynamicResourceDestructibleParent_C",
    "pickup": "BP_BasePickupItem_C",
}
FILTERS = ["All", "Deposits", "Nodes", "Pickups"]
FILTER_CAT = {"Deposits": "deposit", "Nodes": "node", "Pickups": "pickup"}
ARROWS = ["↑", "↗", "→", "↘", "↓", "↙", "←", "↖"]


def clean_label(n):
    import re
    if n.startswith("BP_"):
        n = n[3:]
    if n.endswith("_C"):
        n = n[:-2]
    n = n.replace("_Destructible", "")
    for pre in ("ResourceDeposit_", "ResourceNode_", "WorldPopSpawned"):
        if n.startswith(pre):
            n = n[len(pre):]
    n = n.replace("_", " ")
    n = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", n)
    return " ".join(n.split())


class State:
    def __init__(self, cfg):
        self.on = True
        self.mode_all = False
        self.filter = 0
        self.quit = False
        self.camera_ok = False
        self.rows = []
        self.fps = 0.0
        self.cfg = cfg


class Scanner(threading.Thread):
    def __init__(self, ue, cfg):
        super().__init__(daemon=True)
        self.ue, self.cfg = ue, cfg
        self.lock = threading.Lock()
        self.targets = []
        self._labels = {}
        self.error = ""
        self.scan_ms = 0
        self.actors_seen = 0
        self.levels_seen = 0

    def classify(self, cls):
        if cls in self._labels:
            return self._labels[cls]
        ch = self.ue.chain(cls)
        own = ch[0] if ch else ""
        res = None
        if "Actor" in ch and not any(x in own for x in self.cfg["exclude"]):
            hit = any(p in ch for p in self.cfg["include_parents"]) or \
                any(k in n for n in ch for k in self.cfg["include"])
            if hit:
                cat = "deposit"
                for c, parent in CATEGORY_PARENTS.items():
                    if parent in ch:
                        cat = c
                res = (clean_label(own), cat)
        self._labels[cls] = res
        return res

    def category_enabled(self, cat):
        return self.cfg.get({"deposit": "show_deposits", "node": "show_nodes",
                             "pickup": "show_pickups"}[cat], True)

    def scan_once(self):
        ue, m = self.ue, self.ue.m
        t0 = time.perf_counter()
        out, seen = [], 0
        levels = ue.levels()
        for lvl in levels:
            for a in ue.level_actor_ptrs(lvl):
                seen += 1
                res = self.classify(ue.cls(a))
                if not res or not self.category_enabled(res[1]):
                    continue
                try:
                    root = m.u64(a + ue.oprop(a, "RootComponent"))
                    if not valid(root):
                        continue
                    loc = ue.read_vec(root + ue.oprop(root, "RelativeLocation"))
                except KeyError:
                    continue
                if loc:
                    out.append((res[0], res[1], loc))
        with self.lock:
            self.targets = out
        self.scan_ms = int((time.perf_counter() - t0) * 1000)
        self.actors_seen, self.levels_seen = seen, len(levels)

    def run(self):
        while True:
            try:
                self.scan_once()
                self.error = ""
            except Exception as e:
                self.error = str(e)[:60]
            time.sleep(self.cfg["scan_interval_s"])


def w2s(p, cam, rot, fov, w, h):
    pitch, yaw, roll = (math.radians(x) for x in rot)
    cp, sp = math.cos(pitch), math.sin(pitch)
    cy, sy = math.cos(yaw), math.sin(yaw)
    cr, sr = math.cos(roll), math.sin(roll)
    ax = (cp * cy, cp * sy, sp)
    ay = (sr * sp * cy - cr * sy, sr * sp * sy + cr * cy, -sr * cp)
    az = (-(cr * sp * cy + sr * sy), cy * sr - cr * sp * sy, cr * cp)
    d = (p[0] - cam[0], p[1] - cam[1], p[2] - cam[2])
    tz = d[0] * ax[0] + d[1] * ax[1] + d[2] * ax[2]
    if tz < 1:
        return None
    tx = d[0] * ay[0] + d[1] * ay[1] + d[2] * ay[2]
    ty = d[0] * az[0] + d[1] * az[1] + d[2] * az[2]
    cx, cyy = w / 2, h / 2
    f = cx / math.tan(math.radians(fov) / 2)
    return cx + tx * f / tz, cyy - ty * f / tz


def bearing(p, cam, yaw):
    ang = math.degrees(math.atan2(p[1] - cam[1], p[0] - cam[0])) - yaw
    ang = (ang + 180) % 360 - 180
    return ARROWS[round(ang / 45) % 8]


def color_for(cfg, label):
    for k, c in cfg["colors"].items():
        if k != "Default" and k.lower() in label.lower():
            return c
    return cfg["colors"].get("Default", "#39ff88")


class Overlay:
    KEY = "#010101"

    def __init__(self, ue, scanner, state):
        import tkinter as tk
        import ctypes.wintypes
        self.ue, self.sc, self.st, self.cfg = ue, scanner, state, state.cfg
        self.u32 = ctypes.windll.user32
        self.root = tk.Tk()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.config(bg=self.KEY)
        self.root.attributes("-transparentcolor", self.KEY)
        self.cv = tk.Canvas(self.root, bg=self.KEY, highlightthickness=0)
        self.cv.pack(fill="both", expand=True)
        self.root.geometry("800x600+0+0")
        self.root.update_idletasks()
        hwnd = self.u32.GetParent(self.root.winfo_id())
        ex = self.u32.GetWindowLongW(hwnd, -20)
        self.u32.SetWindowLongW(hwnd, -20, ex | 0x80000 | 0x20 | 0x80 | 0x08000000)
        self.rect = None
        self._frames, self._t = 0, time.perf_counter()

    def game_rect(self):
        hwnd = self.u32.FindWindowW("UnrealWindow", None)
        if not hwnd:
            return None, None
        r = ctypes.wintypes.RECT()
        self.u32.GetClientRect(hwnd, ctypes.byref(r))
        pt = ctypes.wintypes.POINT(0, 0)
        self.u32.ClientToScreen(hwnd, ctypes.byref(pt))
        return hwnd, (pt.x, pt.y, r.right, r.bottom)

    def pressed(self, vk):
        return self.u32.GetAsyncKeyState(vk) & 1

    def tick(self):
        st = self.st
        if self.pressed(0x23) or st.quit:
            st.quit = True
            self.root.destroy()
            return
        if self.pressed(0x75):
            st.on = not st.on
        if self.pressed(0x76):
            st.mode_all = not st.mode_all
        if self.pressed(0x77):
            st.filter = (st.filter + 1) % len(FILTERS)
        self.cv.delete("all")
        hwnd, rect = self.game_rect()
        if rect and rect != self.rect:
            self.rect = rect
            x, y, w, h = rect
            self.root.geometry(f"{w}x{h}+{x}+{y}")
        visible = self.collect()
        if st.on and hwnd and self.u32.GetForegroundWindow() == hwnd and visible is not None:
            self.draw(visible, rect[2], rect[3])
        self._frames += 1
        now = time.perf_counter()
        if now - self._t >= 1:
            st.fps = self._frames / (now - self._t)
            self._frames, self._t = 0, now
        self.root.after(16, self.tick)

    def collect(self):
        st = self.st
        cam = self.ue.camera()
        st.camera_ok = cam is not None
        if not cam:
            st.rows = []
            return None
        loc, rot, fov = cam
        want = FILTER_CAT.get(FILTERS[st.filter])
        maxd = self.cfg["max_distance_m"] * 100
        with self.sc.lock:
            targets = list(self.sc.targets)
        vis = []
        for lab, cat, p in targets:
            if want and cat != want:
                continue
            d = math.dist(p, loc)
            if d <= maxd:
                vis.append((d, lab, cat, p))
        vis.sort(key=lambda v: v[0])
        if not st.mode_all:
            vis = vis[:self.cfg["nearest_count"]]
        st.rows = [(lab, cat, d / 100, bearing(p, loc, rot[1]), (p[2] - loc[2]) / 100)
                   for d, lab, cat, p in vis[:25]]
        return vis, cam

    def draw(self, visible, w, h):
        vis, (loc, rot, fov) = visible
        for d, lab, cat, p in vis:
            s = w2s(p, loc, rot, fov, w, h)
            if not s:
                continue
            x, y = s
            if not (0 <= x <= w and 0 <= y <= h):
                continue
            c = color_for(self.cfg, lab)
            r = max(3, 9 - d / 3000)
            if cat == "pickup":
                self.cv.create_rectangle(x - r, y - r, x + r, y + r, outline=c, width=2)
            else:
                self.cv.create_oval(x - r, y - r, x + r, y + r, outline=c, width=2)
            self.cv.create_text(x, y - r - 2, text=f"{lab} {d / 100:.0f}m", anchor="s",
                                fill=c, font=("Consolas", 9, "bold"))

    def run(self):
        self.root.after(16, self.tick)
        self.root.mainloop()


def dump(ue, cfg, progress=None):
    m = ue.m
    rva = lambda a: f"0x{a - m.base:X}"
    off = {
        "exe": m.exe,
        "GObjects": rva(ue.gobj), "GObjects.ObjectsOffset": hex(ue.L_OBJ),
        "GObjects.NumOffset": hex(ue.L_NUM), "ElementsPerChunk": hex(ue.per_chunk),
        "FUObjectItem.ObjectOffset": hex(ue.I_OFF), "FUObjectItem.Size": hex(ue.I_SIZE),
        "UObject.Index": hex(ue.O_INDEX), "UObject.Class": hex(ue.O_CLASS),
        "UObject.Name": hex(ue.O_NAME), "GNames.Blocks": rva(ue.N_BLOCKS),
        "FNameEntry.Header": hex(ue.N_HDR), "FNameEntry.String": hex(ue.N_STR),
        "FNameEntry.Stride": ue.N_STRIDE, "FNameEntry.LenShift": ue.N_SHIFT,
        "FNamePool.BlockBits": ue.N_BITS, "GWorld": rva(ue.gworld),
        "UStruct.SuperStruct": hex(ue.SUPER), "UStruct.ChildProperties": hex(ue.CHILD),
        "FField.Next": hex(ue.F_NEXT), "FField.Name": hex(ue.F_NAME),
        "FProperty.Offset_Internal": hex(ue.F_OFF), "vectors": "double" if ue.double else "float",
    }
    for cls, prop in [("World", "PersistentLevel"), ("World", "Levels"),
                      ("World", "OwningGameInstance"), ("GameInstance", "LocalPlayers"),
                      ("Player", "PlayerController"), ("PlayerController", "PlayerCameraManager"),
                      ("PlayerCameraManager", "CameraCachePrivate"), ("Actor", "RootComponent"),
                      ("SceneComponent", "RelativeLocation"), ("CameraCacheEntry", "POV"),
                      ("MinimalViewInfo", "Location"), ("MinimalViewInfo", "Rotation"),
                      ("MinimalViewInfo", "FOV")]:
        try:
            off[f"{cls}.{prop}"] = hex(ue.sprop(cls, prop))
        except KeyError:
            off[f"{cls}.{prop}"] = "not found"
    lv = ue.levels()
    if lv:
        ue.level_actors_off(lv[0])
    off["ULevel.Actors"] = hex(ue.actors_off) if ue.actors_off is not None else "not found"
    with open(os.path.join(HERE, "offsets.json"), "w") as f:
        json.dump(off, f, indent=2)
    log("[+] offsets.json written")

    total = len(ue.all_types)
    with open(os.path.join(HERE, "sdk_dump.txt"), "w", encoding="utf-8") as f:
        for i, (ptr, name, meta) in enumerate(ue.all_types):
            sup = m.u64(ptr + ue.SUPER)
            f.write(f"\n{meta} {name}" + (f" : {ue.obj_name(sup)}" if valid(sup) else "") + "\n")
            p, n = m.u64(ptr + ue.CHILD), 0
            while valid(p) and n < 4096:
                pname = ue.fname(m.u32(p + ue.F_NAME))
                ptype = ue.fname(m.u32(m.u64(p + 8)))
                f.write(f"  [0x{m.i32(p + ue.F_OFF):04X}] {ptype:<20} {pname}\n")
                p, n = m.u64(p + ue.F_NEXT), n + 1
            if progress and i % 200 == 0:
                progress(i, total)
    if progress:
        progress(total, total)
    log("[+] sdk_dump.txt written")

    sc = Scanner(ue, cfg)
    counts = {}
    for lvl in lv:
        for a in ue.level_actor_ptrs(lvl):
            cls = ue.cls(a)
            ch = ue.chain(cls)
            if "Actor" not in ch:
                continue
            res = sc.classify(cls)
            key = (ch[0], res[1] if res else "")
            counts[key] = counts.get(key, 0) + 1
    with open(os.path.join(HERE, "actor_classes.txt"), "w", encoding="utf-8") as f:
        f.write("count  shown     class\n")
        for (n, cat), c in sorted(counts.items(), key=lambda kv: -kv[1]):
            f.write(f"{c:6d}  {cat:<8}  {n}\n")
    log("[+] actor_classes.txt written")
    return off


def run_plain():
    cfg = load_config()
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass
    m = Mem(cfg["process_hint"])
    try:
        ue = UE(m)
    except RuntimeError as e:
        sys.exit(f"[-] {e}\n    Please open a GitHub issue with this output.")
    if len(sys.argv) > 1 and sys.argv[1].lower() == "dump":
        dump(ue, cfg)
        return
    st = State(cfg)
    sc = Scanner(ue, cfg)
    sc.start()
    Overlay(ue, sc, st).run()


if __name__ == "__main__":
    if "--plain" in sys.argv:
        sys.argv.remove("--plain")
        run_plain()
    else:
        try:
            import tui
        except ImportError as e:
            sys.exit(f"{e}\nRun:  pip install -r requirements.txt   (or use --plain)")
        tui.main()
