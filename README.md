# SN2-ESP

A resource ESP and offset dumper for Subnautica 2. It reads the game's memory from a separate process and draws markers over resource deposits, breakable nodes and pickups, with a terminal dashboard listing what's near you.

There are no hardcoded offsets. On startup it locates GObjects, GNames and GWorld itself, then looks up every field it needs by name through Unreal's reflection data, so a game update shouldn't break it.

![Dashboard](docs/tui.png)

*Dashboard rendered with sample data.*

## Setup

You need Windows and Python 3.10 or newer.

```
pip install -r requirements.txt
```

Or run `install.bat`.

## Usage

Set the game to borderless or windowed (the overlay can't draw over exclusive fullscreen), load a save, then run `run_esp.bat` and pick **Start ESP**.

| Key | Action |
|---|---|
| F6 | Toggle markers |
| F7 | Switch between nearest N and everything in range |
| F8 | Cycle filter: all, deposits, nodes, pickups |
| End | Quit |

`run_dump.bat` skips the menu and writes:

- `offsets.json` with every resolved offset
- `sdk_dump.txt` with every class and struct and its field offsets
- `actor_classes.txt` with the actor classes currently loaded and which category each one falls into

`python sn2_esp.py --plain` runs without the terminal UI.

## How offsets are found

```mermaid
flowchart LR
    A[GObjects] --> B[UObject layout] --> C[GNames] --> D[Reflection] --> E[GWorld] --> F[Actors]
```

1. **GObjects.** The `.data` section is scanned for a `FChunkedFixedUObjectArray`. A candidate has to pass sanity checks on chunk counts, elements per chunk and readable chunk pointers. Six known layouts are tried (from Dumper-7).
2. **UObject layout.** The index field is wherever object `0x55` stores `0x55`. The class pointer is the offset whose chain ends at `Class` pointing to itself.
3. **GNames.** The FName pool is found by its block array. The first entry must be `None` followed by `ByteProperty`, which also gives the header size and length encoding.
4. **Reflection.** Struct and property offsets are checked against engine structs with known layouts: `Guid` has A/B/C/D at 0/4/8/C, `Color` has B/G at 0/1. After that, fields like `Actor.RootComponent` are looked up by name.
5. **GWorld.** A static pointer to a live `UWorld`.

Resources are matched by parent class (`UWEWorldPopResourceBaseActor` and two others in `config.json`), so new resource types added in updates should show up without changes.

## Config

Most options are in the Settings menu. `config.json` also has:

- `include_parents`: actors inheriting from any of these classes are shown
- `include` / `exclude`: extra substring filters on class names
- `colors`: marker colour per resource name

## Tests

```
python tests/test_detection.py
```

The test builds a fake UE5 process in memory and checks the detection against several layouts. It doesn't need the game.

## Notes

This tool is meant for single-player. It only reads memory and never injects code or writes anything. It isn't affiliated with Unknown Worlds or Krafton. Check the game's EULA before using it.

## Credits

- [Dumper-7](https://github.com/Encryqed/Dumper-7) for the GObjects layouts and the general approach to finding offsets
- [UE4SS](https://github.com/UE4SS-RE/RE-UE4SS) and [patternsleuth](https://github.com/trumank/patternsleuth), which I used as references while working out engine internals

## License

MIT
