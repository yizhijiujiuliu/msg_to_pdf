from __future__ import annotations

import base64
import html
import mimetypes
import re
import struct
from dataclasses import dataclass
from typing import Iterable
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from .utils import clean_msg_text, normalize_content_id

CID_URL_RE = re.compile(r"url\(\s*(['\"]?)cid:([^'\")]+)\1\s*\)", re.IGNORECASE)


@dataclass(frozen=True)
class MessageMetadata:
    subject: str | None = None
    sender: str | None = None
    to: str | None = None
    cc: str | None = None
    bcc: str | None = None
    sent: str | None = None
    received: str | None = None
    message_id: str | None = None


DEFAULT_CSS = """
@page {
  size: A4;
  margin: 16mm 14mm;
}

html {
  color: #172033;
  font-family: "Noto Sans CJK SC", "Noto Sans", "DejaVu Sans", sans-serif;
  font-size: 11pt;
  line-height: 1.48;
}

body {
  margin: 0;
}

img {
  height: auto;
  max-width: 100%;
}

table {
  border-collapse: collapse;
  max-width: 100%;
}

td,
th {
  vertical-align: top;
}

pre {
  white-space: pre-wrap;
}

.message-header {
  border-bottom: 1px solid #d7dce7;
  margin-bottom: 18px;
  padding-bottom: 14px;
}

.message-title {
  font-size: 18pt;
  font-weight: 700;
  line-height: 1.25;
  margin: 0 0 10px;
}

.message-meta {
  display: table;
  width: 100%;
}

.message-meta-row {
  display: table-row;
}

.message-meta-label,
.message-meta-value {
  display: table-cell;
  padding: 2px 0;
}

.message-meta-label {
  color: #667085;
  font-weight: 700;
  padding-right: 12px;
  white-space: nowrap;
  width: 1%;
}

.message-body {
  overflow-wrap: anywhere;
}
"""


def build_document_html(
    raw_body_html: bytes | str | None,
    metadata: MessageMetadata,
    attachments: Iterable[object],
    *,
    embed_remote_resources: bool = True,
) -> str:
    body_html = _decode_html(raw_body_html)
    body_html = _inject_cid_images(body_html, attachments)
    if embed_remote_resources:
        body_html = _inject_remote_images(body_html)
    body_html = _normalize_image_tags(body_html)
    existing_styles, body_contents = _extract_html_parts(body_html)
    title = html.escape(metadata.subject or "邮件正文")

    return f"""<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <title>{title}</title>
  <style>{DEFAULT_CSS}</style>
  {existing_styles}
</head>
<body>
  {_render_header(metadata)}
  <main class="message-body">
    {body_contents}
  </main>
</body>
</html>
"""


def plain_text_to_html(body_text: object | None) -> str:
    escaped = html.escape("" if body_text is None else str(body_text))
    return f"<html><body><pre>{escaped}</pre></body></html>"


def _decode_html(raw_body_html: bytes | str | None) -> str:
    if raw_body_html is None:
        return "<html><body></body></html>"
    if isinstance(raw_body_html, bytes):
        return raw_body_html.decode("utf-8", errors="replace")
    return str(raw_body_html)


def _extract_html_parts(body_html: str) -> tuple[str, str]:
    BeautifulSoup = _beautiful_soup()
    soup = BeautifulSoup(body_html, "html.parser")
    styles = "\n".join(str(tag) for tag in soup.find_all("style"))

    if soup.body:
        contents = soup.body.decode_contents()
    else:
        contents = soup.decode()

    return styles, contents


def _render_header(metadata: MessageMetadata) -> str:
    rows = [
        ("发件人", metadata.sender),
        ("发送时间", metadata.sent),
        ("接收时间", metadata.received),
        ("收件人", metadata.to),
        ("抄送", metadata.cc),
        ("密送", metadata.bcc),
        ("Message-ID", metadata.message_id),
    ]
    rows_html = "\n".join(_render_meta_row(label, value) for label, value in rows if value)
    subject = html.escape(metadata.subject or "（无主题）")

    return f"""<header class="message-header">
  <h1 class="message-title">{subject}</h1>
  <div class="message-meta">
    {rows_html}
  </div>
</header>"""


def _render_meta_row(label: str, value: str | None) -> str:
    return f"""<div class="message-meta-row">
  <div class="message-meta-label">{html.escape(label)}</div>
  <div class="message-meta-value">{html.escape(value or "")}</div>
</div>"""


def _inject_cid_images(body_html: str, attachments: Iterable[object]) -> str:
    cid_map = _build_cid_map(attachments)
    if not cid_map:
        return body_html

    BeautifulSoup = _beautiful_soup()
    soup = BeautifulSoup(body_html, "html.parser")

    for tag in soup.find_all(True):
        for attr in ("src", "href", "background"):
            current = tag.get(attr)
            cid = normalize_content_id(current)
            if cid and cid in cid_map:
                tag[attr] = cid_map[cid]

        style = tag.get("style")
        if style:
            tag["style"] = CID_URL_RE.sub(lambda match: _style_url_replacement(match, cid_map), style)

    return soup.decode()


def _inject_remote_images(body_html: str) -> str:
    BeautifulSoup = _beautiful_soup()
    soup = BeautifulSoup(body_html, "html.parser")

    for image in soup.find_all("img"):
        src = image.get("src")
        if not _is_remote_url(src):
            continue

        data_url = _download_image_as_data_url(str(src))
        if data_url:
            image["src"] = data_url

    return soup.decode()


