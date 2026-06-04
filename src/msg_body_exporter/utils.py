from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote

WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

INVALID_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
WHITESPACE_RE = re.compile(r"\s+")


def clean_msg_text(value: object | None) -> str | None:
    """清理 MSG 字段里常见的空字符和控制字符。"""
    if value is None:
        return None

    text = str(value)
    text = re.sub(r"[\x00-\x1f\x7f]", "", text)
    text = text.strip()
    return text or None


def safe_filename(name: object | None, fallback: str = "attachment") -> str:
    """返回安全文件名，同时保留可读的 Unicode 字符。"""
    text = clean_msg_text(name) or ""
    text = text.replace("\\", "/").split("/")[-1]
    text = INVALID_FILENAME_RE.sub("_", text)
    text = WHITESPACE_RE.sub(" ", text).strip(" .")

    if not text:
        text = fallback

    path = Path(text)
    stem = path.stem or fallback
    suffix = "".join(path.suffixes)

    if stem.upper() in WINDOWS_RESERVED_NAMES:
        stem = f"_{stem}"

    text = f"{stem}{suffix}"
    if len(text) > 180:
        max_stem = max(1, 180 - len(suffix))
        text = f"{stem[:max_stem]}{suffix}"

    return text


def unique_path(
    directory: Path,
    filename: str,
    *,
    overwrite: bool = False,
    used_names: set[str] | None = None,
) -> Path:
    """返回目标目录下不重名的安全路径。"""
    used_names = used_names if used_names is not None else set()
    safe_name = safe_filename(filename)

    if overwrite:
        used_names.add(safe_name.lower())
        return directory / safe_name

    candidate = directory / safe_name
    if not candidate.exists() and safe_name.lower() not in used_names:
        used_names.add(safe_name.lower())
        return candidate

    suffix = "".join(Path(safe_name).suffixes)
    stem = safe_name[: -len(suffix)] if suffix else safe_name

    index = 1
    while True:
        numbered = safe_filename(f"{stem}_{index}{suffix}")
        candidate = directory / numbered
        if not candidate.exists() and numbered.lower() not in used_names:
            used_names.add(numbered.lower())
            return candidate
        index += 1


def normalize_content_id(value: object | None) -> str | None:
    text = clean_msg_text(value)
    if text is None:
        return None

    text = unquote(text)
    if text.lower().startswith("cid:"):
        text = text[4:]
    text = text.strip().strip("<>").strip()
    return text or None
