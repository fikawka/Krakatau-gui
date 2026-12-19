from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = PROJECT_ROOT / "tools"
BIN_DIR = TOOLS_DIR / "bin"
KRAK2_REPO_DIR = TOOLS_DIR / "krakatau-v2"
KRAK1_REPO_DIR = TOOLS_DIR / "krakatau-v1"
PYPY2_DIR = TOOLS_DIR / "pypy2"
RUST_DIR = TOOLS_DIR / "rust"
RUSTUP_HOME = RUST_DIR / "rustup"
CARGO_HOME = RUST_DIR / "cargo"
MINGW_DIR = TOOLS_DIR / "mingw"
SETTINGS_FILE = TOOLS_DIR / "settings.json"


def _exe_name(base: str) -> str:
    return f"{base}.exe" if os.name == "nt" else base


def load_settings() -> dict[str, Any]:
    if not SETTINGS_FILE.is_file():
        return {}
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_settings(data: dict[str, Any]) -> None:
    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def find_krak2_bin() -> Path | None:
    exe = _exe_name("krak2")
    candidates = [
        BIN_DIR / exe,
        KRAK2_REPO_DIR / "target" / "release" / exe,
    ]
    for path in candidates:
        if path.is_file():
            return path
    which = shutil.which("krak2")
    return Path(which) if which else None


def find_krak1_decompile() -> Path | None:
    candidate = KRAK1_REPO_DIR / "decompile.py"
    return candidate if candidate.is_file() else None


def find_mingw_bin() -> Path | None:
    if os.name != "nt":
        return None
    bin_dir = MINGW_DIR / "bin"
    return bin_dir if (bin_dir / "as.exe").is_file() else None


def find_pypy2_exe() -> Path | None:
    if PYPY2_DIR.is_dir():
        target = "pypy.exe" if os.name == "nt" else "pypy"
        # Search up to depth 2 inside PYPY2_DIR
        for pattern in (
            target,
            f"*/{target}",
            f"*/*/{target}",
            f"bin/{target}",
            f"*/bin/{target}",
        ):
            for match in PYPY2_DIR.glob(pattern):
                if match.is_file():
                    return match
    for cmd in ("pypy", "pypy2", "python2"):
        which = shutil.which(cmd)
        if which:
            return Path(which)
    return None


def find_rt_jar() -> Path | None:
    settings = load_settings()
    override = settings.get("rt_jar_path")
    if override:
        p = Path(override)
        if p.is_file():
            return p

    java_home = os.environ.get("JAVA_HOME")
    if java_home:
        jh = Path(java_home)
        for rel in ("jre/lib/rt.jar", "lib/rt.jar"):
            p = jh / rel
            if p.is_file():
                return p

    if os.name == "nt":
        roots = [
            Path(r"C:\Program Files\Java"),
            Path(r"C:\Program Files (x86)\Java"),
            Path(r"C:\Program Files\Eclipse Adoptium"),
            Path(r"C:\Program Files\AdoptOpenJDK"),
        ]
        for root in roots:
            if not root.is_dir():
                continue
            for child in sorted(root.iterdir(), reverse=True):
                if not child.is_dir():
                    continue
                for rel in ("lib/rt.jar", "jre/lib/rt.jar"):
                    p = child / rel
                    if p.is_file():
                        return p
    else:
        for base in (Path("/usr/lib/jvm"), Path("/Library/Java/JavaVirtualMachines")):
            if not base.is_dir():
                continue
            for match in base.rglob("rt.jar"):
                if match.is_file():
                    return match

    return None


def is_setup_complete() -> bool:
    return bool(find_krak2_bin() and find_krak1_decompile() and find_pypy2_exe())
