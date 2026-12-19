from __future__ import annotations

import re
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

_SIG_LFH = b"PK\x03\x04"
_SIG_CDH = b"PK\x01\x02"
_SIG_EOCD = b"PK\x05\x06"
_SIG_ZIP64_LOCATOR = b"PK\x06\x07"
_SIG_ZIP64_EOCD = b"PK\x06\x06"

_ENDHDR = 22
_END64LOCSZ = 20
_END64HDR = 56
_CENHDR = 46
_LOCHDR = 30
_MAX_END_SEARCH = _ENDHDR + 65535

_METHOD_STORED = 0
_METHOD_DEFLATED = 8
_FLAG_UTF8 = 1 << 11

_ZIP64_U16 = 0xFFFF
_ZIP64_U32 = 0xFFFFFFFF

CLASS_MAGIC = b"\xca\xfe\xba\xbe"
DEFAULT_MAX_ENTRY_BYTES = 64 * 1024 * 1024  # 64 MB zip-bomb guard

# Control chars, DEL, zero-width / format chars, and Unicode bidi overrides/isolates
_UNSAFE_DISPLAY_RE = re.compile(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff]")
_CONTROL_ESCAPES = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}


class JavaZipError(Exception):
    """Raised when a JAR/ZIP archive cannot be parsed or an entry cannot be read."""


@dataclass(frozen=True)
class JavaZipEntry:
    index: int
    name_bytes: bytes
    name: str
    method: int
    flags: int
    crc32: int
    compressed_size: int
    uncompressed_size: int
    local_header_offset: int
    external_attr: int

    @property
    def is_dir(self) -> bool:
        # Match JVM tolerance for fake directories: entries ending in '/' that
        # actually carry data (e.g. "Foo.class/") are readable files, not folders.
        return (
            self.name.endswith("/")
            and self.compressed_size == 0
            and self.uncompressed_size == 0
        )

    @property
    def looks_like_class_name(self) -> bool:
        return self.name.rstrip("/").lower().endswith(".class")


def sanitize_display_label(text: str) -> str:
    """Escape control, zero-width, and bidi chars so Qt tree/table rows stay readable."""
    def _repl(match: re.Match[str]) -> str:
        ch = match.group(0)
        if ch in _CONTROL_ESCAPES:
            return _CONTROL_ESCAPES[ch]
        return f"\\u{ord(ch):04x}"

    return _UNSAFE_DISPLAY_RE.sub(_repl, text)


