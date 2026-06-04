from __future__ import annotations

import json
import mimetypes
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from .html_builder import MessageMetadata, build_document_html, plain_text_to_html
from .utils import clean_msg_text, normalize_content_id, safe_filename, unique_path


@dataclass(frozen=True)
class ConversionConfig:
    msg_path: Path
    output_dir: Path | None = None
    pdf_name: str = "body.pdf"
    attachments_dir_name: str = "attachments"
    keep_html: bool = False
    include_inline: bool = False
    allow_remote_resources: bool = True
    overwrite: bool = False


@dataclass(frozen=True)
class AttachmentRecord:
    filename: str
    path: str
    size: int | None
    mime_type: str | None
    content_id: str | None
    inline: bool


@dataclass(frozen=True)
class SkippedAttachment:
    filename: str | None
    reason: str
    content_id: str | None
    inline: bool


@dataclass(frozen=True)
class ConversionResult:
    pdf_path: Path
    attachments_dir: Path
    manifest_path: Path
    html_path: Path | None
    attachments: list[AttachmentRecord]
    skipped_attachments: list[SkippedAttachment]


def convert_msg(config: ConversionConfig) -> ConversionResult:
    msg_path = config.msg_path.expanduser().resolve()
    if not msg_path.is_file():
        raise FileNotFoundError(f"找不到 MSG 文件：{msg_path}")

    output_dir = (config.output_dir or msg_path.with_suffix("").with_name(f"{msg_path.stem}_export"))
    output_dir = output_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    pdf_path = output_dir / safe_filename(config.pdf_name, fallback="body.pdf")
    _assert_output_writable(pdf_path, config.overwrite)

    html_path = output_dir / "body.html" if config.keep_html else None
    if html_path:
        _assert_output_writable(html_path, config.overwrite)

    attachments_dir = output_dir / safe_filename(config.attachments_dir_name, fallback="attachments")
    attachments_dir.mkdir(parents=True, exist_ok=True)

    manifest_path = output_dir / "manifest.json"
    _assert_output_writable(manifest_path, config.overwrite)

    msg = _open_msg(msg_path)
    try:
        attachments = list(_safe_attr(msg, "attachments") or [])
        metadata = _collect_metadata(msg)
        raw_body_html = _message_body_html(msg)
        document_html = build_document_html(
            raw_body_html,
            metadata,
            attachments,
            embed_remote_resources=config.allow_remote_resources,
        )

        if html_path:
            html_path.write_text(document_html, encoding="utf-8")

        _write_pdf(
            document_html,
            pdf_path,
            base_url=msg_path.parent,
            allow_remote_resources=config.allow_remote_resources,
        )

        attachment_records, skipped = _extract_attachments(
            attachments,
            attachments_dir,
            include_inline=config.include_inline,
            overwrite=config.overwrite,
        )

        _write_manifest(
            manifest_path=manifest_path,
            source_path=msg_path,
            pdf_path=pdf_path,
            html_path=html_path,
            metadata=metadata,
            attachments=attachment_records,
            skipped=skipped,
        )

        return ConversionResult(
            pdf_path=pdf_path,
            attachments_dir=attachments_dir,
            manifest_path=manifest_path,
            html_path=html_path,
            attachments=attachment_records,
            skipped_attachments=skipped,
        )
    finally:
        close = getattr(msg, "close", None)
        if callable(close):
            close()


def _open_msg(msg_path: Path) -> object:
    try:
        import extract_msg
    except ImportError as exc:
        raise RuntimeError("缺少依赖：请安装 extract-msg。") from exc

    return extract_msg.openMsg(str(msg_path))


def _write_pdf(
    document_html: str,
    pdf_path: Path,
    *,
    base_url: Path,
    allow_remote_resources: bool,
) -> None:
    try:
        from weasyprint import HTML
        from weasyprint.urls import URLFetchingError, default_url_fetcher
    except (ImportError, OSError) as exc:
        raise RuntimeError(
            "缺少 PDF 渲染依赖。请安装 WeasyPrint 以及它在 Linux 上需要的系统库，"
            "尤其是 Pango。"
        ) from exc

    def safe_fetcher(url: str) -> dict[str, Any]:
        parsed = urlparse(url)
        if parsed.scheme in ("http", "https") and not allow_remote_resources:
            raise URLFetchingError(f"渲染邮件 PDF 时已阻止远程资源：{url}")
        if parsed.scheme == "file" and not _is_safe_file_url(url, base_url):
            raise URLFetchingError(f"已阻止读取邮件目录外的本地资源：{url}")
        return default_url_fetcher(url)

    HTML(string=document_html, base_url=str(base_url), url_fetcher=safe_fetcher).write_pdf(str(pdf_path))


def _is_safe_file_url(url: str, base_dir: Path) -> bool:
    parsed = urlparse(url)
    path = Path(unquote(parsed.path)).resolve()
    base = base_dir.resolve()

    try:
        path.relative_to(base)
    except ValueError:
        return False
    return True


