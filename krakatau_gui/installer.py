from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable

from . import config

LogFn = Callable[[str], None]
ProgressFn = Callable[[str, int], None]

KRAKATAU_V2_ZIP_URL = "https://github.com/Storyyeller/Krakatau/archive/refs/heads/v2.zip"
KRAKATAU_V1_ZIP_URL = "https://github.com/Storyyeller/Krakatau/archive/refs/heads/master.zip"
RUSTUP_INIT_WIN_GNU_URL = (
    "https://static.rust-lang.org/rustup/dist/x86_64-pc-windows-gnu/rustup-init.exe"
)
RUSTUP_INIT_UNIX_URL = "https://sh.rustup.rs"
PYPY_VERSIONS_URL = "https://downloads.python.org/pypy/versions.json"
PYPY_WIN64_FALLBACK_URL = "https://downloads.python.org/pypy/pypy2.7-v7.3.20-win64.zip"
WINLIBS_RELEASES_API = (
    "https://api.github.com/repos/brechtsanders/winlibs_mingw/releases?per_page=10"
)

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_USER_AGENT = "Krakatau-GUI/0.1"


class SetupError(Exception):
    """Raised when downloading or compiling Krakatau components fails."""


def _noop_log(_: str) -> None:
    pass


def _noop_progress(_stage: str, _percent: int) -> None:
    pass


def _download_file(
    url: str,
    dest: Path,
    on_log: LogFn,
    on_bytes: Callable[[int, int], None] | None = None,
) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    on_log(f"Downloading {url}")
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            downloaded = 0
            with part.open("wb") as fh:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    fh.write(chunk)
                    downloaded += len(chunk)
                    if on_bytes:
                        on_bytes(downloaded, total)
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        if part.exists():
            part.unlink(missing_ok=True)
        raise SetupError(f"Failed to download {url}: {exc}") from exc

    part.replace(dest)
    on_log(f"Saved to {dest} ({dest.stat().st_size // 1024} KB)")
    return dest


def _extract_archive_strip_root(zip_path: Path, target_dir: Path) -> None:
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="krak_extract_") as tmp:
        tmp_path = Path(tmp)
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(tmp_path)
        entries = list(tmp_path.iterdir())
        if len(entries) == 1 and entries[0].is_dir():
            src = entries[0]
        else:
            src = tmp_path

        if target_dir.exists():
            shutil.rmtree(target_dir)
        shutil.move(str(src), str(target_dir))


