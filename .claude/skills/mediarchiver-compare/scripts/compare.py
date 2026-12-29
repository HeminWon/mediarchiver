"""完整 MD5 单向比对文件，生成报告和供用户手动执行的简易 Shell 归集脚本。"""

import argparse
import collections
import csv
import hashlib
import json
import os
import re
import secrets
import shlex
import stat
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

COLUMNS = ["状态", "源文件", "目标文件", "源大小MiB", "目标大小MiB", "说明"]
STATUSES = ["找到相同副本", "未找到相同副本", "无法确定"]
ARTIFACTS = {
    "all": "全部对比.csv", "attention": "需关注.csv", "snapshot": "文件与摘要.json",
    "shell": "collect.sh",
}
csv.field_size_limit(sys.maxsize)


def progress(message):
    print(message, file=sys.stderr, flush=True)


def signature(st):
    return [st.st_size, st.st_mtime_ns, st.st_dev, st.st_ino]


def regular_state(path):
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"不是普通文件：{path}")
    return signature(st)


def child(root, relative):
    rel = Path(relative)
    if not relative or rel.is_absolute() or ".." in rel.parts or rel == Path("."):
        raise ValueError(f"不安全的相对路径：{relative!r}")
    current = root
    for part in rel.parts:
        current /= part
        if current.is_symlink():
            raise ValueError(f"路径包含符号链接：{current}")
    return current


def fingerprint(path, expected=None):
    before = regular_state(path)
    if expected is not None and before != expected:
        raise ValueError(f"文件自扫描后变化：{path}")
    digest = hashlib.md5()
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as handle:
        if signature(os.fstat(handle.fileno())) != before:
            raise ValueError(f"文件在打开前变化：{path}")
        for block in iter(lambda: handle.read(4 * 1024 * 1024), b""):
            digest.update(block)
        if signature(os.fstat(handle.fileno())) != before:
            raise ValueError(f"文件在读取时变化：{path}")
    if regular_state(path) != before:
        raise ValueError(f"文件在读取后变化：{path}")
    return digest.hexdigest(), before


def scan(root, output, *, source=False):
    files, excluded, errors = [], [], []

    def visit(folder):
        try:
            with os.scandir(folder) as entries:
                entries = sorted(entries, key=lambda entry: entry.name)
        except OSError as exc:
            errors.append(f"{folder}：{exc}")
            return
        for entry in entries:
            path = Path(entry.path)
            rel = str(path.relative_to(root))
            if entry.name.startswith(".") or path == output or (source and path == root / "000"):
                excluded.append(rel)
                continue
            try:
                if entry.is_symlink():
                    excluded.append(rel)
                elif entry.is_dir(follow_symlinks=False):
                    visit(path)
                elif entry.is_file(follow_symlinks=False):
                    item = {"relative": rel, "stat": None, "md5": None, "errors": []}
                    files.append(item)
                    try:
                        item["stat"] = regular_state(path)
                    except (OSError, ValueError) as exc:
                        item["errors"].append(str(exc))
                else:
                    excluded.append(rel)
            except OSError as exc:
                errors.append(f"{path}：{exc}")
    visit(root)
    return {
        "root": str(root), "files": files, "excluded": excluded, "scan_errors": errors,
        "inventory": {item["relative"]: item["stat"] for item in files},
    }


def hash_files(section):
    root = Path(section["root"])
    files = section["files"]
    started = last_update = time.monotonic()
    size = 0
    progress(f"读取完整摘要：{root}（{len(files)} 个文件）")
    for index, item in enumerate(files, 1):
        if not item["errors"]:
            try:
                item["md5"], _ = fingerprint(child(root, item["relative"]), item["stat"])
                size += item["stat"][0]
            except (OSError, ValueError) as exc:
                item["errors"].append(str(exc))
        now = time.monotonic()
        if index == len(files) or now - last_update >= 2:
            progress(f"已处理 {index}/{len(files)}，已校验 {size / 1048576:.1f} MiB，"
                     f"耗时 {now - started:.1f} 秒")
            last_update = now


def classify(source, target):
    exact = collections.defaultdict(list)
    for item in target["files"]:
        if item["md5"] and not item["errors"]:
            exact[item["md5"]].append(item["relative"])
    incomplete = bool(target["scan_errors"] or any(
        item["errors"] or not item["md5"] for item in target["files"]
    ))
    results = []
    for item in source["files"]:
        matches, blocked = [], ""
        if item["errors"] or not item["md5"]:
            status = "无法确定"
            note = "；".join(item["errors"]) or "无法取得源文件 MD5"
            blocked = "源文件读取或稳定性检查失败"
        elif matches := sorted(exact.get(item["md5"], [])):
            status, note = "找到相同副本", "完整 MD5 一致"
        elif incomplete:
            status, note = "无法确定", "目标扫描或读取不完整，不能确认是否存在相同副本"
            blocked = "目标扫描或读取不完整"
        else:
            status, note = "未找到相同副本", "目标中未找到 MD5 一致的文件；不代表没有对应内容"
            blocked = ("源扫描不完整或最终清单变化" if source["scan_errors"]
                       else source.get("move_blocked") or
                       source.get("destination_blockers", {}).get(item["relative"], ""))
        if blocked:
            note += "；不列入归集脚本：" + blocked
        results.append({
            "source": item["relative"], "status": status, "targets": matches,
            "note": note, "move_blocked": blocked,
        })
    return sorted(results, key=lambda row: (STATUSES.index(row["status"]), row["source"]))


