"""Pack the existing PNG representations when iconutil is unavailable."""

import struct
import sys
from pathlib import Path


def pack(folder: Path, destination: Path) -> None:
    chunks = []
    for code, size, scale in (
        ("icp4", 16, 1), ("ic11", 16, 2), ("icp5", 32, 1), ("ic12", 32, 2),
        ("ic07", 128, 1), ("ic13", 128, 2), ("ic08", 256, 1), ("ic14", 256, 2),
        ("ic09", 512, 1), ("ic10", 512, 2),
    ):
        suffix = "@2x" if scale == 2 else ""
        data = (folder / f"icon_{size}x{size}{suffix}.png").read_bytes()
        if data[:8] != bytes.fromhex("89504e470d0a1a0a") or (
            struct.unpack(">II", data[16:24]) != (size * scale,) * 2
        ):
            raise ValueError(f"Invalid icon representation {code}")
        chunks.append(struct.pack(">4sI", code.encode(), len(data) + 8) + data)
    payload = b"".join(chunks)
    destination.write_bytes(struct.pack(">4sI", b"icns", len(payload) + 8) + payload)


if __name__ == "__main__":
    pack(Path(sys.argv[1]), Path(sys.argv[2]))
