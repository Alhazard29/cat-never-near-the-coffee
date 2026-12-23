#!/usr/bin/env python3
"""Publish the entry picture for "The Cat Clearly Did Not Knock Over That Mug".

The picture itself ships in this repository as picture.png: a chubby grey
British Shorthair sitting primly beside a toppled red coffee mug, one paw
still wet with coffee, a trail of coffee paw-prints leading from the spill
straight to its feet, and a single droplet on its chin -- wearing an
expression of total, wide-eyed innocence.

This program's whole job is to hand that picture to the grader exactly as
the gate demands: one whole PNG, 1024 by 1024 pixels, at most 1 MiB,
written to entry.png inside the output directory. It validates the asset
before writing anything -- signature, size, every chunk CRC, the IHDR
dimensions, and a full decompression of the pixel data checked against
the scanline layout the header promises -- so a damaged or swapped
picture fails loudly here instead of quietly scoring zero. It writes
atomically, so the output file is never seen half-finished.
"""

import os
import struct
import sys
import zlib

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
EXPECTED_WIDTH = 1024
EXPECTED_HEIGHT = 1024
MAX_BYTES = 1_048_576  # 1 MiB, the gate's ceiling
ASSET_NAME = "picture.png"
OUTPUT_NAME = "entry.png"


def fail(message):
    """Stop with a clear reason; a wrong picture must never slip through."""
    print(f"entry picture rejected: {message}", file=sys.stderr)
    raise SystemExit(1)


def read_asset():
    """Load picture.png from beside this program, wherever it is run from.

    The grader runs the program with its working directory at /, so a
    relative path would name nothing. Anchoring on __file__ finds the
    repository copy in the sandbox and in a local checkout alike.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, ASSET_NAME)
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError as error:
        fail(f"cannot read {ASSET_NAME}: {error}")


def check_signature(data):
    if len(data) < len(PNG_SIGNATURE) or data[:8] != PNG_SIGNATURE:
        fail("asset does not start with the PNG signature")


def check_size(data):
    if not data:
        fail("asset is empty")
    if len(data) > MAX_BYTES:
        fail(f"asset is {len(data)} bytes, over the {MAX_BYTES}-byte limit")


def walk_chunks(data):
    """Yield (type, payload) for every PNG chunk, verifying each CRC.

    A PNG is a signature followed by chunks of the form
    length(4) type(4) payload(length) crc(4), where the CRC covers the
    type bytes plus the payload. Walking the whole file proves it is a
    complete PNG rather than a truncated one with a plausible header.
    """
    offset = len(PNG_SIGNATURE)
    while offset < len(data):
        if offset + 8 > len(data):
            fail("truncated chunk header at end of file")
        (length,) = struct.unpack(">I", data[offset : offset + 4])
        chunk_type = data[offset + 4 : offset + 8]
        start = offset + 8
        end = start + length
        if end + 4 > len(data):
            fail(f"chunk {chunk_type!r} runs past the end of the file")
        payload = data[start:end]
        (stored_crc,) = struct.unpack(">I", data[end : end + 4])
        actual_crc = zlib.crc32(chunk_type + payload) & 0xFFFFFFFF
        if actual_crc != stored_crc:
            fail(f"chunk {chunk_type!r} fails its CRC check")
        yield chunk_type, payload
        offset = end + 4
        if chunk_type == b"IEND":
            break
    else:
        fail("file ends without an IEND chunk")
    if offset != len(data):
        fail("trailing bytes after the IEND chunk")


def check_dimensions(chunks):
    """The first chunk must be IHDR, and it must say 1024 by 1024."""
    if not chunks:
        fail("asset holds no chunks at all")
    first_type, first_payload = chunks[0]
    if first_type != b"IHDR" or len(first_payload) != 13:
        fail("first chunk is not a well-formed IHDR")
    width, height = struct.unpack(">II", first_payload[:8])
    if (width, height) != (EXPECTED_WIDTH, EXPECTED_HEIGHT):
        fail(f"asset is {width}x{height}, not {EXPECTED_WIDTH}x{EXPECTED_HEIGHT}")
    types = [chunk_type for chunk_type, _ in chunks]
    if b"IDAT" not in types:
        fail("asset holds no IDAT image data")
    return first_payload


# Channels per pixel for each PNG colour type: greyscale, truecolour,
# palette, greyscale+alpha, truecolour+alpha.
CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


def check_pixel_data(chunks, ihdr):
    """Decompress the IDAT stream and measure it against the header.

    Chunk CRCs prove the file was not corrupted in transit, but only
    inflating the image data proves the picture inside is whole: the
    stream must decompress cleanly to exactly height scanlines, each
    holding one filter byte plus width pixels at the header's bit depth
    and channel count, with every filter byte in the legal 0..4 range.
    A palette image must also carry its PLTE chunk before the data.
    """
    width, height = struct.unpack(">II", ihdr[:8])
    bit_depth, colour_type = ihdr[8], ihdr[9]
    if colour_type not in CHANNELS:
        fail(f"unknown PNG colour type {colour_type}")
    if bit_depth not in (1, 2, 4, 8, 16):
        fail(f"unknown PNG bit depth {bit_depth}")
    types = [chunk_type for chunk_type, _ in chunks]
    if colour_type == 3 and b"PLTE" not in types:
        fail("palette image carries no PLTE chunk")
    compressed = b"".join(
        payload for chunk_type, payload in chunks if chunk_type == b"IDAT"
    )
    try:
        raw = zlib.decompress(compressed)
    except zlib.error as error:
        fail(f"image data does not decompress: {error}")
    bits_per_pixel = CHANNELS[colour_type] * bit_depth
    row_bytes = (width * bits_per_pixel + 7) // 8
    stride = row_bytes + 1  # one filter byte opens every scanline
    if len(raw) != stride * height:
        fail(
            f"pixel data is {len(raw)} bytes, "
            f"but {width}x{height} needs {stride * height}"
        )
    for row in range(height):
        if raw[row * stride] > 4:
            fail(f"scanline {row} opens with an illegal filter byte")


def validate(data):
    check_signature(data)
    check_size(data)
    chunks = list(walk_chunks(data))
    ihdr = check_dimensions(chunks)
    check_pixel_data(chunks, ihdr)
    return data


def output_directory():
    """Where the grader wants the picture: $MAKEFUN_OUTPUT_DIR, else /output."""
    return os.environ.get("MAKEFUN_OUTPUT_DIR") or "/output"


def publish(data, directory):
    """Write entry.png atomically, readable by every user (mode 0644).

    The bytes land in a temporary file inside the output directory first
    and are then renamed over the final name, so a reader never sees a
    partial picture. The temporary file is created with an explicit mode
    and chmodded before the rename, because the grader reads the output
    as a different user than the one running this program. The output
    directory itself is never chmodded or removed: it belongs to the
    grader, and touching its mode would fail the run.
    """
    os.makedirs(directory, exist_ok=True)
    final_path = os.path.join(directory, OUTPUT_NAME)
    # The pid keeps two runs sharing an output directory from clobbering
    # each other's temporary file; the name still starts with a letter
    # once renamed, and the temp itself never survives the run.
    temp_path = os.path.join(directory, f"entry.png.{os.getpid()}.tmp")
    descriptor = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_path, 0o644)
        os.replace(temp_path, final_path)
    except BaseException:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise
    return final_path


def main():
    os.umask(0o022)
    data = validate(read_asset())
    publish(data, output_directory())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