def _normalize_image_tags(body_html: str) -> str:
    BeautifulSoup = _beautiful_soup()
    soup = BeautifulSoup(body_html, "html.parser")

    for image in soup.find_all("img"):
        src = str(image.get("src") or "")
        width, height = _image_dimensions(src)

        if width and not _valid_positive_int(image.get("width")):
            image["width"] = str(width)
        if height and not _valid_positive_int(image.get("height")):
            image["height"] = str(height)

        style = _clean_image_style(str(image.get("style") or ""))
        if width:
            style["max-width"] = "100%"
            style["height"] = "auto"
        style.setdefault("display", "block")

        image["style"] = "; ".join(f"{key}: {value}" for key, value in style.items())

    return soup.decode()


def _clean_image_style(style: str) -> dict[str, str]:
    declarations: dict[str, str] = {}

    for declaration in style.split(";"):
        if ":" not in declaration:
            continue
        key, value = declaration.split(":", 1)
        key = key.strip().lower()
        value = value.strip()
        if not key or not value:
            continue
        if key in {"width", "height"} and value.lower() == "auto":
            continue
        declarations[key] = value

    return declarations


def _image_dimensions(src: str) -> tuple[int | None, int | None]:
    if not src.startswith("data:image/"):
        return None, None

    try:
        _, encoded = src.split(",", 1)
        data = base64.b64decode(encoded)
        return _basic_image_dimensions(data)
    except Exception:
        return None, None


def _valid_positive_int(value: object | None) -> bool:
    try:
        return int(str(value)) > 0
    except Exception:
        return False


def _is_remote_url(value: object | None) -> bool:
    if not value:
        return False
    return urlparse(str(value)).scheme in ("http", "https")


def _download_image_as_data_url(url: str) -> str | None:
    request = Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/125.0 Safari/537.36"
            ),
            "Accept": "image/png,image/jpeg,image/gif,image/*,*/*",
        },
    )

    try:
        with urlopen(request, timeout=15) as response:
            content_type = response.headers.get_content_type()
            if not content_type.startswith("image/"):
                return None
            data = response.read(10 * 1024 * 1024)
    except Exception:
        return None

    return _image_data_url(data, content_type)


def _image_data_url(data: bytes, content_type: str | None) -> str | None:
    image_content_type = _basic_image_mime(data) or clean_msg_text(content_type)
    if not image_content_type or not str(image_content_type).startswith("image/"):
        return None

    encoded = base64.b64encode(data).decode("ascii")
    return f"data:{image_content_type};base64,{encoded}"


def _basic_image_mime(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return None


def _basic_image_dimensions(data: bytes) -> tuple[int | None, int | None]:
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if data.startswith((b"GIF87a", b"GIF89a")) and len(data) >= 10:
        return struct.unpack("<HH", data[6:10])
    if data.startswith(b"\xff\xd8"):
        return _jpeg_dimensions(data)
    return None, None


def _jpeg_dimensions(data: bytes) -> tuple[int | None, int | None]:
    index = 2
    while index + 9 < len(data):
        if data[index] != 0xFF:
            index += 1
            continue

        marker = data[index + 1]
        index += 2

        while marker == 0xFF and index < len(data):
            marker = data[index]
            index += 1

        if marker in (0xD8, 0xD9):
            continue
        if marker == 0xDA or index + 2 > len(data):
            break

        segment_length = int.from_bytes(data[index:index + 2], "big")
        if segment_length < 2 or index + segment_length > len(data):
            break

        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height = int.from_bytes(data[index + 3:index + 5], "big")
            width = int.from_bytes(data[index + 5:index + 7], "big")
            return width, height

        index += segment_length

    return None, None


def _style_url_replacement(match: re.Match[str], cid_map: dict[str, str]) -> str:
    cid = normalize_content_id(match.group(2))
    if cid and cid in cid_map:
        return f"url('{cid_map[cid]}')"
    return match.group(0)


def _build_cid_map(attachments: Iterable[object]) -> dict[str, str]:
    cid_map: dict[str, str] = {}

    for attachment in attachments:
        cid = normalize_content_id(_safe_attr(attachment, "cid") or _safe_attr(attachment, "contentId"))
        if not cid:
            continue

        data = _safe_attr(attachment, "data")
        if not isinstance(data, bytes):
            continue

        mime_type = clean_msg_text(_safe_attr(attachment, "mimetype"))
        if not mime_type:
            filename = _attachment_filename(attachment)
            mime_type = mimetypes.guess_type(filename or "")[0]
        if not mime_type or not str(mime_type).startswith("image/"):
            mime_type = "image/png"

        data_url = _image_data_url(data, mime_type)
        if not data_url:
            continue
        cid_map[cid] = data_url
        cid_map[f"<{cid}>"] = data_url

    return cid_map


def _attachment_filename(attachment: object) -> str | None:
    get_filename = getattr(attachment, "getFilename", None)
    if callable(get_filename):
        try:
            return str(get_filename())
        except Exception:
            pass

    for attr in ("longFilename", "shortFilename", "name", "displayName"):
        value = _safe_attr(attachment, attr)
        if value:
            return str(value)
    return None


def _safe_attr(obj: object, attr: str) -> object | None:
    try:
        return getattr(obj, attr)
    except Exception:
        return None


def _beautiful_soup() -> type:
    try:
        from bs4 import BeautifulSoup
    except ImportError as exc:
        raise RuntimeError("缺少依赖：请安装 beautifulsoup4。") from exc

    return BeautifulSoup
