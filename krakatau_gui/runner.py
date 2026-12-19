from __future__ import annotations

import os
import struct
import subprocess
import tempfile
from pathlib import Path

from . import config

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


class KrakatauError(Exception):
    """Raised when a Krakatau tool invocation fails."""


def _run_cmd(args: list[str], cwd: Path | None = None, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            args,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        raise KrakatauError(f"Command timed out after {timeout}s: {' '.join(args)}") from exc
    except OSError as exc:
        raise KrakatauError(f"Failed to execute {args[0]}: {exc}") from exc


def _format_failure(label: str, proc: subprocess.CompletedProcess[str]) -> str:
    parts = [f"{label} failed (exit code {proc.returncode})."]
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if err:
        parts.append(err)
    if out and out != err:
        parts.append(out)
    return "\n\n".join(parts)


def read_class_internal_name(class_bytes: bytes) -> str | None:
    """Parse a JVM .class header to extract its internal class name (e.g. 'com/foo/Bar')."""
    if len(class_bytes) < 10:
        return None
    magic = struct.unpack_from(">I", class_bytes, 0)[0]
    if magic != 0xCAFEBABE:
        return None

    try:
        cp_count = struct.unpack_from(">H", class_bytes, 8)[0]
        pos = 10
        utf8: dict[int, str] = {}
        class_refs: dict[int, int] = {}

        idx = 1
        while idx < cp_count:
            tag = class_bytes[pos]
            pos += 1
            if tag == 1:  # Utf8
                length = struct.unpack_from(">H", class_bytes, pos)[0]
                pos += 2
                utf8[idx] = class_bytes[pos : pos + length].decode("utf-8", errors="replace")
                pos += length
            elif tag in (3, 4, 9, 10, 11, 12, 17, 18):  # 4-byte payload
                pos += 4
            elif tag in (5, 6):  # Long, Double (takes 2 slots)
                pos += 8
                idx += 1
            elif tag == 7:  # Class
                name_idx = struct.unpack_from(">H", class_bytes, pos)[0]
                class_refs[idx] = name_idx
                pos += 2
            elif tag in (8, 16, 19, 20):  # String, MethodType, Module, Package
                pos += 2
            elif tag == 15:  # MethodHandle
                pos += 3
            else:
                return None
            idx += 1

        # access_flags (2 bytes), this_class (2 bytes)
        this_class_idx = struct.unpack_from(">H", class_bytes, pos + 2)[0]
        name_idx = class_refs.get(this_class_idx)
        if name_idx is None:
            return None
        return utf8.get(name_idx)
    except (IndexError, struct.error):
        return None


def disassemble_bytes(class_bytes: bytes, roundtrip: bool = False) -> str:
    krak2 = config.find_krak2_bin()
    if not krak2:
        raise KrakatauError("krak2 binary not found. Run Tools -> Re-run Krakatau Setup...")

    with tempfile.TemporaryDirectory(prefix="krak_dis_") as tmp:
        tmp_path = Path(tmp)
        in_class = tmp_path / "input.class"
        out_j = tmp_path / "output.j"
        in_class.write_bytes(class_bytes)

        cmd = [str(krak2), "dis"]
        if roundtrip:
            cmd.append("--roundtrip")
        cmd.extend(["--out", str(out_j), str(in_class)])

        proc = _run_cmd(cmd)
        if proc.returncode != 0:
            raise KrakatauError(_format_failure("Disassembly", proc))
        if not out_j.is_file():
            # Fallback if krak2 wrote to stdout instead
            if proc.stdout:
                return proc.stdout
            raise KrakatauError("krak2 dis succeeded, but produced no output file.")
        return out_j.read_text(encoding="utf-8", errors="replace")


def assemble_text(j_text: str) -> tuple[str, bytes]:
    krak2 = config.find_krak2_bin()
    if not krak2:
        raise KrakatauError("krak2 binary not found. Run Tools -> Re-run Krakatau Setup...")

    with tempfile.TemporaryDirectory(prefix="krak_asm_") as tmp:
        tmp_path = Path(tmp)
        in_j = tmp_path / "input.j"
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        in_j.write_text(j_text, encoding="utf-8")

        cmd = [str(krak2), "asm", "--out", str(out_dir), str(in_j)]
        proc = _run_cmd(cmd)
        if proc.returncode != 0:
            raise KrakatauError(_format_failure("Assembly", proc))

        class_files = sorted(out_dir.rglob("*.class"))
        if not class_files:
            raise KrakatauError("Assembly finished, but no .class file was generated.")
        first = class_files[0]
        rel_name = first.relative_to(out_dir).as_posix()
        return rel_name, first.read_bytes()


def decompile_bytes(
    class_bytes: bytes,
    class_name_hint: str | None = None,
    extra_classpaths: list[Path] | None = None,
    rt_jar: Path | None = None,
) -> str:
    decompile_py = config.find_krak1_decompile()
    pypy2 = config.find_pypy2_exe()
    if not decompile_py or not pypy2:
        raise KrakatauError(
            "Krakatau v1 decompiler or PyPy 2.7 not found. Run Tools -> Re-run Krakatau Setup..."
        )

    internal_name = read_class_internal_name(class_bytes)
    if not internal_name and class_name_hint:
        internal_name = class_name_hint.replace("\\", "/")
        if internal_name.endswith(".class"):
            internal_name = internal_name[:-6]
    if not internal_name:
        raise KrakatauError("Could not determine internal class name from .class bytes.")

    resolved_rt = rt_jar if rt_jar is not None else config.find_rt_jar()

    with tempfile.TemporaryDirectory(prefix="krak_dec_") as tmp:
        tmp_path = Path(tmp)
        in_dir = tmp_path / "in"
        out_dir = tmp_path / "out"
        in_dir.mkdir()
        out_dir.mkdir()

        class_file = in_dir / f"{internal_name}.class"
        class_file.parent.mkdir(parents=True, exist_ok=True)
        class_file.write_bytes(class_bytes)

        cmd = [str(pypy2), "-O", str(decompile_py), "-skip", "-out", str(out_dir)]
        if resolved_rt and resolved_rt.is_file():
            cmd.append("-nauto")
        cmd.extend(["-path", str(in_dir)])
        for cp in extra_classpaths or []:
            if cp.exists():
                cmd.extend(["-path", str(cp)])
        if resolved_rt and resolved_rt.is_file():
            cmd.extend(["-path", str(resolved_rt)])
        cmd.append(internal_name)

        proc = _run_cmd(cmd, cwd=decompile_py.parent, timeout=180)
        java_files = sorted(out_dir.rglob("*.java"))
        if not java_files:
            raise KrakatauError(_format_failure("Decompilation", proc))

        source = java_files[0].read_text(encoding="utf-8", errors="replace")
        return source