def inside(path, parent):
    return path == parent or parent in path.parents


def movement_blocker(source, target):
    collection = source / "000"
    if os.path.lexists(collection) and not stat.S_ISDIR(collection.lstat().st_mode):
        return "源目录下的 000 必须是实际目录，禁止使用文件或符号链接"
    return ""


def prepare_paths(source, target, output):
    source, target = source.expanduser().resolve(), target.expanduser().resolve()
    for root in (source, target):
        if not root.is_dir() or not os.access(root, os.R_OK | os.X_OK):
            raise ValueError(f"输入目录不可读：{root}")
    if source.samefile(target) or inside(source, target) or inside(target, source):
        raise ValueError("源与目标必须是独立目录，不能相同或互为祖先目录")
    if output is not None:
        output = output.expanduser().resolve()
        if output in (source, target) or inside(output, source / "000"):
            raise ValueError("输出目录不能是输入根目录，也不能位于源目录的 000 中")
        if inside(source, output) or inside(target, output):
            raise ValueError("输出目录不能包含输入目录，否则会排除输入扫描")
        output.mkdir(parents=True, exist_ok=True)
    else:
        output = Path(tempfile.mkdtemp(prefix="mediarchiver-compare-")).resolve()
    return source, target, output


def report_prefix(source):
    for folder in (source, *source.parents):
        match = re.fullmatch(r"([0-9]{4})/(0[1-9]|1[0-2])",
                             f"{folder.parent.name}/{folder.name}")
        if not match:
            match = re.match(r"([0-9]{4})[-_]?(0[1-9]|1[0-2])(?:\D|$)", folder.name)
        if match and int(match[1]) > 0:
            return match[1] + match[2]
    return "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(6))


def reserve_artifacts(output, prefix):
    for batch in range(10000):
        suffix = "" if batch == 0 else f"_batch{batch:03d}"
        paths = {key: output / f"{prefix}_{Path(name).stem}{suffix}{Path(name).suffix}"
                 for key, name in ARTIFACTS.items()}
        lock = output / f".{prefix}{suffix}.lock"
        if any(os.path.lexists(path) for path in paths.values()) or os.path.lexists(lock):
            continue
        try:
            lock.touch(exist_ok=False)
        except FileExistsError:
            continue
        if any(os.path.lexists(path) for path in paths.values()):
            lock.unlink()
            continue
        return paths, lock
    raise ValueError("无法分配新的报告批次")


def write_json(path, data):
    with path.open("x", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())


def report_rows(data, results):
    sources = {item["relative"]: item for item in data["source"]["files"]}
    targets = {item["relative"]: item for item in data["target"]["files"]}
    rows = []
    for result in results:
        item = sources[result["source"]]
        matches = [targets[relative] for relative in result["targets"]]
        rows.append(dict(zip(COLUMNS, [
            result["status"], item["relative"], " | ".join(result["targets"]),
            f"{item['stat'][0] / 1048576:.3f}" if item["stat"] else "",
            " | ".join(f"{other['stat'][0] / 1048576:.3f}" for other in matches),
            result["note"],
        ], strict=True)))
    if len(rows) != len(sources) or len({row["源文件"] for row in rows}) != len(rows):
        raise ValueError("源文件与 CSV 行数不一致")
    return rows


def write_reports(paths, data, results):
    rows = report_rows(data, results)
    attention = [row for row in rows if row["状态"] != "找到相同副本"]
    for key, records in (("all", rows), ("attention", attention)):
        with paths[key].open("x", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=COLUMNS)
            writer.writeheader()
            writer.writerows(records)
        with paths[key].open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            if reader.fieldnames != COLUMNS or list(reader) != records:
                raise ValueError("CSV 回读校验失败")
    write_json(paths["snapshot"], data)
    return attention


def recheck_inventory(section, output, *, source=False):
    current = scan(Path(section["root"]), output, source=source)
    inventory = current["inventory"]
    if inventory != section["inventory"] or current["scan_errors"]:
        section["scan_errors"].append("最终清单或文件状态变化，本次不生成移动命令")
    for item in section["files"]:
        if inventory.get(item["relative"]) != item["stat"]:
            item["errors"].append("最终清单或文件状态变化")
            item["md5"] = None


