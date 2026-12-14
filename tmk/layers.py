"""Universal layer-typed TMK2 container (Milestone 2, Issue #7).

Every persistent tmk-os layer (the repo-owned Base ROM, the user's file overlay, compiled user code, and future
reflex / memory / evolution / pack layers) is one file: a fixed 64-byte little-endian header + an opaque payload.

  offset size field
       0    4 magic          b"TMK2"
       4    2 format_version FORMAT_VERSION (container layout)
       6    2 abi_version    ABI_VERSION (payload/kernel ABI generation)
       8    2 layer_type     LayerType (BASE=0 USER_FS=1 USER_CODE=2 REFLEX=3 MEMORY=4 EVO=5 PACK=6 SECURITY=7 POLICY=8
                              CONTEXT=9 TRACE=10 HISTORY=11)
      10    2 flags          FLAG_MANIFEST | FLAG_PRIVATE | FLAG_READ_ONLY (0 in files made before Issue #15)
      12    4 reserved       0
      16   32 base_abi_hash  SHA-256 of the Base ROM ABI the layer was built against (compute_base_abi_hash)
      48    8 payload_size   uint64, must equal file size - 64
      56    8 checksum       uint64 = first 8 bytes of BLAKE2b over header (checksum field zeroed) + payload

With FLAG_MANIFEST the payload area is: uint32 size of the manifest, the manifest (JSON, tmk/manifest.py), then the body.
Layer.payload is always the body alone, so the code of a layer does not see the manifest. FLAG_PRIVATE is set on every layer that holds
personal data (PRIVATE_TYPES) whatever the caller passes: such a layer is never exported. FLAG_READ_ONLY marks a layer that
only its installer may replace (security.tmk, imported packs).

read_layer() bounds-checks the size against the file before reading the payload and verifies the checksum before
the payload is trusted; any mismatch raises LayerError with a clear reason (callers fall back safely).
write_layer() is atomic: temp file in the same dir + fsync + rename + dir fsync."""

from __future__ import annotations

import enum
import hashlib
import json
import os
import struct
from dataclasses import dataclass

MAGIC = b"TMK2"
FORMAT_VERSION = 1
ABI_VERSION = 1
HEADER = struct.Struct("<4sHHHHI32sQQ")
HEADER_SIZE = HEADER.size   # 64
_LEN = struct.Struct("<I")
FLAG_MANIFEST, FLAG_PRIVATE, FLAG_READ_ONLY = 1, 2, 4
MAX_MANIFEST = 64 * 1024
MAX_PAYLOAD = 1 << 32       # sanity bound (4 GiB) before anything is allocated


class LayerType(enum.IntEnum):
    BASE = 0
    USER_FS = 1
    USER_CODE = 2
    REFLEX = 3
    MEMORY = 4
    EVO = 5
    PACK = 6
    SECURITY = 7
    POLICY = 8
    CONTEXT = 9
    TRACE = 10
    HISTORY = 11


PRIVATE_TYPES = frozenset({LayerType.USER_FS, LayerType.REFLEX, LayerType.MEMORY, LayerType.EVO, LayerType.CONTEXT, LayerType.TRACE, LayerType.HISTORY})


class LayerError(ValueError):
    pass


@dataclass
class Layer:
    layer_type: LayerType
    base_abi_hash: bytes
    payload: bytes
    format_version: int = FORMAT_VERSION
    abi_version: int = ABI_VERSION
    flags: int = 0
    manifest: bytes = b""   # the raw manifest block; b"" for a layer without one

    @property
    def private(self):
        return self.layer_type in PRIVATE_TYPES or bool(self.flags & FLAG_PRIVATE)


def _checksum(header_zeroed: bytes, payload: bytes) -> int:
    h = hashlib.blake2b(digest_size=8)
    h.update(header_zeroed)
    h.update(payload)
    return int.from_bytes(h.digest(), "little")


def _norm_hash(base_abi_hash) -> bytes:
    if isinstance(base_abi_hash, str):
        base_abi_hash = bytes.fromhex(base_abi_hash)
    base_abi_hash = bytes(base_abi_hash or b"")
    if len(base_abi_hash) != 32:
        raise LayerError(f"base_abi_hash must be 32 bytes, got {len(base_abi_hash)}")
    return base_abi_hash


def encode_layer(layer_type, payload: bytes, base_abi_hash, flags=0, manifest=b"") -> bytes:
    """The bytes of a layer file. This is the codec only: a layer of a state dir is written by manifest.commit(), which makes and
    checks the manifest."""
    lt = LayerType(layer_type)
    bh = _norm_hash(base_abi_hash)
    if len(manifest) > MAX_MANIFEST:
        raise LayerError(f"the manifest is {len(manifest)} bytes; at most {MAX_MANIFEST}")
    flags = flags & ~FLAG_MANIFEST | (FLAG_MANIFEST if manifest else 0) | (FLAG_PRIVATE if lt in PRIVATE_TYPES else 0)
    area = (_LEN.pack(len(manifest)) + bytes(manifest) if manifest else b"") + bytes(payload)
    hdr0 = HEADER.pack(MAGIC, FORMAT_VERSION, ABI_VERSION, int(lt), flags, 0, bh, len(area), 0)
    return HEADER.pack(MAGIC, FORMAT_VERSION, ABI_VERSION, int(lt), flags, 0, bh, len(area), _checksum(hdr0, area)) + area


def _manifest_size(area: bytes, size) -> int:
    """The size of the manifest block at the start of a payload area of `size` bytes, bounds-checked."""
    n = _LEN.unpack_from(area, 0)[0] if len(area) >= _LEN.size else 0
    if not 0 < n <= MAX_MANIFEST or _LEN.size + n > size:
        raise LayerError("manifest block out of bounds")
    return n