def _extract_attachments(
    attachments: list[object],
    attachments_dir: Path,
    *,
    include_inline: bool,
    overwrite: bool,
) -> tuple[list[AttachmentRecord], list[SkippedAttachment]]:
    records: list[AttachmentRecord] = []
    skipped: list[SkippedAttachment] = []
    used_names: set[str] = set()

    for attachment in attachments:
        filename = _attachment_filename(attachment)
        content_id = normalize_content_id(_safe_attr(attachment, "cid") or _safe_attr(attachment, "contentId"))
        inline = _is_inline_attachment(attachment, content_id)

        if inline and not include_inline:
            skipped.append(
                SkippedAttachment(
                    filename=filename,
                    reason="正文内联资源已随正文进入 PDF，未单独导出",
                    content_id=content_id,
                    inline=True,
                )
            )
            continue

        target = unique_path(
            attachments_dir,
            filename or _fallback_attachment_name(attachment, len(records) + 1),
            overwrite=overwrite,
            used_names=used_names,
        )

        saved_paths = _save_attachment(attachment, target)
        if not saved_paths:
            skipped.append(
                SkippedAttachment(
                    filename=filename,
                    reason="附件没有可提取的二进制内容",
                    content_id=content_id,
                    inline=inline,
                )
            )
            continue

        for saved_path in saved_paths:
            records.append(
                AttachmentRecord(
                    filename=saved_path.name,
                    path=str(saved_path),
                    size=saved_path.stat().st_size if saved_path.exists() else None,
                    mime_type=clean_msg_text(_safe_attr(attachment, "mimetype"))
                    or mimetypes.guess_type(saved_path.name)[0],
                    content_id=content_id,
                    inline=inline,
                )
            )

    return records, skipped


def _save_attachment(attachment: object, target: Path) -> list[Path]:
    data = _attachment_bytes(attachment)
    if isinstance(data, bytes):
        target.write_bytes(data)
        return [target]

    save = getattr(attachment, "save", None)
    if not callable(save):
        return []

    try:
        result = save(
            customPath=str(target.parent),
            customFilename=target.name,
            extractEmbedded=True,
            skipNotImplemented=True,
        )
    except Exception:
        return []

    saved = _paths_from_save_result(result, target.parent)
    if not saved and target.exists():
        saved = [target]
    return saved


def _attachment_bytes(attachment: object) -> bytes | None:
    for attr in ("data", "asBytes"):
        value = _safe_attr(attachment, attr)
        if callable(value):
            try:
                value = value()
            except Exception:
                value = None
        if isinstance(value, bytes):
            return value

    data = _safe_attr(attachment, "data")
    export_bytes = getattr(data, "exportBytes", None)
    if callable(export_bytes):
        try:
            value = export_bytes()
            if isinstance(value, bytes):
                return value
        except Exception:
            return None

    return None


def _paths_from_save_result(result: object, base_dir: Path) -> list[Path]:
    if not isinstance(result, tuple) or len(result) < 2:
        return []

    raw_paths = result[1]
    if raw_paths is None:
        return []
    if isinstance(raw_paths, (str, Path)):
        raw_paths = [raw_paths]

    paths: list[Path] = []
    for raw_path in raw_paths:
        path = Path(raw_path)
        if not path.is_absolute():
            path = base_dir / path
        paths.append(path.resolve())
    return paths


def _collect_metadata(msg: object) -> MessageMetadata:
    return MessageMetadata(
        subject=_stringify(_safe_attr(msg, "subject")),
        sender=_stringify(_safe_attr(msg, "sender")),
        to=_stringify(_safe_attr(msg, "to")),
        cc=_stringify(_safe_attr(msg, "cc")),
        bcc=_stringify(_safe_attr(msg, "bcc")),
        sent=_stringify(_safe_attr(msg, "date")),
        received=_stringify(_safe_attr(msg, "receivedTime")),
        message_id=_stringify(_safe_attr(msg, "messageId")),
    )


def _message_body_html(msg: object) -> bytes | str | None:
    for attr in ("htmlBodyPrepared", "htmlBody"):
        value = _safe_attr(msg, attr)
        if value:
            return value

    body = _safe_attr(msg, "body")
    if body:
        return plain_text_to_html(body)

    return "<html><body></body></html>"


def _write_manifest(
    *,
    manifest_path: Path,
    source_path: Path,
    pdf_path: Path,
    html_path: Path | None,
    metadata: MessageMetadata,
    attachments: list[AttachmentRecord],
    skipped: list[SkippedAttachment],
) -> None:
    payload = {
        "source": str(source_path),
        "pdf": str(pdf_path),
        "html": str(html_path) if html_path else None,
        "message": asdict(metadata),
        "attachments": [asdict(record) for record in attachments],
        "skipped_attachments": [asdict(record) for record in skipped],
    }
    manifest_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _attachment_filename(attachment: object) -> str | None:
    get_filename = getattr(attachment, "getFilename", None)
    if callable(get_filename):
        try:
            filename = get_filename()
            if filename:
                return safe_filename(filename)
        except Exception:
            pass

    for attr in ("longFilename", "shortFilename", "name", "displayName"):
        value = _safe_attr(attachment, attr)
        if value:
            return safe_filename(value)
    return None


def _fallback_attachment_name(attachment: object, index: int) -> str:
    extension = _safe_attr(attachment, "extension")
    if extension:
        extension = str(extension)
        if not extension.startswith("."):
            extension = f".{extension}"
    else:
        extension = ""
    return f"attachment_{index}{extension}"


def _is_inline_attachment(attachment: object, content_id: str | None) -> bool:
    if bool(_safe_attr(attachment, "hidden")):
        return True
    if content_id:
        return True

    rendering_position = _safe_attr(attachment, "renderingPosition")
    if isinstance(rendering_position, int) and rendering_position not in (-1, 0xFFFFFFFF):
        return True

    return False


def _assert_output_writable(path: Path, overwrite: bool) -> None:
    if path.exists() and not overwrite:
        raise FileExistsError(f"输出文件已存在，请添加 --overwrite 覆盖：{path}")


def _safe_attr(obj: object, attr: str) -> Any:
    try:
        return getattr(obj, attr)
    except Exception:
        return None


def _stringify(value: object | None) -> str | None:
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    return clean_msg_text(value)
