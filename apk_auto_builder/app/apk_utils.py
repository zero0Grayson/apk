import hashlib
import io
import os
import re
import subprocess
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import List


class ApkValidationError(Exception):
    pass


@dataclass
class SavedApk:
    path: Path
    original_name: str
    size_bytes: int
    sha256: str


def validate_apk_bytes(apk_bytes: bytes, filename: str = "app.apk") -> None:
    """Verifies that raw bytes represent a real, installable Android APK archive."""
    if not apk_bytes or len(apk_bytes) < 256:
        raise ApkValidationError(f"APK 文件过小或为空：{filename}")
    try:
        with zipfile.ZipFile(io.BytesIO(apk_bytes)) as zf:
            bad = zf.testzip()
            if bad is not None:
                raise ApkValidationError(f"APK 压缩包损坏（条目 {bad} 校验失败）")
            names = set(zf.namelist())
    except zipfile.BadZipFile as exc:
        raise ApkValidationError(f"下载的文件不是有效的 APK（ZIP 格式无效）：{filename}") from exc

    if "AndroidManifest.xml" not in names:
        raise ApkValidationError(f"APK 缺少 AndroidManifest.xml，无法安装到手机：{filename}")

    has_dex = any(n.startswith("classes") and n.endswith(".dex") for n in names)
    has_res = "resources.arsc" in names
    if not (has_dex or has_res):
        raise ApkValidationError(f"APK 缺少 classes.dex 或 resources.arsc，构建产物不完整：{filename}")


def _sanitize_filename_part(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.")
    return cleaned or "app"


def _unique_target_path(output_dir: Path, filename: str) -> Path:
    candidate = output_dir / filename
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    idx = 2
    while True:
        alt = output_dir / f"{stem}-{idx}{suffix}"
        if not alt.exists():
            return alt
        idx += 1


def extract_and_save_apks(
    artifact_zip_bytes: bytes,
    output_dir: str | Path,
    repo_name: str,
    branch: str,
    run_number: int,
) -> List[SavedApk]:
    """Extracts all APK files from a GitHub Actions artifact zip, validates each, and saves safely."""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        outer_zip = zipfile.ZipFile(io.BytesIO(artifact_zip_bytes))
    except zipfile.BadZipFile as exc:
        raise ApkValidationError("GitHub 返回的构建产物 ZIP 已损坏，请重试下载。") from exc

    saved: List[SavedApk] = []
    with outer_zip as zf:
        apk_entries = [
            info
            for info in zf.infolist()
            if not info.is_dir() and info.filename.lower().endswith(".apk")
        ]
        if not apk_entries:
            raise ApkValidationError("构建产物压缩包中没有找到任何 .apk 文件。")

        safe_repo = _sanitize_filename_part(repo_name)
        safe_branch = _sanitize_filename_part(branch)

        for info in apk_entries:
            apk_bytes = zf.read(info.filename)
            orig_name = Path(info.filename).name
            validate_apk_bytes(apk_bytes, orig_name)
            sha256 = hashlib.sha256(apk_bytes).hexdigest()

            safe_orig = _sanitize_filename_part(Path(orig_name).stem)
            out_name = f"{safe_repo}-{safe_branch}-#{run_number}-{safe_orig}.apk"
            target = _unique_target_path(out_dir, out_name)
            target.write_bytes(apk_bytes)
            saved.append(
                SavedApk(
                    path=target,
                    original_name=orig_name,
                    size_bytes=len(apk_bytes),
                    sha256=sha256,
                )
            )

    return saved


def format_size(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024.0 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return f"{num_bytes} B"


def open_directory(path: str | Path) -> None:
    target = Path(path)
    if target.is_file():
        target = target.parent
    target.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        os.startfile(str(target))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(target)])
    else:
        subprocess.Popen(["xdg-open", str(target)])