def decode_layer(data: bytes, expected_type=None) -> Layer:
    if len(data) < HEADER_SIZE:
        raise LayerError(f"truncated header ({len(data)} < {HEADER_SIZE} bytes)")
    magic, fv, av, lt, flags, _res, bh, size, csum = HEADER.unpack_from(data, 0)
    if magic != MAGIC:
        raise LayerError(f"bad magic {magic!r}")
    if fv != FORMAT_VERSION:
        raise LayerError(f"unsupported format version {fv}")
    try:
        lt = LayerType(lt)
    except ValueError:
        raise LayerError(f"unknown layer_type {lt}") from None
    if expected_type is not None and lt != LayerType(expected_type):
        raise LayerError(f"layer_type {lt.name}, expected {LayerType(expected_type).name}")
    if size > MAX_PAYLOAD or HEADER_SIZE + size != len(data):
        raise LayerError(f"payload_size {size} does not match file size {len(data)}")
    payload = data[HEADER_SIZE:]
    hdr0 = HEADER.pack(magic, fv, av, int(lt), flags, _res, bh, size, 0)
    if _checksum(hdr0, payload) != csum:
        raise LayerError("checksum mismatch")
    manifest = b""
    if flags & FLAG_MANIFEST:
        n = _LEN.size + _manifest_size(payload, len(payload))
        manifest, payload = payload[_LEN.size:n], payload[n:]
    return Layer(lt, bh, payload, fv, av, flags, manifest)


def fsync_dir(d):
    try:
        fd = os.open(d, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def unique_suffix():
    """pid.time_ns.rand: never collides across processes, threads or same-second calls."""
    import time as _t
    import uuid as _u

    return f"{os.getpid()}.{_t.time_ns()}.{_u.uuid4().hex[:8]}"


def atomic_write(path, data: bytes, mode=None, before_replace=None):
    """Temp file in the same directory + fsync + rename + directory fsync. mode (for example 0o600) is the permission the file is
    created with, so a private layer is never readable by others, not even for a moment. before_replace() runs once the new bytes are safely
    in the temp file and before the rename: a disk that is full fails before anything else has been touched."""
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    tmp = f"{path}.tmp.{unique_suffix()}"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666 if mode is None else mode)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if before_replace:
            before_replace()
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    fsync_dir(d)


def write_layer(path, layer_type, payload: bytes, base_abi_hash, flags=0, manifest=b"") -> int:
    data = encode_layer(layer_type, payload, base_abi_hash, flags, manifest)
    atomic_write(path, data)
    return len(data)


def read_layer(path, expected_type=None) -> Layer:
    """Bounds-checked load: the header is read first and payload_size checked against the file size before the
    payload is read (a corrupt huge size never allocates)."""
    try:
        with open(path, "rb") as f:
            st = os.fstat(f.fileno())
            head = f.read(HEADER_SIZE)
            if len(head) == HEADER_SIZE:
                size = HEADER.unpack_from(head, 0)[7]
                if HEADER_SIZE + size != st.st_size:
                    raise LayerError(f"payload_size {size} does not match file size {st.st_size}")
            data = head + f.read()
    except OSError as e:
        raise LayerError(f"unreadable: {e}") from None
    return decode_layer(data, expected_type)


def read_head(path) -> Layer:
    """The header and the manifest only, payload b"": what introspection needs, whatever the size of the body. The sizes are checked
    against the file; the checksum is not (that needs the body), so this is for showing a layer, never for mounting one."""
    try:
        with open(path, "rb") as f:
            file_size = os.fstat(f.fileno()).st_size
            head = f.read(HEADER_SIZE)
            if len(head) < HEADER_SIZE:
                raise LayerError(f"truncated header ({len(head)} < {HEADER_SIZE} bytes)")
            magic, fv, av, lt, flags, _res, bh, size, _ = HEADER.unpack(head)
            if magic != MAGIC or fv != FORMAT_VERSION or HEADER_SIZE + size != file_size:
                raise LayerError("not a TMK2 layer, or a damaged one")
            manifest = b""
            if flags & FLAG_MANIFEST:
                manifest = f.read(_manifest_size(f.read(_LEN.size), size))
    except OSError as e:
        raise LayerError(f"unreadable: {e}") from None
    try:
        return Layer(LayerType(lt), bh, b"", fv, av, flags, manifest)
    except ValueError:
        raise LayerError(f"unknown layer_type {lt}") from None


def validate_layer(path, expected_type=None):
    """(ok, reason)."""
    try:
        read_layer(path, expected_type)
        return True, ""
    except LayerError as e:
        return False, str(e)


def compute_base_abi_hash(program_txt) -> bytes:
    """SHA-256 fingerprint of the Base ROM: the lowered instruction layout (program .txt), the exported kernel symbol
    table (.ksyms.json: tmk_putc / tmk_wfs_open / ext_dispatch ... addresses spliced tools link against) and the baked
    weights (.bin: a fix in the interpreter graph changes them and not the program, see #14). When it changes, the
    user's working kernel is reset to the new ROM and their tools are rebuilt."""
    from .kernel import ksyms_path

    h = hashlib.sha256(b"tmk-base-abi\0")
    with open(program_txt, "rb") as f:
        h.update(hashlib.sha256(f.read()).digest())
    ks = ksyms_path(program_txt)
    if os.path.exists(ks):
        with open(ks) as f:
            syms = json.load(f)
        syms.pop("data", None)   # data addresses are for the host's DMA mount; tools do not link against them
        h.update(json.dumps(syms, sort_keys=True).encode())
    weights = os.path.splitext(program_txt)[0] + ".bin"
    if os.path.exists(weights):
        with open(weights, "rb") as f:
            h.update(hashlib.file_digest(f, "sha256").digest())
    return h.digest()
