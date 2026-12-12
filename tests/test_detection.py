import os
import struct
import sys
import types


pm = types.ModuleType("pymem")
pm.process = types.ModuleType("pymem.process")
sys.modules["pymem"] = pm
sys.modules["pymem.process"] = pm.process
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import sn2_esp as S


class Heap:
    def __init__(self, base):
        self.base, self.buf = base, bytearray()

    def alloc(self, n):
        n = (n + 15) & ~15
        a = self.base + len(self.buf)
        self.buf += bytes(n)
        return a

    def w(self, a, fmt, *v):
        struct.pack_into(fmt, self.buf, a - self.base, *v)


def build(item_off=0, item_size=0x18, layout=0, hdr_shift=6, gobj_at=0x1234 * 4):
    BASE = 0x7FF600000000
    data_va = BASE + 0x10000
    data = Heap(data_va)
    data.alloc(0x40000)
    heap = Heap(0x20000000000)


    names = {}
    blocks = [heap.alloc(0x20000), heap.alloc(0x20000)]
    cursor = [0, 0]

    def name(s, block=0):
        if (s, block) in names:
            return names[(s, block)]
        b = s.encode()
        off = cursor[block]
        heap.w(blocks[block] + off, "<H", (len(b) << hdr_shift))
        heap.buf[blocks[block] + off + 2 - heap.base: blocks[block] + off + 2 + len(b) - heap.base] = b
        cursor[block] += (2 + len(b) + 1) & ~1
        idx = (block << 16) | (off // 2)
        names[(s, block)] = idx
        return idx

    for s in ["None", "ByteProperty", "/Script/CoreUObject"]:
        name(s)
    pool = data_va + 0x8000
    data.w(pool + 8, "<II", 1, cursor[1])
    data.w(pool + 0x10, "<QQ", blocks[0], blocks[1])

    vt = heap.alloc(0x100)
    heap.w(vt, "<Q", vt)

    def obj(idx, cls, nm, block=0):
        o = heap.alloc(0x200)
        heap.w(o, "<QII", vt, 0, idx)
        heap.w(o + 0x10, "<Q", cls)
        heap.w(o + 0x18, "<II", name(nm, block), 0)
        return o

    objs = [0] * 0x900

    cls_class = heap.alloc(0x200)
    heap.w(cls_class, "<QII", vt, 0, 3)
    heap.w(cls_class + 0x10, "<Q", cls_class)
    heap.w(cls_class + 0x18, "<II", name("Class"), 0)
    objs[3] = cls_class
    pkg_cls = obj(4, cls_class, "Package")
    objs[4] = pkg_cls
    objs[0] = obj(0, pkg_cls, "/Script/CoreUObject")
    objs[1] = obj(1, pkg_cls, "/Script/Engine")
    objs[2] = obj(2, pkg_cls, "/Script/CoreUObject_Pkg2")
    nxt = [5]

    def mk(cls, nm):
        i = nxt[0]
        nxt[0] += 1
        o = obj(i, cls, nm)
        objs[i] = o
        return o

    C = {}
    for n in ["Object", "Field", "Struct", "ScriptStruct", "Actor", "World", "SceneComponent"]:
        C[n] = mk(cls_class, n)
    sup = lambda a, b: heap.w(a + 0x40, "<Q", b)
    sup(C["Field"], C["Object"]); sup(C["Struct"], C["Field"]); sup(cls_class, C["Struct"])
    sup(C["ScriptStruct"], C["Struct"]); sup(C["Actor"], C["Object"]); sup(C["World"], C["Object"])
    sup(C["SceneComponent"], C["Object"])
    for n in ["Guid", "Vector", "Color", "CameraCacheEntry", "MinimalViewInfo"]:
        C[n] = mk(C["ScriptStruct"], n)

    def props(st, lst):
        prev = None
        first = None
        for pn, off in lst:
            f = heap.alloc(0x80)
            heap.w(f, "<Q", vt)
            heap.w(f + 8, "<Q", vt)
            heap.w(f + 0x28, "<II", name(pn), 0)
            heap.w(f + 0x4C, "<i", off)
            if prev:
                heap.w(prev + 0x20, "<Q", f)
            else:
                first = f
            prev = f
        heap.w(st + 0x50, "<Q", first)

    props(C["Guid"], [("A", 0), ("B", 4), ("C", 8), ("D", 12)])
    props(C["Vector"], [("X", 0), ("Y", 8), ("Z", 16)])
    props(C["Color"], [("B", 0), ("G", 1), ("R", 2), ("A", 3)])
    props(C["Actor"], [("RootComponent", 0x1A0)])
    props(C["CameraCacheEntry"], [("Timestamp", 0), ("POV", 0x10)])
    props(C["MinimalViewInfo"], [("Location", 0), ("Rotation", 0x18), ("FOV", 0x30)])
    props(C["World"], [("PersistentLevel", 0x30), ("OwningGameInstance", 0x1D8)])
    world = mk(C["World"], "MainWorld")
    gworld = data_va + 0x20000
    data.w(gworld, "<Q", world)

    while nxt[0] < 0x900:
        i = nxt[0]
        objs[i] = obj(i, C["Object"], f"Filler{i}", 1 if i > 0x880 else 0)
        nxt[0] += 1
    data.w(pool + 8, "<II", 1, cursor[1])


    chunk = heap.alloc(0x10000 * item_size)
    for i, o in enumerate(objs):
        heap.w(chunk + i * item_size + item_off, "<Q", o)
    chunks = heap.alloc(6 * 8)
    heap.w(chunks, "<Q", chunk)
    lname, oo, om, on, omc, onc = S.GOBJ_LAYOUTS[layout]
    g = data_va + gobj_at
    data.w(g + oo, "<Q", chunks)
    data.w(g + om, "<i", 6 * 0x10000)
    data.w(g + on, "<i", len(objs))
    data.w(g + omc, "<i", 6)
    data.w(g + onc, "<i", 1)
    return BASE, data, heap, dict(gobj=g, pool_blocks=pool + 0x10, gworld=gworld, C=C)


class MockMem(S.Mem):
    def __init__(self, base, regions, data_va, data_size):
        self.base, self.regions_ = base, regions
        self.exe, self.pid = "Mock.exe", 1
        self._data = (data_va, data_size)

    def read(self, a, n):
        for h in self.regions_:
            if h.base <= a and a + n <= h.base + len(h.buf):
                return bytes(h.buf[a - h.base:a - h.base + n])
        return b""

    def sections(self, flag):
        return [(".data", *self._data)] if flag == 0x80000000 else []


def run(**kw):
    base, data, heap, exp = build(**kw)
    m = MockMem(base, [data, heap], data.base, len(data.buf))
    ue = S.UE(m)
    assert ue.gobj == exp["gobj"], hex(ue.gobj)
    assert ue.N_BLOCKS == exp["pool_blocks"]
    assert ue.gworld == exp["gworld"]
    assert (ue.O_INDEX, ue.O_CLASS, ue.O_NAME) == (0xC, 0x10, 0x18)
    assert (ue.SUPER, ue.CHILD, ue.F_NEXT, ue.F_NAME, ue.F_OFF) == (0x40, 0x50, 0x20, 0x28, 0x4C)
    assert ue.N_BITS == 16 and ue.double
    assert ue.sprop("Actor", "RootComponent") == 0x1A0
    print(f"PASS {kw}\n")


if __name__ == "__main__":
    run()
    run(item_off=8, item_size=0x18)
    run(layout=1)
    run(layout=0, gobj_at=0x1235 * 4, item_size=0x10)
    print("ALL PASS")
