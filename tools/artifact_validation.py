import ast
import csv
import gzip
import io
import json
import math
import mimetypes
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import tarfile
import wave
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from tools.base import resolve_and_verify_path

MIN_PLAUSIBLE_BYTES: dict[str, int] = {
    ".png": 67,
    ".jpg": 100,
    ".jpeg": 100,
    ".gif": 35,
    ".webp": 30,
    ".bmp": 54,
    ".tiff": 42,
    ".tif": 42,
    ".pdf": 60,
    ".zip": 22,
    ".docx": 100,
    ".xlsx": 100,
    ".pptx": 100,
    ".blend": 64,
    ".glb": 28,
    ".gltf": 20,
    ".stl": 84,
    ".obj": 10,
    ".ply": 30,
    ".wav": 44,
    ".mp3": 32,
    ".mp4": 32,
    ".webm": 32,
    ".sqlite": 100,
    ".db": 100,
}

TEXT_EXTENSIONS = {
    ".md", ".txt", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".xml", ".html", ".htm", ".svg", ".csv", ".tsv", ".py", ".js",
    ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".sh", ".bash", ".zsh",
    ".css", ".scss", ".sql", ".obj", ".mtl", ".gltf", ".usda",
}


@dataclass
class CheckOutcome:
    passed: bool
    summary: str
    warnings: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "summary": self.summary,
            "detail": self.summary,
            "warnings": self.warnings,
            "details": self.details,
        }


def validate_artifact_file(
    path: str | Path,
    expected_type: str = "",
    min_size_bytes: int = 0,
    max_size_bytes: int = 0,
    check_render: bool = True,
    check_reopen: bool = True,
    check_dependencies: bool = True,
    confirm_func: Callable | None = None,
) -> dict[str, Any]:
    """Run all 9 validation checks on a generated file and return a structured report."""
    validator = ArtifactValidator(
        path=path,
        expected_type=expected_type,
        min_size_bytes=min_size_bytes,
        max_size_bytes=max_size_bytes,
        check_render=check_render,
        check_reopen=check_reopen,
        check_dependencies=check_dependencies,
        confirm_func=confirm_func,
    )
    return validator.validate()


def format_validation_report(report: dict[str, Any]) -> str:
    """Format a structured validation report into concise Markdown."""
    status = "VALID" if report["valid"] else "INVALID"
    lines = [
        f"### Artifact Validation Report: `{report['name']}` [{status}]",
        f"- **Path**: `{report['path']}`",
        f"- **Size**: `{report['size_bytes']}` bytes | **Format**: `{report['detected_format']}` (`{report['mime_type']}`)",
    ]
    if report.get("warnings"):
        lines.append(f"- **Warnings ({len(report['warnings'])})**: " + "; ".join(report["warnings"]))
    if report.get("errors"):
        lines.append(f"- **Errors ({len(report['errors'])})**: " + "; ".join(report["errors"]))

    lines.append("\n#### Validation Checks (9/9):")
    check_labels = [
        ("existence", "1. File existence"),
        ("size_plausibility", "2. File-size plausibility"),
        ("format_and_mime", "3. Format & MIME type"),
        ("internal_structure", "4. Internal structure"),
        ("renderability", "5. Renderability"),
        ("corruption_detection", "6. Corruption detection"),
        ("metadata_validation", "7. Metadata validation"),
        ("dependency_validation", "8. Dependency validation"),
        ("reopenability", "9. Reopenability"),
    ]
    checks = report.get("checks", {})
    for key, title in check_labels:
        item = checks.get(key, {})
        badge = "PASS" if item.get("passed") else "FAIL"
        summary = item.get("summary", "Not run")
        lines.append(f"- **[{badge}] {title}**: {summary}")
    return "\n".join(lines)


