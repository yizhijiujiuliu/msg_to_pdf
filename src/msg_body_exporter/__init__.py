"""把 Outlook MSG 邮件正文转成 PDF，并提取附件。"""

from __future__ import annotations

__all__ = ["ConversionConfig", "ConversionResult", "convert_msg"]

__version__ = "0.1.0"


def __getattr__(name: str) -> object:
    if name in __all__:
        from .converter import ConversionConfig, ConversionResult, convert_msg

        exports = {
            "ConversionConfig": ConversionConfig,
            "ConversionResult": ConversionResult,
            "convert_msg": convert_msg,
        }
        return exports[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
