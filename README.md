# Krakatau GUI

Minimal PyQt6 desktop frontend for [Storyyeller/Krakatau](https://github.com/Storyyeller/Krakatau).

Combines **krak2** (Rust v2 assembler/disassembler) and **Krakatau v1** (`decompile.py` via PyPy 2.7) into a single tabbed viewer/editor.

## Features
- **Auto-setup on first launch** — downloads and builds everything locally into `tools/` (does not modify system `PATH` or require MSVC/Visual Studio on Windows):
  - Krakatau v2 (`v2` branch) → compiles `krak2` in release mode using Cargo (or a portable `x86_64-pc-windows-gnu` Rust toolchain + minimal WinLibs `as.exe` if Cargo isn't installed)
  - Krakatau v1 (`master` branch) for `decompile.py`
  - Portable PyPy 2.7
  - Auto-detects Java `rt.jar` (overridable via `Tools → Set rt.jar Path...`)
- **File browser & tabs** — open `.jar`, `.zip`, `.class`, or `.j` files (file picker, drag-and-drop, or CLI arguments) with a filterable tree and movable, closable tabs (middle-click to close).
- **Per-tab view switching** — switch any tab between:
  - `Disassemble (krak2)`
  - `Disassemble Roundtrip (krak2 -r)`
  - `Decompile (Krakatau v1)`
  - `Assembly (.j)` / `Raw Text`
- **Bytecode editing & patching** — edit `.j` disassembly directly, click `Assemble` to recompile with `krak2 asm`, save individual files, and export changes via `File → Export Patched JAR...`.
- **Pack Files into `.txt`** (`File → Pack Files into .txt...`):
  - Auto-selects `.class` files, lists text resources unchecked, skips binary assets.
  - Bulk mode selector (`Disassemble`, `Disassemble Roundtrip`, `Decompile`) plus per-file mode overrides.
  - Automatic fallback to `Disassemble` if `Decompile` fails on a class.
  - Exports either as a single combined gitingest-style `.txt` file (directory tree header + file banners) or as separate `.txt` files preserving folder structure (with path sanitization for obfuscated JAR entries).

## Requirements
- Python 3.x
- `PyQt6` (`requirements.txt`)
- Internet connection on first run (to fetch Krakatau, PyPy 2.7, and Rust if needed)
- Java 8 `rt.jar` (optional, recommended for decompilation)

## Usage
```bash
pip install -r requirements.txt
python main.py
```

You can also pass files directly:
```bash
python main.py path/to/file.jar
```
