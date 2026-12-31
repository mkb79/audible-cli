"""Minimal ISO-BMFF/CENC helpers for 'cenc' (AES-CTR) fragmented MP4 files."""

from __future__ import annotations

import struct
from dataclasses import dataclass


def _boxes(buf: bytes, start: int, end: int):
    pos = start
    while pos + 8 <= end:
        size, typ = struct.unpack_from(">I4s", buf, pos)
        header = 8
        if size == 1:
            size = struct.unpack_from(">Q", buf, pos + 8)[0]
            header = 16
        elif size == 0:
            size = end - pos
        if size < header:
            break
        yield typ, pos, pos + header, pos + size
        pos += size


def _find(buf: bytes, path: bytes, start: int = 0, end: int | None = None):
    """Yield (box_start, body_start, box_end) for boxes matching ``a/b/c``."""
    if end is None:
        end = len(buf)
    head, _, rest = path.partition(b"/")
    for typ, bs, body, be in _boxes(buf, start, end):
        if typ != head:
            continue
        if rest:
            yield from _find(buf, rest, body, be)
        else:
            yield bs, body, be


@dataclass(frozen=True)
class Sample:
    offset: int
    size: int
    iv: int  # 128-bit initial counter block as integer


@dataclass
class CencMp4:
    key_id: str  # 16 bytes as hex
    iv_size: int
    samples: list[Sample]
    data: bytes

    @property
    def frame_size(self) -> int:
        sizes = {s.size for s in self.samples}
        if len(sizes) != 1:
            raise ValueError(
                f"variable sample sizes {sorted(sizes)[:5]}, not supported"
            )
        return sizes.pop()

    def continuous_counter(self) -> bool:
        """True if every IV increments by exactly size/16 blocks (one AES-CTR stream)."""
        step = self.frame_size // 16
        return all(
            b.iv - a.iv == step
            for a, b in zip(self.samples, self.samples[1:], strict=False)
        )

    def runs(self) -> list[list[int]]:
        """Contiguous [fileOffset, frameCount] runs of sample data."""
        size = self.frame_size
        runs: list[list[int]] = []
        start, count = self.samples[0].offset, 1
        for a, b in zip(self.samples, self.samples[1:], strict=False):
            if a.offset + size == b.offset:
                count += 1
            else:
                runs.append([start, count])
                start, count = b.offset, 1
        runs.append([start, count])
        return runs


def parse_cenc_mp4(data: bytes) -> CencMp4:  # noqa: C901 (a box parser is branchy by nature)
    key_id = iv_size = None
    for _, body, _ in _find(data, b"moov/trak/mdia/minf/stbl/stsd"):
        count = struct.unpack_from(">I", data, body + 4)[0]
        pos = body + 8
        for _ in range(count):
            size, typ = struct.unpack_from(">I4s", data, pos)
            if typ in (b"enca", b"encv"):
                # AudioSampleEntry v0: 8 (hdr) + 28 bytes of entry fields
                for _, tenc_body, tenc_end in _find(
                    data, b"sinf/schi/tenc", pos + 36, pos + size
                ):
                    box = data[tenc_body:tenc_end]
                    # version(1) flags(3) then either 3 or 4 bytes before KID,
                    # depending on whether the packager emitted an extra
                    # reserved byte. Pick the layout that validates.
                    candidates = []
                    if len(box) >= 23:
                        candidates.append((box[5], box[6], box[7:23]))
                    if len(box) >= 24:
                        candidates.append((box[6], box[7], box[8:24]))
                    for is_encrypted, size, kid in candidates:
                        if is_encrypted in (0, 1) and size in (0, 8, 16):
                            iv_size = size
                            key_id = kid.hex()
                            break
            pos += size
    if key_id is None:
        raise ValueError("no tenc box found: not a CENC MP4")

    samples: list[Sample] = []
    for moof_start, moof_body, moof_end in _find(data, b"moof"):
        tfhd = next(_find(data, b"traf/tfhd", moof_body, moof_end), None)
        trun = next(_find(data, b"traf/trun", moof_body, moof_end), None)
        senc = next(_find(data, b"traf/senc", moof_body, moof_end), None)
        if tfhd is None or trun is None or senc is None:
            continue
        _, tb, _ = tfhd
        flags = struct.unpack_from(">I", data, tb)[0] & 0xFFFFFF
        p = tb + 4
        p += 4  # track_ID
        base_offset = None
        if flags & 0x1:  # base_data_offset
            base_offset = struct.unpack_from(">Q", data, p)[0]
            p += 8
        if flags & 0x2:  # sample_description_index
            p += 4
        default_size = None
        if flags & 0x8:  # default_sample_duration
            p += 4
        if flags & 0x10:  # default_sample_size
            default_size = struct.unpack_from(">I", data, p)[0]
        if flags & 0x20:  # default_sample_flags
            p += 4
        default_base_is_moof = bool(flags & 0x20000)

        _, rb, _ = trun
        tflags = struct.unpack_from(">I", data, rb)[0] & 0xFFFFFF
        p = rb + 4
        count = struct.unpack_from(">I", data, p)[0]
        p += 4
        data_offset = 0
        if tflags & 0x1:
            data_offset = struct.unpack_from(">i", data, p)[0]
            p += 4
        if tflags & 0x4:
            p += 4
        sizes = []
        for _ in range(count):
            if tflags & 0x100:
                p += 4
            size = default_size
            if tflags & 0x200:
                size = struct.unpack_from(">I", data, p)[0]
                p += 4
            if tflags & 0x400:
                p += 4
            if tflags & 0x800:
                p += 4
            sizes.append(size)

        _, sb, _ = senc
        p = sb + 4
        scount = struct.unpack_from(">I", data, p)[0]
        p += 4
        ivs = []
        for _ in range(scount):
            ivs.append(int.from_bytes(data[p : p + iv_size], "big"))
            p += iv_size
        if data[sb]:  # version 1: subsample entries follow each IV
            raise ValueError("senc subsample entries are not supported")

        if base_offset is None:
            # default_base_is_moof is relative to the moof *box* start
            base_offset = moof_start if default_base_is_moof else 0
        offset = base_offset + data_offset
        for i, size in enumerate(sizes):
            samples.append(Sample(offset, size, ivs[i]))
            offset += size
    if not samples:
        raise ValueError("no samples found")
    return CencMp4(key_id=key_id, iv_size=iv_size, samples=samples, data=data)


