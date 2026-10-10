"""The texture estimate: width * height * bytes per pixel * mip factor, capped by the importer."""

import struct
from pathlib import Path

import pytest

from mr_guardian.models.review import Finding
from tests.factories import changed_file, findings_for, make_input, make_rule


def png(width: int, height: int) -> bytes:
    return b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + struct.pack(">II", width, height)


def tga(width: int, height: int) -> bytes:
    return bytes(12) + struct.pack("<HH", width, height) + bytes(2)


def psd(width: int, height: int) -> bytes:
    return b"8BPS\0\1" + bytes(6) + struct.pack(">HII", 3, height, width)


def jpg(width: int, height: int) -> bytes:
    def segment(marker: int, body: bytes) -> bytes:
        return bytes([0xFF, marker]) + struct.pack(">H", len(body) + 2) + body

    def frame(width: int, height: int) -> bytes:
        return segment(0xC0, struct.pack(">BHH", 8, height, width) + bytes(10))

    preview = segment(0xE1, b"Exif\0\0\xff\xd8" + frame(160, 120) + bytes(20_000))
    huffman_table = segment(0xC4, bytes(30))
    return b"\xff\xd8" + preview + huffman_table + frame(width, height)


def importer(*, max_size: int = 8192, compression: int = 0, mips: int = 0) -> str:
    return (
        "TextureImporter:\n"
        f"  mipmaps:\n    enableMipMap: {mips}\n"
        "  platformSettings:\n"
        "  - buildTarget: Android\n    maxTextureSize: 32\n    textureCompression: 1\n"
        "  - buildTarget: DefaultTexturePlatform\n"
        f"    maxTextureSize: {max_size}\n    textureCompression: {compression}\n"
    )


def evaluate(root: Path, name: str, block_mb: int) -> list[Finding]:
    rule = make_rule("UNITY-ASSET-MEMORY-001", parameters={"threshold": {"block_mb": block_mb}})
    return findings_for(rule, make_input(changed_file(name)), repo_root=root)


@pytest.mark.parametrize(
    ("name", "data", "meta", "megabytes"),
    [
        pytest.param("a.png", png(4096, 4096), importer(), 64, id="uncompressed"),
        pytest.param("a.png", png(4096, 4096), importer(mips=1), 85, id="mipmaps-add-a-third"),
        pytest.param("a.png", png(4096, 4096), importer(compression=1), 16, id="compressed"),
        pytest.param("a.png", png(4096, 4096), importer(max_size=2048), 16, id="importer-cap"),
        pytest.param("a.tga", tga(4096, 2048), importer(), 32, id="tga-little-endian"),
        pytest.param("a.psd", psd(4096, 2048), importer(), 32, id="psd-height-comes-first"),
        pytest.param("a.jpg", jpg(4096, 2048), importer(), 32, id="jpg-skips-its-preview"),
    ],
)
def test_estimated_megabytes(
    tmp_path: Path, name: str, data: bytes, meta: str, megabytes: int
) -> None:
    (tmp_path / name).write_bytes(data)
    (tmp_path / f"{name}.meta").write_text(meta, encoding="utf-8")

    [finding] = evaluate(tmp_path, name, block_mb=megabytes)

    assert f"~{megabytes} MB" in finding.message
    assert evaluate(tmp_path, name, block_mb=megabytes + 1) == []


@pytest.mark.parametrize(
    "in_front",
    [b"\xff" * 3, (b"\xff\xe1\xff\xff" + bytes(65_533)) * 6],
    ids=["fill bytes", "a long editing history"],
)
def test_a_jpeg_is_measured_behind_whatever_stands_in_front(
    tmp_path: Path, in_front: bytes
) -> None:
    start, rest = jpg(4096, 2048)[:2], jpg(4096, 2048)[2:]
    (tmp_path / "a.jpg").write_bytes(start + in_front + rest)
    (tmp_path / "a.jpg.meta").write_text(importer(), encoding="utf-8")

    [finding] = evaluate(tmp_path, "a.jpg", block_mb=1)

    assert "~32 MB" in finding.message


def test_a_size_that_cannot_be_read_never_blocks(tmp_path: Path) -> None:
    (tmp_path / "sky.exr").write_bytes(b"v/1\x01")
    (tmp_path / "sky.exr.meta").write_text(importer(max_size=8192), encoding="utf-8")

    [note] = evaluate(tmp_path, "sky.exr", block_mb=75)

    assert note.message.startswith("Not checked: ")
    assert evaluate(tmp_path, "sky.exr", block_mb=300) == []  # small enough at any size


@pytest.mark.parametrize("meta", [None, "", "- a list", "TextureImporter: 3", "a: [unclosed"])
def test_texture_without_a_readable_importer_is_skipped(tmp_path: Path, meta: str | None) -> None:
    (tmp_path / "a.png").write_bytes(png(4096, 4096))
    if meta is not None:
        (tmp_path / "a.png.meta").write_text(meta, encoding="utf-8")

    assert evaluate(tmp_path, "a.png", block_mb=1) == []
