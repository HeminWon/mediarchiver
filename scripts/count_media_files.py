#!/usr/bin/env python3
"""递归统计文件数量，将同目录下主文件名相同、后缀不同的文件合并计数。"""

import argparse
import os
from pathlib import Path


def count_files(root: Path) -> tuple[int, int]:
    """返回实际文件数和合并后文件数，跳过隐藏文件、隐藏目录和符号链接。"""
    if not root.is_dir():
        raise NotADirectoryError(f"目录不存在或不是目录：{root}")

    total = 0
    merged = 0
    pending = [root]
    while pending:
        directory = pending.pop()
        stems = set()
        with os.scandir(directory) as entries:
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    pending.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    total += 1
                    stem, _ = os.path.splitext(entry.name)
                    stems.add(stem)
        merged += len(stems)
    return total, merged


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="需要递归统计的目录")
    args = parser.parse_args()
    try:
        total, merged = count_files(args.directory)
    except OSError as error:
        parser.exit(1, f"统计失败，未生成完整结果：{error}\n")
    print(f"目录：{args.directory}")
    print(f"实际文件数：{total}")
    print(f"合并减少数：{total - merged}")
    print(f"合并后文件数：{merged}")
    print("统计范围：跳过以 . 开头的隐藏文件和隐藏目录；不统计符号链接；仅在同一目录内合并。")
    print("合并规则：去掉最后一个扩展名后名称相同即合并，主文件名区分大小写。")


if __name__ == "__main__":
    main()