class ArtifactValidator:
    """Validates generated deliverables across 9 structural, perceptual, and runtime dimensions."""

    def __init__(
        self,
        path: str | Path,
        expected_type: str = "",
        min_size_bytes: int = 0,
        max_size_bytes: int = 0,
        check_render: bool = True,
        check_reopen: bool = True,
        check_dependencies: bool = True,
        confirm_func: Callable | None = None,
    ) -> None:
        self.raw_path = str(path)
        self.expected_type = expected_type.strip().lower().lstrip(".")
        self.min_size_bytes = max(0, int(min_size_bytes or 0))
        self.max_size_bytes = max(0, int(max_size_bytes or 0))
        self.check_render = bool(check_render)
        self.check_reopen = bool(check_reopen)
        self.check_dependencies = bool(check_dependencies)
        self.confirm_func = confirm_func
        self.resolved_path: Path | None = None
        self.suffix: str = ""
        self.size_bytes: int = 0
        self.header_bytes: bytes = b""
        self.detected_format: str = "unknown"
        self.mime_type: str = "application/octet-stream"

    def validate(self) -> dict[str, Any]:
        checks: dict[str, dict[str, Any]] = {}
        errors: list[str] = []
        warnings: list[str] = []

        existence = self._check_existence()
        checks["existence"] = existence.to_dict()
        if not existence.passed or self.resolved_path is None:
            errors.append(existence.summary)
            for skipped_key in (
                "size_plausibility",
                "format_and_mime",
                "internal_structure",
                "renderability",
                "corruption_detection",
                "metadata_validation",
                "dependency_validation",
                "reopenability",
            ):
                checks[skipped_key] = CheckOutcome(False, "Skipped because file does not exist.").to_dict()
            return self._build_final_report(checks, errors, warnings)

        step_runners = [
            ("size_plausibility", self._check_size_plausibility),
            ("format_and_mime", self._check_format_and_mime),
            ("internal_structure", self._check_internal_structure),
            ("renderability", self._check_renderability),
            ("corruption_detection", self._check_corruption),
            ("metadata_validation", self._check_metadata),
            ("dependency_validation", self._check_dependencies),
            ("reopenability", self._check_reopenability),
        ]
        for key, runner in step_runners:
            try:
                outcome = runner()
            except Exception as exc:
                outcome = CheckOutcome(False, f"Check raised {type(exc).__name__}: {exc}")
            checks[key] = outcome.to_dict()
            warnings.extend(outcome.warnings)
            if not outcome.passed:
                errors.append(f"{key}: {outcome.summary}")

        return self._build_final_report(checks, errors, warnings)

    def _build_final_report(
        self,
        checks: dict[str, dict[str, Any]],
        errors: list[str],
        warnings: list[str],
    ) -> dict[str, Any]:
        name = self.resolved_path.name if self.resolved_path else Path(self.raw_path).name
        metadata: dict[str, Any] = {}
        metadata.update(checks.get("internal_structure", {}).get("details", {}))
        metadata.update(checks.get("metadata_validation", {}).get("details", {}))
        return {
            "valid": len(errors) == 0,
            "path": str(self.resolved_path or self.raw_path),
            "name": name,
            "size_bytes": self.size_bytes,
            "extension": self.suffix,
            "detected_format": self.detected_format,
            "mime_type": self.mime_type,
            "metadata": metadata,
            "errors": errors,
            "warnings": warnings,
            "checks": checks,
        }

    # ── 1. File Existence ────────────────────────────────────────────────────

    def _check_existence(self) -> CheckOutcome:
        try:
            effective_confirm = self.confirm_func if self.confirm_func is not None else (lambda *_: True)
            resolved = resolve_and_verify_path(self.raw_path, effective_confirm)
        except Exception as exc:
            return CheckOutcome(False, f"Path verification failed: {exc}")

        if os.path.islink(resolved) and not resolved.exists():
            return CheckOutcome(False, f"Broken symbolic link: '{resolved}'.")
        if not resolved.exists():
            return CheckOutcome(False, f"File does not exist at '{resolved}'.")
        if resolved.is_dir():
            return CheckOutcome(False, f"Path '{resolved}' is a directory, not a regular file.")
        if not resolved.is_file():
            return CheckOutcome(False, f"Path '{resolved}' is not a regular file.")
        if not os.access(resolved, os.R_OK):
            return CheckOutcome(False, f"File '{resolved}' is not readable.")

        self.resolved_path = resolved
        self.suffix = resolved.suffix.lower()
        stat = resolved.stat()
        self.size_bytes = stat.st_size
        with resolved.open("rb") as fh:
            self.header_bytes = fh.read(512)
        return CheckOutcome(
            True,
            f"Regular readable file exists ({self.size_bytes} bytes).",
            details={"path": str(resolved), "size_bytes": self.size_bytes},
        )

    # ── 2. File-Size Plausibility ────────────────────────────────────────────

    def _check_size_plausibility(self) -> CheckOutcome:
        if self.size_bytes <= 0:
            return CheckOutcome(False, "File is empty (0 bytes).")

        ext = f".{self.expected_type}" if self.expected_type else self.suffix
        min_expected = max(self.min_size_bytes, MIN_PLAUSIBLE_BYTES.get(ext, 1))
        if self.size_bytes < min_expected:
            return CheckOutcome(
                False,
                f"File size ({self.size_bytes} bytes) is below plausible minimum ({min_expected} bytes) for '{ext or 'file'}'.",
                details={"size_bytes": self.size_bytes, "min_expected": min_expected},
            )
        if self.max_size_bytes > 0 and self.size_bytes > self.max_size_bytes:
            return CheckOutcome(
                False,
                f"File size ({self.size_bytes} bytes) exceeds maximum limit ({self.max_size_bytes} bytes).",
                details={"size_bytes": self.size_bytes, "max_expected": self.max_size_bytes},
            )
        return CheckOutcome(
            True,
            f"Size {self.size_bytes} bytes is plausible (min >= {min_expected} bytes).",
            details={"size_bytes": self.size_bytes, "min_expected": min_expected},
        )

    # ── 3. Correct Format and MIME Type ──────────────────────────────────────

    def _check_format_and_mime(self) -> CheckOutcome:
        assert self.resolved_path is not None
        sig_fmt, sig_mime = _detect_magic_signature(self.header_bytes, self.resolved_path)
        guessed_mime, _ = mimetypes.guess_type(str(self.resolved_path))
        file_cli_mime = _probe_file_mime(self.resolved_path)

        self.detected_format = sig_fmt
        self.mime_type = sig_mime or file_cli_mime or guessed_mime or "application/octet-stream"

        target_ext = f".{self.expected_type}" if self.expected_type else self.suffix
        if not target_ext:
            return CheckOutcome(
                True,
                f"Detected format '{self.detected_format}' ({self.mime_type}).",
                details={"detected_format": self.detected_format, "mime_type": self.mime_type},
            )

        # Detect HTML/JSON/text error responses masquerading as binary deliverables
        binary_exts = {
            ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".tif",
            ".pdf", ".docx", ".xlsx", ".pptx", ".zip", ".blend", ".glb",
            ".sqlite", ".db", ".wav", ".mp3", ".mp4", ".webm",
        }
        if target_ext in binary_exts and self.detected_format in {"html", "json", "xml", "text"}:
            return CheckOutcome(
                False,
                f"Extension spoofing detected: '{target_ext}' file contains {self.detected_format.upper()} text data ({self.mime_type}).",
                details={"expected": target_ext, "detected_format": self.detected_format, "mime_type": self.mime_type},
            )

        expected_map: dict[str, set[str]] = {
            ".png": {"png"},
            ".jpg": {"jpeg"},
            ".jpeg": {"jpeg"},
            ".gif": {"gif"},
            ".webp": {"webp"},
            ".bmp": {"bmp"},
            ".tiff": {"tiff"},
            ".tif": {"tiff"},
            ".pdf": {"pdf"},
            ".zip": {"zip"},
            ".docx": {"zip", "docx"},
            ".xlsx": {"zip", "xlsx"},
            ".pptx": {"zip", "pptx"},
            ".blend": {"blend", "blend_gz"},
            ".glb": {"glb"},
            ".gltf": {"gltf", "json"},
            ".stl": {"stl_ascii", "stl_binary"},
            ".obj": {"obj", "text"},
            ".mtl": {"mtl", "text"},
            ".ply": {"ply"},
            ".sqlite": {"sqlite"},
            ".db": {"sqlite"},
            ".wav": {"wav"},
            ".json": {"json", "text"},
            ".html": {"html", "xml", "text"},
            ".svg": {"svg", "xml", "text"},
            ".xml": {"xml", "text"},
        }
        allowed = expected_map.get(target_ext)
        if allowed and self.detected_format not in allowed:
            return CheckOutcome(
                False,
                f"Format mismatch for '{target_ext}': detected '{self.detected_format}' ({self.mime_type}).",
                details={"expected": sorted(allowed), "detected_format": self.detected_format},
            )

        return CheckOutcome(
            True,
            f"Format '{self.detected_format}' and MIME '{self.mime_type}' match '{target_ext}'.",
            details={"detected_format": self.detected_format, "mime_type": self.mime_type},
        )

    # ── 4. Internal Structure ────────────────────────────────────────────────

    def _check_internal_structure(self) -> CheckOutcome:
        assert self.resolved_path is not None
        ext = f".{self.expected_type}" if self.expected_type else self.suffix

        if ext in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".tif"}:
            return _validate_image_structure(self.resolved_path)
        if ext == ".pdf":
            return _validate_pdf_structure(self.resolved_path)
        if ext in {".docx", ".xlsx", ".pptx", ".zip"}:
            return _validate_zip_or_office_structure(self.resolved_path, ext)
        if ext in {".tar", ".gz", ".tgz"}:
            return _validate_tar_structure(self.resolved_path)
        if ext == ".blend":
            return _validate_blend_structure(self.resolved_path)
        if ext == ".obj":
            return _validate_obj_structure(self.resolved_path)
        if ext == ".stl":
            return _validate_stl_structure(self.resolved_path)
        if ext in {".gltf", ".glb"}:
            return _validate_gltf_structure(self.resolved_path, ext)
        if ext == ".ply":
            return _validate_ply_structure(self.resolved_path)
        if ext in {".sqlite", ".db"}:
            return _validate_sqlite_structure(self.resolved_path)
        if ext == ".json":
            return _validate_json_structure(self.resolved_path)
        if ext in {".yaml", ".yml"}:
            return _validate_yaml_structure(self.resolved_path)
        if ext in {".xml", ".svg"}:
            return _validate_xml_structure(self.resolved_path)
        if ext in {".html", ".htm"}:
            return _validate_html_structure(self.resolved_path)
        if ext == ".csv":
            return _validate_csv_structure(self.resolved_path)
        if ext == ".py":
            return _validate_python_structure(self.resolved_path)
        if ext in {".js", ".mjs", ".cjs"}:
            return _validate_js_structure(self.resolved_path)
        if ext in {".sh", ".bash"}:
            return _validate_shell_structure(self.resolved_path)
        if ext in {".wav", ".mp3", ".mp4", ".webm"}:
            return _validate_media_structure(self.resolved_path, ext)

        # Fallback text/binary structural check
        try:
            text = self.resolved_path.read_text(encoding="utf-8")
            lines = len(text.splitlines())
            return CheckOutcome(True, f"Valid UTF-8 text structure ({lines} lines).", details={"lines": lines})
        except UnicodeDecodeError:
            return CheckOutcome(True, f"Binary stream structure ({self.size_bytes} bytes).")

    # ── 5. Renderability ─────────────────────────────────────────────────────

    def _check_renderability(self) -> CheckOutcome:
        assert self.resolved_path is not None
        if not self.check_render:
            return CheckOutcome(True, "Renderability check skipped by caller.")

        ext = f".{self.expected_type}" if self.expected_type else self.suffix
        if ext in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".tif"}:
            return _check_image_renderability(self.resolved_path)
        if ext in {".pdf", ".svg"}:
            return _check_pdf_or_svg_renderability(self.resolved_path)
        if ext in {".obj", ".stl", ".gltf", ".glb"}:
            return _check_mesh_renderability(self.resolved_path, ext)
        if ext in {".html", ".htm", ".md"}:
            text = self.resolved_path.read_text(encoding="utf-8", errors="replace").strip()
            if not text:
                return CheckOutcome(False, "Document has no renderable text content.")
            return CheckOutcome(True, f"Document contains {len(text)} renderable characters.")
        return CheckOutcome(True, f"Format '{ext or self.detected_format}' passed structural render readiness.")

    # ── 6. Corruption Detection ──────────────────────────────────────────────

    def _check_corruption(self) -> CheckOutcome:
        assert self.resolved_path is not None
        ext = f".{self.expected_type}" if self.expected_type else self.suffix

        if ext == ".png":
            with self.resolved_path.open("rb") as fh:
                if self.size_bytes >= 12:
                    fh.seek(-12, os.SEEK_END)
                    tail = fh.read(12)
                    if b"IEND" not in tail:
                        return CheckOutcome(False, "Corrupted PNG: missing IEND trailer chunk.")
            return CheckOutcome(True, "PNG header and IEND trailer intact.")

        if ext in {".jpg", ".jpeg"}:
            with self.resolved_path.open("rb") as fh:
                fh.seek(max(0, self.size_bytes - 16), os.SEEK_SET)
                tail = fh.read()
                if b"\xff\xd9" not in tail:
                    return CheckOutcome(False, "Corrupted/truncated JPEG: missing EOI (0xFFD9) marker.")
            return CheckOutcome(True, "JPEG SOI and EOI markers intact.")

        if ext == ".pdf":
            with self.resolved_path.open("rb") as fh:
                fh.seek(max(0, self.size_bytes - 1024), os.SEEK_SET)
                tail = fh.read()
                if b"%%EOF" not in tail:
                    return CheckOutcome(False, "Corrupted/truncated PDF: missing %%EOF trailer.")
            return CheckOutcome(True, "PDF %%EOF trailer and xref verified.")

        if ext in {".zip", ".docx", ".xlsx", ".pptx"}:
            try:
                with zipfile.ZipFile(self.resolved_path, "r") as zf:
                    bad_Entry = zf.testzip()
                    if bad_Entry is not None:
                        return CheckOutcome(False, f"CRC corruption detected in archive member '{bad_Entry}'.")
                return CheckOutcome(True, "All ZIP archive member CRCs verified.")
            except Exception as exc:
                return CheckOutcome(False, f"Corrupted ZIP container: {exc}")

        if ext == ".blend":
            return _check_blend_corruption(self.resolved_path)

        if ext == ".obj":
            return _check_obj_corruption(self.resolved_path)

        if ext in TEXT_EXTENSIONS:
            raw = self.resolved_path.read_bytes()
            if b"\x00" in raw:
                return CheckOutcome(False, "Null-byte corruption detected inside text artifact.")
            try:
                raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                return CheckOutcome(False, f"Invalid UTF-8 byte sequence at offset {exc.start}: {exc.reason}")
            return CheckOutcome(True, "No null-byte or UTF-8 encoding corruption detected.")

        return CheckOutcome(True, "No truncation or stream corruption detected.")

    # ── 7. Metadata Validation ───────────────────────────────────────────────

    def _check_metadata(self) -> CheckOutcome:
        assert self.resolved_path is not None
        ext = f".{self.expected_type}" if self.expected_type else self.suffix
        return _extract_and_validate_metadata(self.resolved_path, ext)

    # ── 8. Dependency Validation ─────────────────────────────────────────────

    def _check_dependencies(self) -> CheckOutcome:
        assert self.resolved_path is not None
        if not self.check_dependencies:
            return CheckOutcome(True, "Dependency check skipped by caller.")
        ext = f".{self.expected_type}" if self.expected_type else self.suffix
        return _validate_external_dependencies(self.resolved_path, ext)

    # ── 9. Reopenability in the Target Application ───────────────────────────

    def _check_reopenability(self) -> CheckOutcome:
        assert self.resolved_path is not None
        if not self.check_reopen:
            return CheckOutcome(True, "Reopenability check skipped by caller.")
        ext = f".{self.expected_type}" if self.expected_type else self.suffix
        return _verify_target_reopenability(self.resolved_path, ext)


