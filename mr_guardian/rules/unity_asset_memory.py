"""Estimate the runtime memory of changed Unity textures.

The rule reads the texture header and its ``.meta`` from the review checkout:

    memory = width * height * bytes_per_pixel * mip_factor

``width`` and ``height`` are scaled together so the longer side fits ``maxTextureSize``,
as the Unity importer does. The figure is a budget guard, not an exact size.
"""

import struct
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml
from pydantic import AliasPath, Field

from mr_guardian.rules.base import (
    ChangedFiles,
    Limit,
    RuleEvaluationContext,
    RuleParameters,
    Violation,
    implementation,
)
from mr_guardian.rules.files import lfs_note, reviewable_files

_TEXTURE_SUFFIXES = {".png", ".tga", ".psd", ".exr", ".tif", ".tiff", ".jpg", ".jpeg"}
_DEFAULT_MAX_TEXTURE_SIZE = 2048
_MIP_FACTOR = 4 / 3
_BYTES_PER_MB = 1024 * 1024
# The list of sprites follows every setting read here and can be megabytes long. CSafeLoader would
# be faster, but before Python 3.14 one deeply nested file makes it crash the whole process.
_SPRITE_LIST = b"\n  spriteSheet:"


class MemoryBudget(RuleParameters):
    """The most megabytes one texture may take."""

    changed_files: ChangedFiles = ()
    maximum: Limit = Field(default=75, validation_alias=AliasPath("threshold", "block_mb"))
    warn_at: Limit | None = Field(  # reserved by the policy file, not checked yet
        default=None, validation_alias=AliasPath("threshold", "warn_mb")
    )


@implementation("unity_asset_memory_delta", MemoryBudget)
def asset_memory(context: RuleEvaluationContext, budget: MemoryBudget) -> Iterator[Violation]:
    """Flag textures whose estimated memory reaches the budget."""
    pointers: list[Path] = []
    for texture in _changed_textures(context, budget):
        if context.is_lfs_pointer(texture):
            pointers.append(texture)
            continue
        megabytes = _estimate_megabytes(context, texture)
        if megabytes is None or megabytes < budget.maximum:
            continue
        if _image_dimensions(context, texture) is None:  # never block on a guess
            yield Violation(
                f"the size of {texture.as_posix()} cannot be read, so its memory is unknown.",
                texture,
                is_note=True,
            )
            continue
        yield Violation(
            f"Estimated texture memory ~{megabytes:.0f} MB for {texture.as_posix()} exceeds "
            f"the {budget.maximum} MB budget. Lower Max Size, enable compression, or split "
            "the texture.",
            texture,
        )
    yield from lfs_note(pointers, "the memory of the image")


def _changed_textures(context: RuleEvaluationContext, budget: MemoryBudget) -> Iterator[Path]:
    """Yield each texture once; changed import settings (``.meta``) count as a change."""
    paths = (file.path for file in reviewable_files(context, budget.changed_files))
    textures = dict.fromkeys(p.with_suffix("") if p.suffix == ".meta" else p for p in paths)
    return (path for path in textures if path.suffix.lower() in _TEXTURE_SUFFIXES)


def _estimate_megabytes(context: RuleEvaluationContext, texture: Path) -> float | None:
    importer = _texture_importer(context, texture)
    if importer is None:
        return None
    platform = _default_platform(importer)
    max_size = next(
        (
            size
            for size in (platform.get("maxTextureSize"), importer.get("maxTextureSize"))
            if isinstance(size, int) and size > 0
        ),
        _DEFAULT_MAX_TEXTURE_SIZE,
    )
    width, height = _image_dimensions(context, texture) or (max_size, max_size)
    scale = min(1.0, max_size / max(width, height))
    # 0 is uncompressed RGBA32; 1, 2 and 3 are block-compressed at about 8 bits per pixel.
    bytes_per_pixel = 4 if platform.get("textureCompression") == 0 else 1
    mips = _MIP_FACTOR if _mipmaps_enabled(importer) else 1.0
    return width * scale * height * scale * bytes_per_pixel * mips / _BYTES_PER_MB


def _texture_importer(context: RuleEvaluationContext, texture: Path) -> dict[str, Any] | None:
    meta = context.read_changed_bytes(texture.with_name(texture.name + ".meta"))
    try:
        loaded = yaml.safe_load(meta.partition(_SPRITE_LIST)[0]) if meta else None
    except (yaml.YAMLError, ValueError):  # ValueError: impossible dates such as 2024-13-45
        return None
    importer = loaded.get("TextureImporter") if isinstance(loaded, dict) else None
    return importer if isinstance(importer, dict) else None


def _default_platform(importer: dict[str, Any]) -> dict[str, Any]:
    settings = importer.get("platformSettings")
    entries = [entry for entry in settings or [] if isinstance(entry, dict)]
    default = (e for e in entries if e.get("buildTarget") == "DefaultTexturePlatform")
    return next(default, entries[0] if entries else {})


def _mipmaps_enabled(importer: dict[str, Any]) -> bool:
    mipmaps = importer.get("mipmaps")
    source = mipmaps if isinstance(mipmaps, dict) and "enableMipMap" in mipmaps else importer
    return bool(source.get("enableMipMap"))


def _image_dimensions(context: RuleEvaluationContext, texture: Path) -> tuple[int, int] | None:
    """Read width and height from a PNG, TGA, PSD or JPEG header."""
    suffix = texture.suffix.lower()
    # A JPEG may start with a preview and with megabytes of editing history.
    limit = 1 << 22 if suffix.startswith(".j") else 24
    header = context.read_changed_bytes(texture, limit) or b""
    match suffix:
        case ".png" if len(header) == 24 and header.startswith(b"\x89PNG\r\n\x1a\n"):
            width, height = struct.unpack_from(">II", header, 16)
        case ".tga" if len(header) >= 18:
            width, height = struct.unpack_from("<HH", header, 12)
        case ".psd" if len(header) >= 22 and header.startswith(b"8BPS"):
            height, width = struct.unpack_from(">II", header, 14)
        case ".jpg" | ".jpeg" if (frame := _jpeg_frame(header)) is not None:
            height, width = struct.unpack_from(">HH", header, frame + 5)
        case _:
            return None
    return (width, height) if width and height else None


def _jpeg_frame(data: bytes) -> int | None:
    """Return where the frame header (SOF) starts, skipping the segments before it."""
    offset = 2
    while offset + 9 <= len(data) and data[offset] == 0xFF:
        marker = data[offset + 1]
        if marker == 0xFF:  # any number of these may stand in front of a marker
            offset += 1
            continue
        if 0xC0 <= marker <= 0xCF and marker not in {0xC4, 0xC8, 0xCC}:
            return offset
        offset += 2 + int.from_bytes(data[offset + 2 : offset + 4])
    return None