def _box(typ: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), typ) + payload


def _rebuild_stsd(body: bytes) -> bytes:
    count = struct.unpack_from(">I", body, 4)[0]
    out = bytearray(body[:8])
    pos = 8
    for _ in range(count):
        size, typ = struct.unpack_from(">I4s", body, pos)
        entry = body[pos + 8 : pos + size]
        if typ in (b"enca", b"encv"):
            # AudioSampleEntry v0 header is 28 bytes; children (dec3, sinf) follow
            fixed, rest = entry[:28], bytearray()
            for ct, cstart, _cbody, cend in _boxes(entry, 28, len(entry)):
                if ct != b"sinf":
                    rest += entry[cstart:cend]
            entry = fixed + rest
            typ = b"ec-3"
        out += struct.pack(">I4s", 8 + len(entry), typ) + entry
        pos += size
    return bytes(out)


def _rebuild_container(body: bytes, path: list[bytes]) -> bytes:
    out = bytearray()
    for typ, _start, bs, be in _boxes(body, 0, len(body)):
        inner = body[bs:be]
        if typ == path[0]:
            inner = (
                _rebuild_stsd(inner)
                if len(path) == 1
                else _rebuild_container(inner, path[1:])
            )
        out += _box(typ, inner)
    return bytes(out)


def remux_clear(data: bytes, plain: bytes, frame_size: int) -> bytes:
    """Rebuild an unencrypted MP4 in the original structure from ciphertext + plaintext."""
    out = bytearray()
    pos = pending = ppos = 0
    while pos + 8 <= len(data):
        size, typ = struct.unpack_from(">I4s", data, pos)
        if size == 1:
            size = struct.unpack_from(">Q", data, pos + 8)[0]
        body = data[pos + 8 : pos + size]
        if typ == b"moov":
            rebuilt = bytearray()
            for t2, _s2, b2, e2 in _boxes(body, 0, len(body)):
                if t2 == b"pssh":  # DRM system data, meaningless without encryption
                    continue
                inner = body[b2:e2]
                if t2 == b"trak":
                    inner = _rebuild_container(
                        inner, [b"mdia", b"minf", b"stbl", b"stsd"]
                    )
                rebuilt += _box(t2, inner)
            out += _box(typ, bytes(rebuilt))
        elif typ == b"moof":
            stripped = bytearray()
            for t2, _s2, b2, e2 in _boxes(body, 0, len(body)):
                inner = body[b2:e2]
                if t2 == b"traf":
                    traf = bytearray()
                    for _t3, s3, _b3, e3 in _boxes(inner, 0, len(inner)):
                        if _t3 in (b"senc", b"saiz", b"saio"):
                            continue
                        traf += inner[s3:e3]
                    inner = bytes(traf)
                stripped += _box(t2, inner)
            delta = len(body) - len(stripped)
            pending = 0
            rebuilt = bytearray()
            for t2, _s2, b2, e2 in _boxes(stripped, 0, len(stripped)):
                inner = stripped[b2:e2]
                if t2 == b"traf":
                    traf = bytearray()
                    for t3, s3, b3, e3 in _boxes(inner, 0, len(inner)):
                        piece = bytearray(inner[b3:e3])
                        if t3 == b"trun":
                            flags = struct.unpack_from(">I", piece, 0)[0] & 0xFFFFFF
                            pending = struct.unpack_from(">I", piece, 4)[0]
                            if flags & 0x1:
                                off = struct.unpack_from(">i", piece, 8)[0]
                                struct.pack_into(">i", piece, 8, off - delta)
                        traf += inner[s3:b3] + piece
                    inner = bytes(traf)
                rebuilt += _box(t2, inner)
            out += _box(typ, bytes(rebuilt))
        elif typ == b"mdat":
            if len(body) != pending * frame_size:
                raise ValueError(
                    f"mdat has {len(body)} bytes, expected {pending * frame_size}"
                )
            out += _box(typ, plain[ppos : ppos + pending * frame_size])
            ppos += pending * frame_size
        elif typ in (b"pssh", b"sidx"):
            pass
        else:
            out += data[pos : pos + size]
        pos += size
    if ppos != len(plain):
        raise ValueError(f"consumed {ppos} of {len(plain)} plaintext bytes")
    return bytes(out)
