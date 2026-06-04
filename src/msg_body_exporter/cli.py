from __future__ import annotations

import argparse
import sys
from pathlib import Path


class ChineseArgumentParser(argparse.ArgumentParser):
    def format_usage(self) -> str:
        return super().format_usage().replace("usage:", "用法:")

    def format_help(self) -> str:
        return super().format_help().replace("usage:", "用法:")

    def error(self, message: str) -> None:
        message = _translate_argparse_error(message)
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}：参数错误：{message}\n")


def _translate_argparse_error(message: str) -> str:
    replacements = {
        "the following arguments are required": "缺少必填参数",
        "unrecognized arguments": "无法识别的参数",
        "argument": "参数",
        "expected one argument": "需要一个参数值",
        "invalid choice": "无效选项",
        "invalid": "无效",
    }

    for source, target in replacements.items():
        message = message.replace(source, target)
    return message


def build_parser() -> argparse.ArgumentParser:
    parser = ChineseArgumentParser(
        prog="msg-export",
        description="把 Outlook .msg 邮件正文转成 PDF，并单独提取附件。",
        add_help=False,
    )
    parser.add_argument("-h", "--help", action="help", help="显示帮助信息并退出。")
    parser.add_argument("msg", type=Path, help=".msg 文件路径。")
    parser.add_argument(
        "-o",
        "--output-dir",
        type=Path,
        help="输出目录。默认在 MSG 文件旁创建 '<文件名>_export' 目录。",
    )
    parser.add_argument("--pdf-name", default="body.pdf", help="输出目录里的 PDF 文件名。")
    parser.add_argument(
        "--attachments-dir",
        default="attachments",
        help="输出目录里的附件目录名。",
    )
    parser.add_argument(
        "--keep-html",
        action="store_true",
        help="同时保留中间 HTML 文件 body.html。",
    )
    parser.add_argument(
        "--include-inline",
        dest="include_inline",
        action="store_true",
        help="也把正文图片、签名图片等内联资源提取为附件。默认不导出内联资源。",
    )
    parser.add_argument(
        "--exclude-inline",
        dest="include_inline",
        action="store_false",
        help="不导出正文图片、签名图片等内联资源，只导出普通附件。",
    )
    parser.set_defaults(include_inline=False)
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="如果 body.pdf、body.html 或 manifest.json 已存在，则覆盖它们。",
    )
    parser.add_argument(
        "--allow-remote-resources",
        dest="allow_remote_resources",
        action="store_true",
        help="允许下载正文里的远程图片/CSS 等资源。默认已开启，保留此参数是为了显式表达意图。",
    )
    parser.add_argument(
        "--block-remote-resources",
        dest="allow_remote_resources",
        action="store_false",
        help="阻止下载正文里的远程资源，适合担心追踪像素或外连风险时使用。",
    )
    parser.set_defaults(allow_remote_resources=True)
    parser.add_argument("--quiet", action="store_true", help="只输出错误信息。")
    parser._positionals.title = "位置参数"
    parser._optionals.title = "可选参数"
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    from .converter import ConversionConfig, convert_msg

    config = ConversionConfig(
        msg_path=args.msg,
        output_dir=args.output_dir,
        pdf_name=args.pdf_name,
        attachments_dir_name=args.attachments_dir,
        keep_html=args.keep_html,
        include_inline=args.include_inline,
        allow_remote_resources=args.allow_remote_resources,
        overwrite=args.overwrite,
    )

    try:
        result = convert_msg(config)
    except Exception as exc:
        print(f"msg-export：错误：{exc}", file=sys.stderr)
        return 1

    if not args.quiet:
        print(f"PDF：{result.pdf_path}")
        print(f"附件目录：{result.attachments_dir}（已保存 {len(result.attachments)} 个）")
        if result.html_path:
            print(f"HTML：{result.html_path}")
        print(f"清单：{result.manifest_path}")
        if result.skipped_attachments:
            print(f"未单独导出：{len(result.skipped_attachments)} 个正文内联资源或暂不支持的附件")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