def _decode_name(raw: bytes, flags: int) -> str:
    if flags & _FLAG_UTF8:
        return raw.decode("utf-8", errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp437", errors="replace")


def _parse_zip64_extra(
    extra: bytes,
    uncomp_size: int,
    comp_size: int,
    lfh_offset: int,
) -> tuple[int, int, int]:
    pos = 0
    length = len(extra)
    while pos + 4 <= length:
        header_id, data_size = struct.unpack_from("<HH", extra, pos)
        pos += 4
        if pos + data_size > length:
            break
        if header_id == 0x0001:
            end = pos + data_size
            if uncomp_size == _ZIP64_U32 and pos + 8 <= end:
                uncomp_size = struct.unpack_from("<Q", extra, pos)[0]
                pos += 8
            if comp_size == _ZIP64_U32 and pos + 8 <= end:
                comp_size = struct.unpack_from("<Q", extra, pos)[0]
                pos += 8
            if lfh_offset == _ZIP64_U32 and pos + 8 <= end:
                lfh_offset = struct.unpack_from("<Q", extra, pos)[0]
                pos += 8
            break
        pos += data_size
    return uncomp_size, comp_size, lfh_offset


class JavaZipFile:
    """Pure-Python ZIP/JAR reader mirroring OpenJDK's java.util.zip.ZipFile.

    Key differences from Python's stdlib zipfile to resist obfuscator exploits:
    - Scans backward for the End of Central Directory (EOCD) with exact comment
      length matching, supporting ZIP64 and prepended-garbage polyglot JARs.
    - Indexes exclusively from the Central Directory (CD) and ignores spoofed
      Local File Header (LFH) filenames, flags, sizes, CRC, and compression method.
    - Uses last-entry-wins semantics on duplicate entry names (like Java ZipFile).
    - Treats entries ending in '/' as directories only when empty (keeps fake
      directory class entries like 'Foo.class/' visible and readable).
    - Tolerates bogus encryption flags and bad CRCs on readable payloads.
    - Enforces a max decompressed size guard against zip bombs.
    """

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._fh: BinaryIO | None = None
        self._file_size = 0
        self._loc_base = 0
        self._all_entries: list[JavaZipEntry] = []
        self._by_name_bytes: dict[bytes, JavaZipEntry] = {}
        self._by_name: dict[str, JavaZipEntry] = {}

        fh = self.path.open("rb")
        self._fh = fh
        try:
            fh.seek(0, 2)
            self._file_size = fh.tell()
            cd_size, cd_offset, eocd_pos = self._find_eocd(fh)
            # Match OpenJDK ZipFile.Source.initCEN: adjust offsets if junk bytes
            # were prepended before the archive.
            self._loc_base = eocd_pos - cd_size - cd_offset
            if self._loc_base < 0:
                self._loc_base = 0
            self._parse_central_directory(fh, cd_size, cd_offset)
        except Exception:
            self.close()
            raise

    def __enter__(self) -> "JavaZipFile":
        return self

    def __exit__(self, _exc_type, _exc, _tb) -> None:
        self.close()

    def close(self) -> None:
        if self._fh is not None:
            try:
                self._fh.close()
            finally:
                self._fh = None

    def _find_eocd(self, fh: BinaryIO) -> tuple[int, int, int]:
        if self._file_size < _ENDHDR:
            raise JavaZipError("File is too small to be a valid ZIP/JAR archive.")

        search_len = min(self._file_size, _MAX_END_SEARCH)
        tail_start = self._file_size - search_len
        fh.seek(tail_start)
        tail = fh.read(search_len)

        eocd_rel = -1
        pos = len(tail) - _ENDHDR
        while pos >= 0:
            idx = tail.rfind(_SIG_EOCD, 0, pos + 4)
            if idx < 0:
                break
            if idx + _ENDHDR <= len(tail):
                comment_len = struct.unpack_from("<H", tail, idx + 20)[0]
                if idx + _ENDHDR + comment_len == len(tail):
                    eocd_rel = idx
                    break
            pos = idx - 1

        if eocd_rel < 0:
            raise JavaZipError("End of Central Directory (EOCD) record not found.")

        eocd_pos = tail_start + eocd_rel
        (
            _disk_no,
            _cd_disk,
            _entries_disk,
            total_entries,
            cd_size,
            cd_offset,
            _comment_len,
        ) = struct.unpack_from("<HHHHIIH", tail, eocd_rel + 4)

        # Check for ZIP64 locator immediately preceding EOCD
        if eocd_pos >= _END64LOCSZ and (
            total_entries == _ZIP64_U16
            or cd_size == _ZIP64_U32
            or cd_offset == _ZIP64_U32
        ):
            fh.seek(eocd_pos - _END64LOCSZ)
            loc = fh.read(_END64LOCSZ)
            if len(loc) == _END64LOCSZ and loc[:4] == _SIG_ZIP64_LOCATOR:
                zip64_eocd_offset = struct.unpack_from("<Q", loc, 8)[0]
                if zip64_eocd_offset + _END64HDR <= self._file_size:
                    fh.seek(zip64_eocd_offset)
                    z64 = fh.read(_END64HDR)
                    if len(z64) == _END64HDR and z64[:4] == _SIG_ZIP64_EOCD:
                        cd_size, cd_offset = struct.unpack_from("<QQ", z64, 40)
                        eocd_pos = zip64_eocd_offset

        return cd_size, cd_offset, eocd_pos

    def _parse_central_directory(self, fh: BinaryIO, cd_size: int, cd_offset: int) -> None:
        cd_pos = self._loc_base + cd_offset
        if cd_pos < 0 or cd_pos + cd_size > self._file_size:
            raise JavaZipError("Central Directory lies outside archive bounds.")

        fh.seek(cd_pos)
        cen = fh.read(cd_size)
        cen_len = len(cen)
        pos = 0
        index = 0

        while pos + _CENHDR <= cen_len:
            if cen[pos : pos + 4] != _SIG_CDH:
                break
            (
                _ver_made,
                _ver_need,
                flags,
                method,
                _mod_time,
                _mod_date,
                crc32,
                comp_size,
                uncomp_size,
                fname_len,
                extra_len,
                comment_len,
                _disk_start,
                _int_attr,
                ext_attr,
                lfh_offset,
            ) = struct.unpack_from("<HHHHHHIIIHHHHHII", cen, pos + 4)

            name_start = pos + _CENHDR
            name_end = name_start + fname_len
            extra_end = name_end + extra_len
            next_pos = extra_end + comment_len
            if next_pos > cen_len:
                break

            name_bytes = cen[name_start:name_end]
            extra = cen[name_end:extra_end]
            if (
                uncomp_size == _ZIP64_U32
                or comp_size == _ZIP64_U32
                or lfh_offset == _ZIP64_U32
            ):
                uncomp_size, comp_size, lfh_offset = _parse_zip64_extra(
                    extra, uncomp_size, comp_size, lfh_offset
                )

            entry = JavaZipEntry(
                index=index,
                name_bytes=name_bytes,
                name=_decode_name(name_bytes, flags),
                method=method,
                flags=flags,
                crc32=crc32,
                compressed_size=comp_size,
                uncompressed_size=uncomp_size,
                local_header_offset=lfh_offset,
                external_attr=ext_attr,
            )
            self._all_entries.append(entry)
            # Last entry in CD wins, matching OpenJDK ZipFile.getEntry().
            self._by_name_bytes[name_bytes] = entry
            self._by_name[entry.name] = entry

            pos = next_pos
            index += 1

    def infolist(
        self,
        *,
        include_dirs: bool = False,
        deduplicate: bool = True,
    ) -> list[JavaZipEntry]:
        source = (
            sorted(self._by_name_bytes.values(), key=lambda e: e.index)
            if deduplicate
            else list(self._all_entries)
        )
        if include_dirs:
            return source
        return [e for e in source if not e.is_dir]

    def get_entry(self, name: str) -> JavaZipEntry | None:
        return self._by_name.get(name)

    def _resolve_entry(self, name_or_entry: str | JavaZipEntry) -> JavaZipEntry:
        if isinstance(name_or_entry, JavaZipEntry):
            return name_or_entry
        entry = self._by_name.get(name_or_entry)
        if entry is None:
            raise KeyError(f"Entry not found in archive: {name_or_entry}")
        return entry

    def _locate_data(self, entry: JavaZipEntry) -> int:
        if self._fh is None:
            raise JavaZipError("Archive is closed.")
        lfh_pos = self._loc_base + entry.local_header_offset
        if lfh_pos < 0 or lfh_pos + _LOCHDR > self._file_size:
            raise JavaZipError(f"Invalid Local File Header offset for {entry.name}")

        self._fh.seek(lfh_pos)
        lfh = self._fh.read(_LOCHDR)
        if len(lfh) != _LOCHDR or lfh[:4] != _SIG_LFH:
            raise JavaZipError(f"Bad Local File Header signature for {entry.name}")

        # Ignore spoofed LFH flags/method/sizes/CRC/name — only skip LFH variable lengths.
        lfh_fname_len, lfh_extra_len = struct.unpack_from("<HH", lfh, 26)
        data_pos = lfh_pos + _LOCHDR + lfh_fname_len + lfh_extra_len
        if data_pos < 0 or data_pos + entry.compressed_size > self._file_size:
            raise JavaZipError(f"Entry data lies outside archive bounds for {entry.name}")
        return data_pos

    def read(
        self,
        name_or_entry: str | JavaZipEntry,
        max_bytes: int = DEFAULT_MAX_ENTRY_BYTES,
    ) -> bytes:
        entry = self._resolve_entry(name_or_entry)
        data_pos = self._locate_data(entry)
        assert self._fh is not None

        if entry.method == _METHOD_STORED:
            if entry.compressed_size > max_bytes:
                raise JavaZipError(
                    f"Entry {entry.name} exceeds max allowed size ({max_bytes} bytes)."
                )
            self._fh.seek(data_pos)
            return self._fh.read(entry.compressed_size)

        if entry.method == _METHOD_DEFLATED:
            if entry.compressed_size > max_bytes:
                raise JavaZipError(
                    f"Compressed entry {entry.name} exceeds max allowed size ({max_bytes} bytes)."
                )
            self._fh.seek(data_pos)
            raw = self._fh.read(entry.compressed_size)
            decomp = zlib.decompressobj(-zlib.MAX_WBITS)
            try:
                out = decomp.decompress(raw, max_bytes + 1)
                if len(out) <= max_bytes and not decomp.unconsumed_tail:
                    tail = decomp.flush()
                    if len(out) + len(tail) > max_bytes:
                        raise JavaZipError(
                            f"Entry {entry.name} exceeds max allowed size ({max_bytes} bytes)."
                        )
                    out += tail
                if len(out) > max_bytes or decomp.unconsumed_tail:
                    raise JavaZipError(
                        f"Entry {entry.name} exceeds max allowed size ({max_bytes} bytes)."
                    )
                return out
            except zlib.error as exc:
                raise JavaZipError(f"Failed to inflate {entry.name}: {exc}") from exc

        raise JavaZipError(
            f"Unsupported compression method {entry.method} for {entry.name}"
        )

    def read_header(
        self,
        name_or_entry: str | JavaZipEntry,
        num_bytes: int = 4,
    ) -> bytes:
        """Read up to the first `num_bytes` decompressed bytes without inflating everything."""
        if num_bytes <= 0:
            return b""
        entry = self._resolve_entry(name_or_entry)
        data_pos = self._locate_data(entry)
        assert self._fh is not None

        if entry.method == _METHOD_STORED:
            self._fh.seek(data_pos)
            return self._fh.read(min(num_bytes, entry.compressed_size))

        if entry.method == _METHOD_DEFLATED:
            self._fh.seek(data_pos)
            remaining = entry.compressed_size
            decomp = zlib.decompressobj(-zlib.MAX_WBITS)
            chunks: list[bytes] = []
            got = 0
            try:
                while remaining > 0 and got < num_bytes:
                    chunk = self._fh.read(min(4096, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    part = decomp.decompress(chunk, num_bytes - got)
                    if part:
                        chunks.append(part)
                        got += len(part)
                    if decomp.eof:
                        break
                if got < num_bytes:
                    tail = decomp.flush()
                    if tail:
                        chunks.append(tail[: num_bytes - got])
                return b"".join(chunks)[:num_bytes]
            except zlib.error:
                return b""

        return b""

    def is_class_entry(self, entry: JavaZipEntry) -> bool:
        """True if entry is named like a .class (including fake .class/) or starts with 0xCAFEBABE."""
        if entry.looks_like_class_name:
            return True
        if entry.is_dir:
            return False
        if entry.uncompressed_size != 0 and entry.uncompressed_size < 4:
            return False
        return self.read_header(entry, 4) == CLASS_MAGIC