def _run_streamed(
    args: list[str],
    on_log: LogFn,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> int:
    on_log(f"> {' '.join(args)}")
    proc = subprocess.Popen(
        args,
        cwd=str(cwd) if cwd else None,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_CREATE_NO_WINDOW,
    )
    assert proc.stdout is not None
    for line in proc.stdout:
        line = line.rstrip("\r\n")
        if line:
            on_log(line)
    return proc.wait()


def _prepend_path(env: dict[str, str], dirs: list[Path]) -> None:
    existing = env.get("PATH", "")
    parts = [str(d) for d in dirs if d.is_dir()]
    if existing:
        parts.append(existing)
    env["PATH"] = os.pathsep.join(parts)


def _find_self_contained_gnu_dirs(rustup_home: Path) -> list[Path]:
    toolchains = rustup_home / "toolchains"
    if not toolchains.is_dir():
        return []
    found: list[Path] = []
    for tc in toolchains.iterdir():
        sc = tc / "lib" / "rustlib" / "x86_64-pc-windows-gnu" / "bin" / "self-contained"
        if sc.is_dir():
            found.append(sc)
        gcc_dir = tc / "lib" / "rustlib" / "x86_64-pc-windows-gnu" / "bin"
        if gcc_dir.is_dir():
            found.append(gcc_dir)
    return found


def _build_local_rust_env() -> dict[str, str]:
    env = os.environ.copy()
    env["RUSTUP_HOME"] = str(config.RUSTUP_HOME)
    env["CARGO_HOME"] = str(config.CARGO_HOME)
    extra = [config.CARGO_HOME / "bin"]
    if os.name == "nt":
        extra.extend(_find_self_contained_gnu_dirs(config.RUSTUP_HOME))
        mingw_bin = config.find_mingw_bin()
        if mingw_bin:
            extra.append(mingw_bin)
    _prepend_path(env, extra)
    return env


def _resolve_winlibs_zip_url(on_log: LogFn) -> str:
    req = urllib.request.Request(
        WINLIBS_RELEASES_API,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            releases = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise SetupError(f"Failed to query WinLibs releases API: {exc}") from exc

    msvcrt_url: str | None = None
    ucrt_url: str | None = None
    for rel in releases:
        for asset in rel.get("assets", []):
            name = str(asset.get("name", ""))
            url = str(asset.get("browser_download_url", ""))
            if not (
                name.startswith("winlibs-x86_64-posix-seh-gcc-")
                and name.endswith(".zip")
                and "llvm" not in name.lower()
                and url
            ):
                continue
            if "mingw-w64msvcrt" in name and msvcrt_url is None:
                msvcrt_url = url
            elif "mingw-w64ucrt" in name and ucrt_url is None:
                ucrt_url = url
        if msvcrt_url:
            break

    chosen = msvcrt_url or ucrt_url
    if not chosen:
        raise SetupError("Could not find a suitable WinLibs x86_64 zip release.")
    on_log(f"Selected WinLibs archive: {chosen}")
    return chosen


def ensure_mingw_binutils(
    on_log: LogFn = _noop_log,
    on_progress: ProgressFn = _noop_progress,
) -> Path | None:
    if os.name != "nt":
        return None
    which_as = shutil.which("as")
    if which_as:
        bin_dir = Path(which_as).parent
        on_log(f"Using system GNU assembler: {which_as}")
        return bin_dir
    existing = config.find_mingw_bin()
    if existing:
        on_log(f"Using project-local MinGW binutils: {existing}")
        return existing

    on_progress("Downloading MinGW binutils (for as.exe)...", 30)
    url = _resolve_winlibs_zip_url(on_log)
    with tempfile.TemporaryDirectory(prefix="winlibs_") as tmp:
        zip_path = Path(tmp) / url.rsplit("/", 1)[-1]

        def _bytes(done: int, total: int) -> None:
            if total > 0:
                pct = 30 + int((done / total) * 9)
                on_progress("Downloading MinGW binutils (for as.exe)...", min(pct, 39))

        _download_file(url, zip_path, on_log, _bytes)
        on_log("Extracting GNU assembler (as.exe) and runtime DLLs...")
        if config.MINGW_DIR.exists():
            shutil.rmtree(config.MINGW_DIR)
        bin_out = config.MINGW_DIR / "bin"
        bin_out.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                parts = info.filename.replace("\\", "/").split("/")
                if len(parts) != 3 or parts[1] != "bin":
                    continue
                fname = parts[2].lower()
                if not (fname == "as.exe" or fname.endswith(".dll")):
                    continue
                dest = bin_out / parts[2]
                with zf.open(info) as src, dest.open("wb") as dst:
                    shutil.copyfileobj(src, dst)

    bin_dir = config.find_mingw_bin()
    if not bin_dir:
        raise SetupError(
            f"WinLibs extracted, but {config.MINGW_DIR / 'bin' / 'as.exe'} was not found."
        )
    on_log(f"Installed MinGW binutils to {bin_dir}")
    return bin_dir


def ensure_krakatau_v2_source(
    on_log: LogFn = _noop_log,
    on_progress: ProgressFn = _noop_progress,
) -> Path:
    if (config.KRAK2_REPO_DIR / "Cargo.toml").is_file():
        on_log("Krakatau v2 source already present.")
        return config.KRAK2_REPO_DIR

    on_progress("Downloading Krakatau v2 source...", 5)
    with tempfile.TemporaryDirectory(prefix="krak_v2_") as tmp:
        zip_path = Path(tmp) / "krakatau-v2.zip"

        def _bytes(done: int, total: int) -> None:
            if total > 0:
                pct = 5 + int((done / total) * 10)
                on_progress("Downloading Krakatau v2 source...", min(pct, 15))

        _download_file(KRAKATAU_V2_ZIP_URL, zip_path, on_log, _bytes)
        on_log("Extracting Krakatau v2 source...")
        _extract_archive_strip_root(zip_path, config.KRAK2_REPO_DIR)

    if not (config.KRAK2_REPO_DIR / "Cargo.toml").is_file():
        raise SetupError("Extracted Krakatau v2 archive is missing Cargo.toml.")
    return config.KRAK2_REPO_DIR


def _find_or_install_cargo(
    on_log: LogFn,
    on_progress: ProgressFn,
    force_local_gnu: bool = False,
) -> tuple[Path, dict[str, str], bool]:
    """Return (cargo_path, env, is_local_rust)."""
    cargo_name = "cargo.exe" if os.name == "nt" else "cargo"
    local_cargo = config.CARGO_HOME / "bin" / cargo_name

    if local_cargo.is_file():
        on_log(f"Using project-local Cargo: {local_cargo}")
        return local_cargo, _build_local_rust_env(), True

    if not force_local_gnu:
        which = shutil.which("cargo")
        if which:
            on_log(f"Using system Cargo: {which}")
            return Path(which), os.environ.copy(), False
        home_cargo = Path.home() / ".cargo" / "bin" / cargo_name
        if home_cargo.is_file():
            env = os.environ.copy()
            _prepend_path(env, [home_cargo.parent])
            on_log(f"Using user Cargo: {home_cargo}")
            return home_cargo, env, False

    # Install portable rustup + cargo inside project tools/rust
    config.RUSTUP_HOME.mkdir(parents=True, exist_ok=True)
    config.CARGO_HOME.mkdir(parents=True, exist_ok=True)
    env = _build_local_rust_env()

    if os.name == "nt":
        rustup_init = config.TOOLS_DIR / "rustup-init.exe"
        on_progress("Downloading portable Rust toolchain installer...", 20)
        _download_file(RUSTUP_INIT_WIN_GNU_URL, rustup_init, on_log)
        on_progress("Installing Rust (x86_64-pc-windows-gnu)...", 25)
        rc = _run_streamed(
            [
                str(rustup_init),
                "--default-host",
                "x86_64-pc-windows-gnu",
                "--default-toolchain",
                "stable",
                "--profile",
                "minimal",
                "-y",
                "--no-modify-path",
            ],
            on_log,
            env=env,
        )
        rustup_init.unlink(missing_ok=True)
        if rc != 0:
            raise SetupError(f"rustup-init failed with exit code {rc}.")
    else:
        script_path = config.TOOLS_DIR / "rustup-init.sh"
        on_progress("Downloading Rust installer...", 20)
        _download_file(RUSTUP_INIT_UNIX_URL, script_path, on_log)
        on_progress("Installing Rust toolchain...", 25)
        rc = _run_streamed(
            ["sh", str(script_path), "--profile", "minimal", "-y", "--no-modify-path"],
            on_log,
            env=env,
        )
        script_path.unlink(missing_ok=True)
        if rc != 0:
            raise SetupError(f"rustup installer failed with exit code {rc}.")

    if not local_cargo.is_file():
        raise SetupError(f"Cargo was not found at {local_cargo} after rustup installation.")

    return local_cargo, _build_local_rust_env(), True


def compile_krak2(
    on_log: LogFn = _noop_log,
    on_progress: ProgressFn = _noop_progress,
    force: bool = False,
) -> Path:
    existing = config.find_krak2_bin()
    if existing and not force:
        on_log(f"krak2 binary already present: {existing}")
        return existing

    ensure_krakatau_v2_source(on_log, on_progress)

    cargo, env, is_local = _find_or_install_cargo(on_log, on_progress, force_local_gnu=False)
    if os.name == "nt" and is_local:
        ensure_mingw_binutils(on_log, on_progress)
        env = _build_local_rust_env()
    on_progress("Compiling krak2 (release)...", 40)
    rc = _run_streamed([str(cargo), "build", "--release"], on_log, cwd=config.KRAK2_REPO_DIR, env=env)

    if rc != 0 and not is_local and os.name == "nt":
        on_log("System Cargo build failed; retrying with self-contained GNU Rust toolchain...")
        cargo, env, _ = _find_or_install_cargo(on_log, on_progress, force_local_gnu=True)
        ensure_mingw_binutils(on_log, on_progress)
        env = _build_local_rust_env()
        on_progress("Compiling krak2 with GNU toolchain (release)...", 45)
        rc = _run_streamed(
            [str(cargo), "build", "--release"], on_log, cwd=config.KRAK2_REPO_DIR, env=env
        )

    if rc != 0:
        raise SetupError(f"cargo build --release failed with exit code {rc}.")

    exe_name = "krak2.exe" if os.name == "nt" else "krak2"
    built = config.KRAK2_REPO_DIR / "target" / "release" / exe_name
    if not built.is_file():
        raise SetupError(f"Build finished, but {built} was not found.")

    config.BIN_DIR.mkdir(parents=True, exist_ok=True)
    dest = config.BIN_DIR / exe_name
    shutil.copy2(built, dest)
    on_log(f"Installed krak2 binary to {dest}")
    on_progress("krak2 compiled successfully.", 65)
    return dest


def ensure_krakatau_v1(
    on_log: LogFn = _noop_log,
    on_progress: ProgressFn = _noop_progress,
) -> Path:
    decompile_py = config.KRAK1_REPO_DIR / "decompile.py"
    if decompile_py.is_file():
        on_log("Krakatau v1 (decompiler) already present.")
        return decompile_py

    on_progress("Downloading Krakatau v1 (decompiler)...", 68)
    with tempfile.TemporaryDirectory(prefix="krak_v1_") as tmp:
        zip_path = Path(tmp) / "krakatau-v1.zip"

        def _bytes(done: int, total: int) -> None:
            if total > 0:
                pct = 68 + int((done / total) * 10)
                on_progress("Downloading Krakatau v1 (decompiler)...", min(pct, 78))

        _download_file(KRAKATAU_V1_ZIP_URL, zip_path, on_log, _bytes)
        on_log("Extracting Krakatau v1...")
        _extract_archive_strip_root(zip_path, config.KRAK1_REPO_DIR)

    if not decompile_py.is_file():
        raise SetupError("Extracted Krakatau v1 archive is missing decompile.py.")
    on_progress("Krakatau v1 ready.", 80)
    return decompile_py


def _resolve_pypy2_download_url(on_log: LogFn) -> str:
    target_arch = "win64" if os.name == "nt" else "linux64"
    if platform.system() == "Darwin":
        target_arch = "macos_arm64" if platform.machine() == "arm64" else "macos_x86_64"

    try:
        req = urllib.request.Request(PYPY_VERSIONS_URL, headers={"User-Agent": _USER_AGENT})
        with urllib.request.urlopen(req, timeout=30) as resp:
            versions = json.loads(resp.read().decode("utf-8"))
        for entry in versions:
            if (
                entry.get("stable")
                and str(entry.get("python_version", "")).startswith("2.7")
            ):
                for f in entry.get("files", []):
                    if f.get("platform") == target_arch and f.get("download_url"):
                        url = str(f["download_url"])
                        if os.name == "nt" and url.endswith(".zip"):
                            return url
                        if os.name != "nt":
                            return url
    except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
        on_log(f"Could not query PyPy versions.json ({exc}); using fallback URL.")

    if os.name == "nt":
        return PYPY_WIN64_FALLBACK_URL
    raise SetupError(f"Could not determine a PyPy 2.7 download URL for {target_arch}.")


def ensure_pypy2(
    on_log: LogFn = _noop_log,
    on_progress: ProgressFn = _noop_progress,
) -> Path:
    existing = config.find_pypy2_exe()
    if existing:
        on_log(f"PyPy2 / Python 2 already available: {existing}")
        return existing

    on_progress("Downloading portable PyPy 2.7...", 82)
    url = _resolve_pypy2_download_url(on_log)
    with tempfile.TemporaryDirectory(prefix="pypy2_") as tmp:
        archive_path = Path(tmp) / url.rsplit("/", 1)[-1]

        def _bytes(done: int, total: int) -> None:
            if total > 0:
                pct = 82 + int((done / total) * 15)
                on_progress("Downloading portable PyPy 2.7...", min(pct, 97))

        _download_file(url, archive_path, on_log, _bytes)
        on_log("Extracting PyPy 2.7...")
        if archive_path.suffix == ".zip":
            _extract_archive_strip_root(archive_path, config.PYPY2_DIR)
        else:
            import tarfile

            config.PYPY2_DIR.mkdir(parents=True, exist_ok=True)
            with tarfile.open(archive_path, "r:*") as tf:
                tf.extractall(config.PYPY2_DIR)

    exe = config.find_pypy2_exe()
    if not exe:
        raise SetupError("PyPy 2.7 was extracted, but the pypy executable could not be found.")
    on_progress("PyPy 2.7 ready.", 99)
    return exe


def run_full_setup(
    on_log: LogFn = _noop_log,
    on_progress: ProgressFn = _noop_progress,
    force_rebuild: bool = False,
) -> None:
    on_progress("Starting Krakatau setup...", 0)
    ensure_krakatau_v2_source(on_log, on_progress)
    compile_krak2(on_log, on_progress, force=force_rebuild)
    ensure_krakatau_v1(on_log, on_progress)
    ensure_pypy2(on_log, on_progress)

    if not config.is_setup_complete():
        raise SetupError("Setup completed, but one or more required tools are still missing.")

    rt = config.find_rt_jar()
    if rt:
        on_log(f"Detected Java rt.jar: {rt}")
    else:
        on_log("Note: rt.jar not auto-detected. You can set it in Tools -> Set rt.jar Path...")

    on_progress("Setup complete!", 100)
