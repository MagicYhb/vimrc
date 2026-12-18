#!/usr/bin/env python3
"""在同一棵目录树中，为不同目录设置不同的展开深度。"""

import argparse
import fnmatch
import os
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class DepthRule:
    parts: tuple[str, ...]
    depth: int


def non_negative_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("深度必须是整数") from exc
    if number < 0:
        raise argparse.ArgumentTypeError("深度不能小于 0")
    return number


def parse_rule(value: str) -> DepthRule:
    path_text, separator, depth_text = value.rpartition("=")
    if not separator or not path_text:
        raise argparse.ArgumentTypeError("规则格式应为 PATH=DEPTH，例如 src=4")

    path = Path(path_text)
    if path.is_absolute() or ".." in path.parts:
        raise argparse.ArgumentTypeError("规则路径必须是相对于根目录的路径，且不能包含 '..'")

    parts = () if path == Path(".") else path.parts
    return DepthRule(parts=parts, depth=non_negative_int(depth_text))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="以 tree 风格输出目录，并允许不同目录使用不同展开深度。",
        epilog=(
            "示例：\n"
            "  %(prog)s -L 1 -r src=4 -r docs=2 .\n"
            "  %(prog)s -L 2 -r src/api=5 -I 'node_modules|.git' .\n"
            "  %(prog)s -L 2 -r .=3 -a --dirs-only ."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("root", nargs="?", default=".", help="根目录，默认是当前目录")
    parser.add_argument(
        "-L", "--level", type=non_negative_int, default=2,
        help="未匹配规则时的全局展开深度，默认是 2",
    )
    parser.add_argument(
        "-r", "--rule", action="append", type=parse_rule, default=[],
        metavar="PATH=DEPTH",
        help="为目录设置独立深度；可重复使用，路径相对于根目录",
    )
    parser.add_argument(
        "-I", "--ignore", action="append", default=[], metavar="PATTERN",
        help="忽略匹配的文件或目录，可用 | 分隔多个模式，也可重复使用",
    )
    parser.add_argument("-a", "--all", action="store_true", help="显示隐藏文件和目录")
    parser.add_argument("--dirs-only", action="store_true", help="只显示目录")
    return parser


class DepthTree:
    def __init__(
        self,
        root: Path,
        default_depth: int,
        rules: list[DepthRule],
        ignore_patterns: list[str],
        show_all: bool,
        dirs_only: bool,
    ) -> None:
        self.root = root
        self.default_depth = default_depth
        # 相同路径重复配置时，后一条规则覆盖前一条。
        self.rules = {rule.parts: rule for rule in rules}
        self.ignore_patterns = ignore_patterns
        self.show_all = show_all
        self.dirs_only = dirs_only

    def active_rule(self, parts: tuple[str, ...]) -> DepthRule | None:
        matches = [
            rule for rule_parts, rule in self.rules.items()
            if parts[:len(rule_parts)] == rule_parts
        ]
        return max(matches, key=lambda rule: len(rule.parts), default=None)

    def leads_to_rule(self, parts: tuple[str, ...]) -> bool:
        """当前目录是否是某个规则目录的祖先。"""
        return any(
            len(parts) < len(rule_parts) and rule_parts[:len(parts)] == parts
            for rule_parts in self.rules
        )

    def should_expand(self, parts: tuple[str, ...]) -> bool:
        # 深层规则的目标必须先可达，不能让其祖先被全局深度提前截断。
        if self.leads_to_rule(parts):
            return True

        rule = self.active_rule(parts)
        if rule is None:
            current_depth = len(parts)
            limit = self.default_depth
        else:
            current_depth = len(parts) - len(rule.parts)
            limit = rule.depth
        return current_depth < limit

    def is_ignored(self, name: str) -> bool:
        if not self.show_all and name.startswith("."):
            return True
        return any(fnmatch.fnmatchcase(name, pattern) for pattern in self.ignore_patterns)

    def entries(self, directory: Path) -> list[os.DirEntry[str]]:
        with os.scandir(directory) as iterator:
            entries = [entry for entry in iterator if not self.is_ignored(entry.name)]

        if self.dirs_only:
            entries = [entry for entry in entries if entry.is_dir(follow_symlinks=False)]

        # 目录优先，其余按名称排序；不跟随目录符号链接，避免循环。
        entries.sort(key=lambda entry: (
            not entry.is_dir(follow_symlinks=False),
            entry.name.casefold(),
            entry.name,
        ))
        return entries

    @staticmethod
    def display_name(entry: os.DirEntry[str]) -> str:
        if entry.is_symlink():
            try:
                return f"{entry.name} -> {os.readlink(entry.path)}"
            except OSError:
                return entry.name
        if entry.is_dir(follow_symlinks=False):
            return f"{entry.name}/"
        return entry.name

    def walk(self, directory: Path, parts: tuple[str, ...], prefix: str = "") -> None:
        try:
            entries = self.entries(directory)
        except OSError as exc:
            print(f"{prefix}└── [无法读取目录：{exc.strerror or exc}]", file=sys.stderr)
            return

        for index, entry in enumerate(entries):
            is_last = index == len(entries) - 1
            connector = "└── " if is_last else "├── "
            print(f"{prefix}{connector}{self.display_name(entry)}")

            if not entry.is_dir(follow_symlinks=False):
                continue

            child_parts = parts + (entry.name,)
            if self.should_expand(child_parts):
                extension = "    " if is_last else "│   "
                self.walk(Path(entry.path), child_parts, prefix + extension)

    def run(self) -> None:
        print(self.root)
        if self.should_expand(()):
            self.walk(self.root, ())


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    root = Path(args.root)

    if not root.is_dir():
        parser.error(f"根目录不存在或不是目录：{root}")

    for rule in args.rule:
        target = root.joinpath(*rule.parts)
        if not target.is_dir():
            parser.error(f"规则路径不存在或不是目录：{target}")

    ignore_patterns = [
        pattern
        for group in args.ignore
        for pattern in group.split("|")
        if pattern
    ]

    tree = DepthTree(
        root=root,
        default_depth=args.level,
        rules=args.rule,
        ignore_patterns=ignore_patterns,
        show_all=args.all,
        dirs_only=args.dirs_only,
    )
    try:
        tree.run()
    except BrokenPipeError:
        return 0
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