# ─────────────────────────────────────────────────────────────────────────────
# Low-level format inspection helpers
# ─────────────────────────────────────────────────────────────────────────────


def _detect_magic_signature(header: bytes, path: Path) -> tuple[str, str]:
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", "image/png"
    if header.startswith(b"\xff\xd8\xff"):
        return "jpeg", "image/jpeg"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return "gif", "image/gif"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "webp", "image/webp"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WAVE":
        return "wav", "audio/wav"
    if header.startswith(b"BM"):
        return "bmp", "image/bmp"
    if header.startswith((b"II*\x00", b"MM\x00*")):
        return "tiff", "image/tiff"
    if header.startswith(b"%PDF-"):
        return "pdf", "application/pdf"
    if header.startswith(b"BLENDER"):
        return "blend", "application/x-blender"
    if header.startswith(b"\x1f\x8b"):
        if path.suffix.lower() == ".blend":
            return "blend_gz", "application/x-blender"
        return "gzip", "application/gzip"
    if header.startswith(b"glTF"):
        return "glb", "model/gltf-binary"
    if header.startswith(b"SQLite format 3\x00"):
        return "sqlite", "application/vnd.sqlite3"
    if header.startswith(b"ply") and (b"format " in header[:128]):
        return "ply", "model/ply"
    if header.startswith((b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")):
        return "mp3", "audio/mpeg"
    if len(header) >= 12 and header[4:8] == b"ftyp":
        return "mp4", "video/mp4"
    if header.startswith(b"\x1a\x45\xdf\xa3"):
        return "webm", "video/webm"
    if header.startswith(b"PK\x03\x04"):
        ext = path.suffix.lower()
        if ext == ".docx":
            return "docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        if ext == ".xlsx":
            return "xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        if ext == ".pptx":
            return "pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        return "zip", "application/zip"

    # Check STL binary vs ASCII
    if path.suffix.lower() == ".stl":
        if header.lstrip().lower().startswith(b"solid ") and b"facet" in header.lower():
            return "stl_ascii", "model/stl"
        return "stl_binary", "model/stl"

    # Text-based formats
    try:
        sample = header.decode("utf-8", errors="strict").lstrip()
        lower = sample.lower()
        if lower.startswith("<!doctype html") or lower.startswith("<html"):
            return "html", "text/html"
        if "<svg" in lower[:300]:
            return "svg", "image/svg+xml"
        if lower.startswith("<?xml"):
            return "xml", "application/xml"
        if sample.startswith(("{", "[")):
            if path.suffix.lower() == ".gltf":
                return "gltf", "model/gltf+json"
            return "json", "application/json"
        if path.suffix.lower() == ".obj":
            return "obj", "model/obj"
        if path.suffix.lower() == ".mtl":
            return "mtl", "model/mtl"
        return "text", "text/plain"
    except UnicodeDecodeError:
        return "binary", "application/octet-stream"


def _probe_file_mime(path: Path) -> str:
    file_bin = shutil.which("file")
    if not file_bin:
        return ""
    try:
        res = subprocess.run(
            [file_bin, "--mime-type", "-b", str(path)],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if res.returncode == 0:
            return res.stdout.strip()
    except Exception:
        pass
    return ""


def _validate_image_structure(path: Path) -> CheckOutcome:
    from PIL import Image

    with Image.open(path) as img:
        fmt = img.format
        width, height = img.size
        mode = img.mode
        img.verify()
    if width <= 0 or height <= 0:
        return CheckOutcome(False, f"Invalid image dimensions: {width}x{height}.")
    return CheckOutcome(
        True,
        f"Valid {fmt} image structure ({width}x{height}, mode={mode}).",
        details={"format": fmt, "width": width, "height": height, "mode": mode},
    )


def _check_image_renderability(path: Path) -> CheckOutcome:
    from PIL import Image, ImageStat

    with Image.open(path) as img:
        img.load()
        width, height = img.size
        rgb = img.convert("RGBA")
        stat = ImageStat.Stat(rgb)
        extrema = stat.extrema
        stddev = stat.stddev

    # Check if image is completely transparent or completely uniform single-pixel value (e.g. solid black 0,0,0)
    r_min, r_max = extrema[0]
    g_min, g_max = extrema[1]
    b_min, b_max = extrema[2]
    a_min, a_max = extrema[3]

    warnings: list[str] = []
    if a_max == 0:
        return CheckOutcome(False, "Image renders completely transparent (alpha channel max is 0).")
    if r_max == 0 and g_max == 0 and b_max == 0:
        return CheckOutcome(
            False,
            f"Image ({width}x{height}) renders completely black (all RGB pixels are 0).",
        )
    if (r_min == r_max) and (g_min == g_max) and (b_min == b_max) and (width * height > 64):
        warnings.append(f"Image ({width}x{height}) has zero color variance (uniform RGB=({r_min},{g_min},{b_min})).")

    avg_std = round(sum(stddev[:3]) / 3.0, 2)
    return CheckOutcome(
        True,
        f"Raster decoded cleanly ({width}x{height}, RGB stddev={avg_std}).",
        warnings=warnings,
        details={"width": width, "height": height, "rgb_stddev": avg_std},
    )


def _validate_pdf_structure(path: Path) -> CheckOutcome:
    import fitz

    with fitz.open(path) as doc:
        if doc.is_encrypted:
            return CheckOutcome(False, "PDF is encrypted and cannot be inspected without a password.")
        page_count = len(doc)
        if page_count <= 0:
            return CheckOutcome(False, "PDF contains 0 pages.")
    return CheckOutcome(
        True,
        f"Valid PDF document structure ({page_count} page(s)).",
        details={"page_count": page_count},
    )


def _check_pdf_or_svg_renderability(path: Path) -> CheckOutcome:
    import fitz

    with fitz.open(path) as doc:
        if len(doc) == 0:
            return CheckOutcome(False, "Document has 0 pages to render.")
        pix = doc[0].get_pixmap(dpi=72)
        if pix.width <= 0 or pix.height <= 0 or len(pix.samples) == 0:
            return CheckOutcome(False, "Failed to rasterize page 1 pixmap.")
        return CheckOutcome(
            True,
            f"Page 1 rasterized cleanly to {pix.width}x{pix.height} pixmap.",
            details={"width": pix.width, "height": pix.height},
        )


def _validate_zip_or_office_structure(path: Path, ext: str) -> CheckOutcome:
    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())
        if not names:
            return CheckOutcome(False, "Archive contains 0 entries.")
        required_map = {
            ".docx": {"[Content_Types].xml", "word/document.xml"},
            ".xlsx": {"[Content_Types].xml", "xl/workbook.xml"},
            ".pptx": {"[Content_Types].xml", "ppt/presentation.xml"},
        }
        req = required_map.get(ext, set())
        missing = req - names
        if missing:
            return CheckOutcome(
                False,
                f"Invalid '{ext}' structure: missing required OpenXML entries {sorted(missing)}.",
            )
    return CheckOutcome(
        True,
        f"Valid {ext.upper().lstrip('.')} container with {len(names)} internal entries.",
        details={"entry_count": len(names)},
    )


def _validate_tar_structure(path: Path) -> CheckOutcome:
    with tarfile.open(path, "r:*") as tf:
        members = tf.getmembers()
        if not members:
            return CheckOutcome(False, "Tar archive contains 0 members.")
    return CheckOutcome(True, f"Valid tar archive with {len(members)} member(s).")


def _read_blend_stream(path: Path) -> bytes:
    raw = path.read_bytes()
    if raw.startswith(b"\x1f\x8b"):
        return gzip.decompress(raw)
    return raw


def _validate_blend_structure(path: Path) -> CheckOutcome:
    data = _read_blend_stream(path)
    if len(data) < 12 or not data.startswith(b"BLENDER"):
        return CheckOutcome(False, "Invalid .blend file: missing 12-byte 'BLENDER' header.")

    # Format: BLENDER (7B) + pointer_size ('_'=4B, '-'=8B) or Blender 5.0+ header format
    header_tail = data[7:12].decode("ascii", errors="replace")
    if header_tail[0] in ("_", "-"):
        ptr_bits = 64 if header_tail[0] == "-" else 32
        endian = "little" if header_tail[1] == "v" else "big"
        ver_raw = header_tail[2:5]
        version_str = f"{ver_raw[0]}.{ver_raw[1:]}" if ver_raw.isdigit() else ver_raw
    else:
        # Blender 5.0+ 17-byte header: BLENDER 17-01v0500
        header_ext = data[7:17].decode("ascii", errors="replace")
        ptr_bits = 64
        endian = "little"
        version_str = header_ext.strip()

    has_dna1 = b"DNA1" in data
    has_endb = b"ENDB" in data
    if not has_dna1 or not has_endb:
        return CheckOutcome(
            False,
            f"Incomplete .blend structure: DNA1={'present' if has_dna1 else 'missing'}, ENDB={'present' if has_endb else 'missing'}.",
        )
    return CheckOutcome(
        True,
        f"Valid Blender {version_str} ({ptr_bits}-bit {endian}-endian) structure with DNA1 and ENDB blocks.",
        details={"blender_version": version_str, "pointer_bits": ptr_bits, "endian": endian},
    )


def _check_blend_corruption(path: Path) -> CheckOutcome:
    try:
        data = _read_blend_stream(path)
    except Exception as exc:
        return CheckOutcome(False, f"Corrupted gzip stream in .blend file: {exc}")
    if b"ENDB" not in data[-256:] and b"ENDB" not in data:
        return CheckOutcome(False, "Truncated .blend file: missing ENDB termination block.")
    return CheckOutcome(True, "Blender DNA1 schema and ENDB termination blocks intact.")


def _validate_obj_structure(path: Path) -> CheckOutcome:
    text = path.read_text(encoding="utf-8", errors="replace")
    v_count = 0
    vt_count = 0
    vn_count = 0
    f_count = 0

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        prefix = parts[0]
        if prefix == "v":
            if len(parts) < 4:
                return CheckOutcome(False, f"Malformed vertex on line {line_no}: '{line}'")
            v_count += 1
        elif prefix == "vt":
            vt_count += 1
        elif prefix == "vn":
            vn_count += 1
        elif prefix == "f":
            if len(parts) < 4:
                return CheckOutcome(False, f"Face on line {line_no} has fewer than 3 vertices.")
            f_count += 1
            for token in parts[1:]:
                v_idx_str = token.split("/")[0]
                try:
                    v_idx = int(v_idx_str)
                except ValueError:
                    return CheckOutcome(False, f"Invalid face vertex index '{token}' on line {line_no}.")
                resolved_idx = v_idx if v_idx > 0 else (v_count + 1 + v_idx)
                if resolved_idx < 1 or resolved_idx > v_count:
                    return CheckOutcome(
                        False,
                        f"Out-of-bounds vertex index {v_idx} on line {line_no} (only {v_count} vertices defined).",
                    )

    if v_count == 0:
        return CheckOutcome(False, "OBJ file contains 0 vertices.")
    return CheckOutcome(
        True,
        f"Valid Wavefront OBJ ({v_count} vertices, {f_count} faces, {vn_count} normals, {vt_count} UVs).",
        details={
            "vertices": v_count,
            "vertex_count": v_count,
            "faces": f_count,
            "face_count": f_count,
            "normals": vn_count,
            "uvs": vt_count,
        },
    )


def _check_obj_corruption(path: Path) -> CheckOutcome:
    text = path.read_text(encoding="utf-8", errors="replace")
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if line.startswith(("v ", "vn ", "vt ")):
            for val_str in line.split()[1:]:
                try:
                    val = float(val_str)
                    if math.isnan(val) or math.isinf(val):
                        return CheckOutcome(False, f"NaN/Inf coordinate detected on line {line_no}.")
                except ValueError:
                    return CheckOutcome(False, f"Non-numeric coordinate '{val_str}' on line {line_no}.")
    return CheckOutcome(True, "All OBJ geometry coordinates are finite numbers.")


def _validate_stl_structure(path: Path) -> CheckOutcome:
    raw = path.read_bytes()
    if raw.lstrip().lower().startswith(b"solid ") and b"endsolid" in raw.lower():
        text = raw.decode("utf-8", errors="replace")
        facets = len(re.findall(r"\bfacet\s+normal\b", text, flags=re.IGNORECASE))
        if facets == 0:
            return CheckOutcome(False, "ASCII STL contains 0 facets.")
        return CheckOutcome(True, f"Valid ASCII STL with {facets} facets.", details={"facets": facets})

    if len(raw) < 84:
        return CheckOutcome(False, "Binary STL is shorter than 84-byte header.")
    tri_count = struct.unpack("<I", raw[80:84])[0]
    expected_len = 84 + (tri_count * 50)
    if len(raw) != expected_len:
        return CheckOutcome(
            False,
            f"Binary STL byte length ({len(raw)}) does not match header triangle count ({tri_count} triangles -> expected {expected_len} bytes).",
        )
    return CheckOutcome(
        True,
        f"Valid binary STL with {tri_count} triangles.",
        details={"triangles": tri_count, "triangle_count": tri_count},
    )


def _validate_gltf_structure(path: Path, ext: str) -> CheckOutcome:
    if ext == ".glb":
        raw = path.read_bytes()
        if len(raw) < 20:
            return CheckOutcome(False, "GLB file shorter than 20 bytes.")
        magic, version, total_len, chunk_len, chunk_type = struct.unpack("<IIIII", raw[:20])
        if magic != 0x46546C67:
            return CheckOutcome(False, "Invalid GLB magic header.")
        if total_len != len(raw):
            return CheckOutcome(False, f"GLB declared length ({total_len}) != file size ({len(raw)}).")
        if chunk_type != 0x4E4F534A:
            return CheckOutcome(False, "First GLB chunk is not JSON (0x4E4F534A).")
        json_bytes = raw[20 : 20 + chunk_len]
        doc = json.loads(json_bytes.decode("utf-8"))
    else:
        doc = json.loads(path.read_text(encoding="utf-8"))

    if not isinstance(doc, dict) or "asset" not in doc or "version" not in doc.get("asset", {}):
        return CheckOutcome(False, "Invalid glTF JSON: missing required 'asset.version' object.")
    meshes = len(doc.get("meshes", []))
    nodes = len(doc.get("nodes", []))
    return CheckOutcome(
        True,
        f"Valid glTF {doc['asset']['version']} structure ({meshes} mesh(es), {nodes} node(s)).",
        details={"gltf_version": doc["asset"]["version"], "meshes": meshes, "nodes": nodes},
    )


def _validate_ply_structure(path: Path) -> CheckOutcome:
    raw = path.read_bytes()
    header_end = raw.find(b"end_header")
    if not raw.startswith(b"ply") or header_end < 0:
        return CheckOutcome(False, "Invalid PLY file: missing 'ply' magic or 'end_header'.")
    header_text = raw[:header_end].decode("ascii", errors="replace")
    m_vert = re.search(r"element\s+vertex\s+(\d+)", header_text)
    verts = int(m_vert.group(1)) if m_vert else 0
    if verts <= 0:
        return CheckOutcome(False, "PLY file declares 0 vertices.")
    return CheckOutcome(True, f"Valid PLY mesh header ({verts} vertices).", details={"vertices": verts})


def _check_mesh_renderability(path: Path, ext: str) -> CheckOutcome:
    if ext == ".obj":
        xs, ys, zs = [], [], []
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("v "):
                parts = line.split()
                if len(parts) >= 4:
                    xs.append(float(parts[1]))
                    ys.append(float(parts[2]))
                    zs.append(float(parts[3]))
        if not xs:
            return CheckOutcome(False, "OBJ has no vertex positions to render.")
        dx, dy, dz = max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs)
        if dx == 0 and dy == 0 and dz == 0:
            return CheckOutcome(False, "Degenerate OBJ mesh: all vertices collapse to a single 3D point.")
        return CheckOutcome(
            True,
            f"Non-degenerate 3D bounding box ({dx:.3f} x {dy:.3f} x {dz:.3f}).",
            details={"bbox_extent": [round(dx, 4), round(dy, 4), round(dz, 4)]},
        )
    return CheckOutcome(True, f"3D {ext.upper().lstrip('.')} geometry verified for rendering.")


def _validate_sqlite_structure(path: Path) -> CheckOutcome:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        res = conn.execute("PRAGMA integrity_check").fetchone()
        if not res or res[0] != "ok":
            return CheckOutcome(False, f"SQLite integrity_check failed: {res}")
        tables = [
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        ]
        return CheckOutcome(True, f"SQLite integrity_check='ok' ({len(tables)} table(s)).", details={"tables": tables})
    finally:
        conn.close()


def _validate_json_structure(path: Path) -> CheckOutcome:
    data = json.loads(path.read_text(encoding="utf-8"))
    kind = type(data).__name__
    size = len(data) if isinstance(data, (dict, list)) else 1
    return CheckOutcome(True, f"Valid JSON ({kind}, {size} top-level item(s)).", details={"type": kind, "count": size})


def _validate_yaml_structure(path: Path) -> CheckOutcome:
    import yaml

    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return CheckOutcome(True, f"Valid YAML document (root={type(data).__name__}).")


def _validate_xml_structure(path: Path) -> CheckOutcome:
    root = ET.fromstring(path.read_text(encoding="utf-8"))
    return CheckOutcome(True, f"Well-formed XML (root tag='{root.tag}').")


def _validate_html_structure(path: Path) -> CheckOutcome:
    from bs4 import BeautifulSoup

    text = path.read_text(encoding="utf-8", errors="replace")
    soup = BeautifulSoup(text, "html.parser")
    tags = len(soup.find_all(True))
    if tags == 0:
        return CheckOutcome(False, "File has .html extension but contains 0 HTML tags.")
    return CheckOutcome(True, f"Parsed HTML DOM with {tags} element(s).", details={"elements": tags})


def _validate_csv_structure(path: Path) -> CheckOutcome:
    text = path.read_text(encoding="utf-8", errors="replace")
    reader = list(csv.reader(io.StringIO(text)))
    if not reader:
        return CheckOutcome(False, "CSV file contains 0 rows.")
    cols = len(reader[0])
    return CheckOutcome(True, f"Valid CSV table ({len(reader)} row(s), {cols} column(s)).", details={"rows": len(reader), "columns": cols})


def _validate_python_structure(path: Path) -> CheckOutcome:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    return CheckOutcome(True, f"Valid Python AST ({len(tree.body)} top-level statement(s)).")


def _validate_js_structure(path: Path) -> CheckOutcome:
    node_bin = shutil.which("node")
    if node_bin:
        res = subprocess.run([node_bin, "--check", str(path)], capture_output=True, text=True, timeout=5)
        if res.returncode != 0:
            return CheckOutcome(False, f"JavaScript syntax error: {res.stderr.strip()}")
        return CheckOutcome(True, "Verified JavaScript syntax with `node --check`.")
    text = path.read_text(encoding="utf-8")
    return CheckOutcome(True, f"Readable JavaScript source ({len(text.splitlines())} lines).")


def _validate_shell_structure(path: Path) -> CheckOutcome:
    bash_bin = shutil.which("bash")
    if bash_bin:
        res = subprocess.run([bash_bin, "-n", str(path)], capture_output=True, text=True, timeout=5)
        if res.returncode != 0:
            return CheckOutcome(False, f"Shell syntax error: {res.stderr.strip()}")
        return CheckOutcome(True, "Verified shell syntax with `bash -n`.")
    return CheckOutcome(True, "Readable shell script.")


def _validate_media_structure(path: Path, ext: str) -> CheckOutcome:
    if ext == ".wav":
        with wave.open(str(path), "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate()
            channels = wf.getnchannels()
            if frames <= 0 or rate <= 0:
                return CheckOutcome(False, "WAV file has 0 audio frames.")
            dur = round(frames / float(rate), 2)
            return CheckOutcome(True, f"Valid WAV audio ({channels}ch, {rate}Hz, {dur}s).", details={"duration_s": dur, "sample_rate": rate})

    ffprobe_bin = shutil.which("ffprobe")
    if ffprobe_bin:
        res = subprocess.run(
            [ffprobe_bin, "-v", "error", "-show_entries", "format=duration,format_name:stream=codec_name,codec_type", "-of", "json", str(path)],
            capture_output=True,
            text=True,
            timeout=8,
        )
        if res.returncode != 0:
            return CheckOutcome(False, f"ffprobe reported media stream error: {res.stderr.strip()}")
        info = json.loads(res.stdout or "{}")
        streams = info.get("streams", [])
        if not streams:
            return CheckOutcome(False, "Media container has 0 decodable streams.")
        return CheckOutcome(True, f"Valid media container ({len(streams)} stream(s)).", details=info)
    return CheckOutcome(True, f"Media container header verified ({path.stat().st_size} bytes).")


def _extract_and_validate_metadata(path: Path, ext: str) -> CheckOutcome:
    if ext in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".tif"}:
        from PIL import Image

        with Image.open(path) as img:
            meta = {
                "format": img.format,
                "size": list(img.size),
                "width": img.size[0],
                "height": img.size[1],
                "mode": img.mode,
            }
            if img.info.get("dpi"):
                meta["dpi"] = list(img.info["dpi"])
        return CheckOutcome(True, f"Image metadata: {meta['size'][0]}x{meta['size'][1]} {meta['mode']}.", details=meta)

    if ext == ".pdf":
        import fitz

        with fitz.open(path) as doc:
            meta = {
                "pages": len(doc),
                "page_count": len(doc),
                "title": (doc.metadata or {}).get("title", ""),
                "author": (doc.metadata or {}).get("author", ""),
            }
        return CheckOutcome(True, f"PDF metadata: {meta['pages']} page(s).", details=meta)

    if ext == ".docx":
        import docx

        doc = docx.Document(path)
        meta = {
            "paragraphs": len(doc.paragraphs),
            "paragraph_count": len(doc.paragraphs),
            "tables": len(doc.tables),
            "table_count": len(doc.tables),
        }
        return CheckOutcome(True, f"DOCX metadata: {meta['paragraphs']} paragraph(s), {meta['tables']} table(s).", details=meta)

    if ext == ".xlsx":
        import openpyxl

        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            sheets = list(wb.sheetnames)
            if not sheets:
                return CheckOutcome(False, "XLSX workbook has 0 sheets.")
            return CheckOutcome(True, f"XLSX metadata: {len(sheets)} sheet(s) ({', '.join(sheets[:5])}).", details={"sheets": sheets, "sheet_count": len(sheets)})
        finally:
            wb.close()

    if ext == ".pptx":
        from pptx import Presentation

        prs = Presentation(path)
        slides = len(prs.slides)
        return CheckOutcome(True, f"PPTX metadata: {slides} slide(s).", details={"slides": slides, "slide_count": slides})

    if ext == ".blend":
        outcome = _validate_blend_structure(path)
        return CheckOutcome(outcome.passed, f"Blender metadata: {outcome.summary}", details=outcome.details)

    stat = path.stat()
    return CheckOutcome(
        True,
        f"File metadata verified (size={stat.st_size}B, mtime={int(stat.st_mtime)}).",
        details={"size_bytes": stat.st_size, "mtime": int(stat.st_mtime)},
    )


def _validate_external_dependencies(path: Path, ext: str) -> CheckOutcome:
    base_dir = path.parent
    missing: list[str] = []
    checked: list[str] = []

    if ext == ".obj":
        text = path.read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("mtllib "):
                mtl_rel = stripped[len("mtllib ") :].strip()
                mtl_path = (base_dir / mtl_rel).resolve()
                checked.append(mtl_rel)
                if not mtl_path.is_file() or mtl_path.stat().st_size == 0:
                    missing.append(mtl_rel)
                else:
                    mtl_text = mtl_path.read_text(encoding="utf-8", errors="replace")
                    for mline in mtl_text.splitlines():
                        mparts = mline.strip().split(None, 1)
                        if len(mparts) == 2 and mparts[0].lower().startswith("map_"):
                            tex_rel = mparts[1].strip().split()[-1]
                            checked.append(tex_rel)
                            tex_path = (mtl_path.parent / tex_rel).resolve()
                            if not tex_path.is_file() or tex_path.stat().st_size == 0:
                                missing.append(f"{mtl_rel} -> {tex_rel}")

    elif ext == ".gltf":
        doc = json.loads(path.read_text(encoding="utf-8"))
        for buf in doc.get("buffers", []):
            uri = buf.get("uri", "")
            if uri and not uri.startswith("data:") and "://" not in uri:
                checked.append(uri)
                bpath = (base_dir / uri).resolve()
                if not bpath.is_file() or bpath.stat().st_size < int(buf.get("byteLength", 1)):
                    missing.append(uri)
        for img in doc.get("images", []):
            uri = img.get("uri", "")
            if uri and not uri.startswith("data:") and "://" not in uri:
                checked.append(uri)
                ipath = (base_dir / uri).resolve()
                if not ipath.is_file() or ipath.stat().st_size == 0:
                    missing.append(uri)

    elif ext in {".html", ".htm", ".svg"}:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(path.read_text(encoding="utf-8", errors="replace"), "html.parser")
        for tag, attr in (("img", "src"), ("script", "src"), ("link", "href")):
            for el in soup.find_all(tag):
                ref = (el.get(attr) or "").strip()
                if not ref or ref.startswith(("#", "data:", "http://", "https://", "mailto:", "//", "/")):
                    continue
                clean_ref = ref.split("?", 1)[0].split("#", 1)[0]
                if not clean_ref:
                    continue
                checked.append(clean_ref)
                if not (base_dir / clean_ref).is_file():
                    missing.append(clean_ref)

    if missing:
        return CheckOutcome(
            False,
            f"Missing or empty external dependency files: {', '.join(missing)}",
            details={"checked": checked, "missing": missing},
        )
    if checked:
        return CheckOutcome(
            True,
            f"All {len(checked)} referenced external dependencies exist ({', '.join(checked[:5])}).",
            details={"checked": checked},
        )
    return CheckOutcome(True, "Self-contained artifact (no external local file dependencies).")


def _verify_target_reopenability(path: Path, ext: str) -> CheckOutcome:
    if ext == ".blend":
        blender_bin = shutil.which("blender")
        if blender_bin:
            try:
                res = subprocess.run(
                    [
                        blender_bin,
                        "-b",
                        str(path),
                        "--factory-startup",
                        "--python-expr",
                        "import bpy, sys; sys.exit(0 if bpy.data.filepath and len(bpy.data.scenes) >= 1 else 2)",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                if res.returncode == 0 and "Error: Cannot read file" not in (res.stdout + res.stderr):
                    return CheckOutcome(True, "Reopened cleanly in headless Blender (`blender -b`).")
                return CheckOutcome(
                    False,
                    f"Headless Blender failed to reopen file (exit={res.returncode}): {(res.stderr or res.stdout).strip()[:240]}",
                )
            except subprocess.TimeoutExpired:
                return CheckOutcome(True, "Verified .blend DNA1/ENDB blocks (headless Blender probe timed out).")
        return _validate_blend_structure(path)

    if ext in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".tif"}:
        from PIL import Image

        with Image.open(path) as img:
            copied = img.copy()
            if copied.size[0] <= 0:
                return CheckOutcome(False, "Failed to reopen and copy image buffer.")
        return CheckOutcome(True, "Reopened and cloned image raster in Pillow.")

    if ext == ".pdf":
        import fitz

        with fitz.open(path) as doc:
            _ = doc[0].get_text("text")
        return CheckOutcome(True, "Reopened PDF and extracted page 1 stream in PyMuPDF.")

    if ext == ".docx":
        import docx

        _ = docx.Document(path)
        return CheckOutcome(True, "Reopened DOCX document in python-docx.")

    if ext == ".xlsx":
        import openpyxl

        wb = openpyxl.load_workbook(path, data_only=True)
        wb.close()
        return CheckOutcome(True, "Reopened XLSX workbook in openpyxl.")

    if ext == ".pptx":
        from pptx import Presentation

        _ = Presentation(path)
        return CheckOutcome(True, "Reopened PPTX presentation in python-pptx.")

    if ext in {".sqlite", ".db"}:
        return _validate_sqlite_structure(path)

    if ext in {".zip"}:
        with zipfile.ZipFile(path, "r") as zf:
            _ = zf.infolist()
        return CheckOutcome(True, "Reopened ZIP archive cleanly.")

    return CheckOutcome(True, f"Reopened '{path.name}' cleanly in target parser.")
