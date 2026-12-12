import ctypes
import sys
import time

from rich import box
from rich.align import Align
from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.progress import BarColumn, Progress, TextColumn, TimeElapsedColumn
from rich.prompt import Confirm, FloatPrompt, IntPrompt, Prompt
from rich.table import Table
from rich.text import Text

import sn2_esp as core

ACCENT = "#39ff88"
console = Console()

BANNER = r"""
 ____  _   _ ____        _____ ____  ____
/ ___|| \ | |___ \      | ____/ ___||  _ \
\___ \|  \| | __) |_____|  _| \___ \| |_) |
 ___) | |\  |/ __/|_____| |___ ___) |  __/
|____/|_| \_|_____|     |_____|____/|_|
"""

ICONS = {"[+]": f"[{ACCENT}]✔[/]", "[*]": "[cyan]•[/]", "[-]": "[red]✖[/]"}
CAT_STYLE = {"deposit": "Deposit", "node": "Node", "pickup": "Pickup"}


def tui_log(msg):
    for k, v in ICONS.items():
        if msg.startswith(k):
            msg = v + msg[len(k):]
            break
    console.print(f"  {msg}", highlight=False)


class App:
    def __init__(self):
        self.cfg = core.load_config()
        self.m = None
        self.ue = None
        self.started = time.time()
        core.set_logger(tui_log)
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass

    def header(self):
        t = Text(BANNER.strip("\n"), style=f"bold {ACCENT}")
        sub = Text.assemble(("Subnautica 2 resource ESP & UE5 offset dumper", "bold white"),
                            ("   v" + core.VERSION, "dim"))
        note = Text("external · read-only · offsets resolved at runtime", style="dim italic")
        return Panel(Group(Align.center(t), Align.center(sub), Align.center(note)),
                     box=box.HEAVY, border_style=ACCENT)

    def menu(self):
        t = Table(box=box.SIMPLE_HEAVY, show_header=False, expand=False, padding=(0, 2))
        t.add_column(style=f"bold {ACCENT}", justify="right")
        t.add_column(style="bold white")
        t.add_column(style="dim")
        t.add_row("1", "Start ESP", "overlay + live dashboard")
        t.add_row("2", "Dump offsets & SDK", "offsets.json, sdk_dump.txt, actor_classes.txt")
        t.add_row("3", "Settings", "distance, count, categories")
        t.add_row("4", "How it works", "")
        t.add_row("Q", "Quit", "")
        status = "[green]attached[/]" if self.ue else "[yellow]not attached[/]"
        return Panel(Align.center(t), title=f"Main menu · engine {status}",
                     border_style="grey50", box=box.ROUNDED)

    def ensure_engine(self):
        if self.ue:
            return True
        console.print(Panel("Attaching and resolving offsets…", border_style="cyan",
                            box=box.ROUNDED))
        try:
            with console.status("[cyan]Scanning game memory…", spinner="dots12"):
                self.m = core.Mem(self.cfg["process_hint"])
                self.ue = core.UE(self.m)
            return True
        except SystemExit as e:
            console.print(Panel(str(e), title="Game not found", border_style="red"))
        except RuntimeError as e:
            console.print(Panel(f"{e}\n\nOpen a GitHub issue and include everything above.",
                                title="Offset detection failed", border_style="red"))
        self.m = self.ue = None
        return False

    def do_dump(self):
        if not self.ensure_engine():
            return
        with Progress(TextColumn("[cyan]Dumping SDK"), BarColumn(complete_style=ACCENT),
                      TextColumn("{task.completed}/{task.total}"), TimeElapsedColumn(),
                      console=console) as prog:
            task = prog.add_task("sdk", total=len(self.ue.all_types))
            off = core.dump(self.ue, self.cfg,
                            progress=lambda i, n: prog.update(task, completed=i))
        t = Table(title="Resolved offsets", box=box.MINIMAL_DOUBLE_HEAD,
                  header_style=f"bold {ACCENT}")
        t.add_column("Field")
        t.add_column("Value", style="cyan")
        for k, v in off.items():
            t.add_row(k, str(v))
        console.print(t)

    def do_settings(self):
        c = self.cfg
        while True:
            t = Table(box=box.ROUNDED, header_style=f"bold {ACCENT}", title="Settings")
            t.add_column("#", style=ACCENT, justify="right")
            t.add_column("Setting")
            t.add_column("Value", style="cyan")
            rows = [("Max distance (m)", "max_distance_m"), ("Nearest count", "nearest_count"),
                    ("Scan interval (s)", "scan_interval_s"), ("Show deposits", "show_deposits"),
                    ("Show nodes", "show_nodes"), ("Show pickups", "show_pickups")]
            for i, (label, key) in enumerate(rows, 1):
                t.add_row(str(i), label, str(c[key]))
            console.print(t)
            ch = Prompt.ask("Change which (Enter = back)", default="", show_default=False)
            if not ch:
                break
            if not ch.isdigit() or not 1 <= int(ch) <= len(rows):
                continue
            label, key = rows[int(ch) - 1]
            if isinstance(c[key], bool):
                c[key] = Confirm.ask(label, default=c[key])
            elif isinstance(c[key], float):
                c[key] = FloatPrompt.ask(label, default=c[key])
            else:
                c[key] = IntPrompt.ask(label, default=c[key])
            core.save_config(c)

    def do_about(self):
        steps = [
            ("1", "Attach", "Opens the game process read-only (no injection, no writes)."),
            ("2", "GObjects", "Scans .data for the UObject array using known engine layouts."),
            ("3", "GNames", "Finds the FName pool and decodes entry headers."),
            ("4", "Reflection", "Reads Unreal's own type info to resolve every field by name."),
            ("5", "Scan", "Walks loaded levels for resource actors every few seconds."),
            ("6", "Draw", "Projects positions to screen through the live camera."),
        ]
        t = Table(box=box.SIMPLE, show_header=False)
        t.add_column(style=f"bold {ACCENT}")
        t.add_column(style="bold")
        t.add_column(style="dim")
        for s in steps:
            t.add_row(*s)
        console.print(Panel(t, title="How it works", border_style="grey50", box=box.ROUNDED))
        console.print("[dim]Game updates don't break it: nothing is hard-coded.[/]\n")

    def dashboard(self, sc, st):
        lay = Layout()
        lay.split_column(Layout(name="top", size=3), Layout(name="body"),
                         Layout(name="foot", size=3))
        lay["body"].split_row(Layout(name="near", ratio=3), Layout(name="side", ratio=2))
        lay["side"].split_column(Layout(name="counts"), Layout(name="engine", size=11))

        on = f"[bold {ACCENT}]● ON[/]" if st.on else "[bold red]● OFF[/]"
        mode = "All in range" if st.mode_all else f"Nearest {st.cfg['nearest_count']}"
        cam = f"[{ACCENT}]camera ✔[/]" if st.camera_ok else "[yellow]camera …[/]"
        up = int(time.time() - self.started)
        lay["top"].update(Panel(
            f"[bold]SN2-ESP[/] [dim]v{core.VERSION}[/]  │  {self.m.exe} [dim]pid {self.m.pid}[/]"
            f"  │  ESP {on}  │  {mode}  │  Filter [cyan]{core.FILTERS[st.filter]}[/]  │  {cam}"
            f"  │  [dim]{up // 60:02d}:{up % 60:02d}[/]", box=box.HEAVY, border_style=ACCENT))

        t = Table(box=box.SIMPLE_HEAD, expand=True, header_style=f"bold {ACCENT}")
        t.add_column("#", justify="right", style="dim", width=3)
        t.add_column("Resource")
        t.add_column("Type", style="dim")
        t.add_column("Dist", justify="right")
        t.add_column("Dir", justify="center")
        t.add_column("Depth", justify="right")
        for i, (lab, cat, d, arrow, dz) in enumerate(list(st.rows), 1):
            col = core.color_for(st.cfg, lab)
            dz_s = f"[cyan]▲ {dz:.0f}m[/]" if dz > 2 else (f"[magenta]▼ {-dz:.0f}m[/]" if dz < -2 else "[dim]level[/]")
            t.add_row(str(i), f"[{col}]{lab}[/]", CAT_STYLE.get(cat, cat), f"{d:.0f} m",
                      f"[bold]{arrow}[/]", dz_s)
        if not st.rows:
            t.add_row("", "[dim]nothing in range yet…[/]", "", "", "", "")
        lay["near"].update(Panel(t, title="Nearby", border_style="grey50", box=box.ROUNDED))

        with sc.lock:
            targets = list(sc.targets)
        counts = {}
        for lab, cat, _ in targets:
            counts[lab] = counts.get(lab, 0) + 1
        top = sorted(counts.items(), key=lambda kv: -kv[1])[:14]
        peak = max((c for _, c in top), default=1)
        ct = Table(box=None, expand=True, show_header=False, padding=(0, 1))
        ct.add_column(ratio=2)
        ct.add_column(ratio=3)
        ct.add_column(justify="right")
        for lab, c in top:
            col = core.color_for(st.cfg, lab)
            bar = "█" * max(1, int(18 * c / peak))
            ct.add_row(f"[{col}]{lab}[/]", f"[{col}]{bar}[/]", str(c))
        lay["counts"].update(Panel(ct, title=f"Loaded nearby · {len(targets)}",
                                   border_style="grey50", box=box.ROUNDED))

        ue = self.ue
        et = Table(box=None, show_header=False, padding=(0, 1))
        et.add_column(style="dim")
        et.add_column(style="cyan")
        rva = lambda a: f"exe+0x{a - self.m.base:X}"
        et.add_row("GObjects", rva(ue.gobj))
        et.add_row("GNames", rva(ue.N_BLOCKS))
        et.add_row("GWorld", rva(ue.gworld))
        et.add_row("Objects", f"{ue.num_objects():,}")
        et.add_row("Vectors", "double (LWC)" if ue.double else "float")
        et.add_row("Scan", f"{sc.scan_ms} ms · {sc.actors_seen:,} actors · {sc.levels_seen} lvls")
        et.add_row("Overlay", f"{st.fps:.0f} fps")
        if sc.error:
            et.add_row("Error", f"[red]{sc.error}[/]")
        lay["engine"].update(Panel(et, title="Engine", border_style="grey50", box=box.ROUNDED))

        keys = " ".join(f"[black on {ACCENT}] {k} [/] {v} " for k, v in
                        [("F6", "toggle"), ("F7", "nearest/all"), ("F8", "filter"), ("END", "quit")])
        lay["foot"].update(Panel(Align.center(keys), box=box.ROUNDED, border_style="grey50"))
        return lay

    def do_esp(self):
        if not self.ensure_engine():
            return
        st = core.State(self.cfg)
        sc = core.Scanner(self.ue, self.cfg)
        sc.start()
        console.print("[dim]Starting overlay… click back into the game. Press END to stop.[/]")
        time.sleep(0.5)
        overlay = core.Overlay(self.ue, sc, st)
        with Live(get_renderable=lambda: self.dashboard(sc, st), console=console,
                  refresh_per_second=4, screen=True):
            overlay.run()
        console.print(f"[{ACCENT}]ESP stopped.[/]")

    def loop(self):
        console.clear()
        console.print(self.header())
        while True:
            console.print(self.menu())
            ch = Prompt.ask(f"[bold {ACCENT}]›[/] Choose", choices=["1", "2", "3", "4", "q", "Q"],
                            show_choices=False, default="1").lower()
            if ch == "1":
                self.do_esp()
            elif ch == "2":
                self.do_dump()
            elif ch == "3":
                self.do_settings()
            elif ch == "4":
                self.do_about()
            else:
                break


def main():
    app = App()
    args = [a.lower() for a in sys.argv[1:]]
    try:
        if "dump" in args:
            app.do_dump()
        elif "esp" in args:
            app.do_esp()
        else:
            app.loop()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
