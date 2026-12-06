"""Generate our own document/magnifier ICO with the Python standard library."""
from pathlib import Path
import struct
import zlib


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def icon_png(size=128):
    rows = bytearray()
    for y in range(size):
        rows.append(0)
        for x in range(size):
            u, v = x / size, y / size
            color = (230, 244, 242, 255)
            if .22 < u < .72 and .13 < v < .83:
                color = (255, 255, 255, 255)
                if u < .245 or u > .695 or v < .155 or v > .805:
                    color = (33, 91, 103, 255)
            if .30 < u < .61 and any(abs(v - line) < .012 for line in (.30, .40, .50, .60)):
                color = (139, 179, 183, 255)
            radius = ((u - .64) ** 2 + (v - .62) ** 2) ** .5
            if .15 < radius < .195 or (.73 < u < .91 and abs(v - u + .02) < .038):
                color = (15, 108, 113, 255)
            rows.extend(color)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b""))


def main():
    png = icon_png()
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", 128, 128, 0, 0, 1, 32, len(png), 22)
    target = Path(__file__).resolve().parents[1] / "src/local_crawler/desktop/assets/app.ico"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(header + entry + png)


if __name__ == "__main__":
    main()