def destination_check(root, relative):
    target = child(root, "000/" + relative)
    current = target.parent
    while current != root:
        if os.path.lexists(current) and not stat.S_ISDIR(current.lstat().st_mode):
            raise ValueError(f"目标父路径不是实际目录：{current}")
        current = current.parent
    if os.path.lexists(target):
        raise ValueError(f"目标已存在，禁止覆盖：{target}")
    return target


def destination_blockers(root, results):
    blocked = {}
    candidates = collections.defaultdict(list)
    for row in results:
        if row["status"] != "未找到相同副本" or row["move_blocked"]:
            continue
        relative = row["source"]
        try:
            target = destination_check(root, relative)
        except (OSError, ValueError) as exc:
            blocked[relative] = str(exc)
            continue
        key = unicodedata.normalize("NFC", str(target)).casefold()
        candidates[key].append(relative)
    for group in candidates.values():
        if len(group) > 1:
            for relative in group:
                blocked[relative] = "移动目标存在大小写或 Unicode 名称冲突"
    return blocked


def write_shell(path, root, results):
    selected = [row for row in results
                if row["status"] == "未找到相同副本" and not row["move_blocked"]]
    if not selected:
        return None
    directories, moves = {}, []
    for row in selected:
        origin = child(root, row["source"])
        target = child(root, "000/" + row["source"])
        directories.setdefault(str(target.parent), None)
        moves.append(shlex.join(["mv", "-n", str(origin), str(target)]))
    lines = ["#!/bin/sh", "# 请先查看比对报告；本脚本不重新检查冲突或校验文件。", "set -e", ""]
    lines.extend(shlex.join(["mkdir", "-p", directory]) for directory in directories)
    lines.extend(["", *moves, ""])
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines))
    return str(path)


def run(args):
    source, target, output = prepare_paths(args.source, args.target, args.output)
    paths, lock = reserve_artifacts(output, report_prefix(source))
    try:
        progress("扫描源目录和目标目录")
        data = {"source": scan(source, output, source=True), "target": scan(target, output)}
        data["source"]["move_blocked"] = movement_blocker(source, target)
        for side in ("source", "target"):
            hash_files(data[side])
        progress("复查清单并生成报告")
        for side in ("source", "target"):
            recheck_inventory(data[side], output, source=side == "source")
        results = classify(data["source"], data["target"])
        data["source"]["destination_blockers"] = destination_blockers(source, results)
        results = classify(data["source"], data["target"])
        attention = write_reports(paths, data, results)
        shell = None if args.no_move else write_shell(paths["shell"], source, results)
        counts = collections.Counter(row["status"] for row in results)
        eligible = sum(row["status"] == "未找到相同副本" and not row["move_blocked"]
                       for row in results)
        summary = {
            "stage": "比对完成", "source_count": len(results),
            "target_count": len(data["target"]["files"]),
            "counts": {status: counts[status] for status in STATUSES},
            "attention_count": len(attention),
            "output": str(output), "temporary_output": args.output is None,
            "reports": {key: str(paths[key]) for key in ("all", "attention", "snapshot")},
            "errors": {side: {
                "scan": data[side]["scan_errors"],
                "files": [{"file": item["relative"], "errors": item["errors"]}
                          for item in data[side]["files"] if item["errors"]],
            } for side in ("source", "target")},
            "excluded": {side: data[side]["excluded"] for side in ("source", "target")},
            "movement_blocked": data["source"]["move_blocked"],
            "limitations": ["仅比较完整 MD5，不判断媒体格式或版本关系", "CSV 为移动前快照",
                            "未找到相同副本不等于没有对应内容；不用于对抗性完整性验证",
                            "Shell 脚本不重新检查冲突或校验文件",
                            "mv -n 可能静默跳过已有文件；退出码不证明全部移动成功"],
            "movement": {"moved": 0, "mode": "仅生成报告和脚本" if shell else "仅比对"},
            "next_step": {
                "shell": shell, "command": shlex.join(["sh", shell]) if shell else None,
                "eligible_count": eligible,
                "blocked_count": len(attention) - eligible,
                "confirmation_required": False,
                "action": "用户查看报告和脚本后手动执行" if shell else "无需执行移动",
            },
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return int(any(value["scan"] or value["files"] for value in summary["errors"].values()))
    except KeyboardInterrupt:
        print(json.dumps({"stage": "比对中断", "output": str(output),
                          "artifacts": {key: str(path) for key, path in paths.items()
                                        if path.is_file()}}, ensure_ascii=False))
        return 130
    finally:
        lock.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="源目录；排除根目录下的 000/")
    parser.add_argument("target", type=Path, help="目标目录；仅检查源到目标")
    parser.add_argument("output", type=Path, nargs="?", help="报告目录；默认创建独立临时目录")
    parser.add_argument("--no-move", action="store_true", help="仅生成报告，不生成 Shell 脚本")
    args = parser.parse_args()
    try:
        return run(args)
    except (OSError, ValueError, KeyError, TypeError, csv.Error) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
