"""读取媒体目录中的 CSV，预览、执行重命名或按日志回退。仅使用 Python 标准库。"""

import argparse
import contextlib
import csv
import hashlib
import io
import json
import os
import re
import stat
import sys
import unicodedata
from pathlib import Path

DEFAULT_CSV = ".rename/rename-map.csv"

REQUIRED_COLUMNS = {"状态", "原文件名", "新文件名", "完整SHA256", "分组"}


def normalized(name):
    return unicodedata.normalize("NFC", name).casefold()


def file_name(value, *, allow_hidden=False):
    if (
        not value
        or value in (".", "..")
        or (value.startswith(".") and not allow_hidden)
        or any(char in value for char in ("/", "\\", "\0"))
        or Path(value).name != value
    ):
        scope = "文件名" if allow_hidden else "非隐藏文件名"
        raise ValueError(f"仅允许目录内的{scope}：{value!r}")
    return value


def regular_file(path):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError(f"不是普通文件，拒绝目录或符号链接：{path}")
    return path.stat()


def fingerprint(path):
    before = regular_file(path)
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    after = regular_file(path)
    if (before.st_ino, before.st_size, before.st_mtime_ns) != (
        after.st_ino, after.st_size, after.st_mtime_ns
    ):
        raise ValueError(f"读取期间文件发生变化：{path.name}")
    return {"size": after.st_size, "mtime_ns": after.st_mtime_ns, "sha256": digest.hexdigest()}


def verify(path, entry):
    actual = fingerprint(path)
    for field in ("sha256", "size", "mtime_ns"):
        if field in entry and actual[field] != entry[field]:
            raise ValueError(f"文件 {field} 不一致：{path.name}")
    return actual


def control_paths(root, csv_name):
    parts = csv_name.split("/")
    if len(parts) != 2 or parts[0] != ".rename":
        raise ValueError("计划文件必须位于 .rename/，格式为 .rename/<批次名>.csv")
    name = file_name(parts[1], allow_hidden=True)
    folder = root / ".rename"
    if not stat.S_ISDIR(folder.lstat().st_mode):
        raise ValueError(".rename 必须是实际目录，不能是文件或符号链接")
    if Path(name).suffix.lower() != ".csv":
        raise ValueError("计划文件必须使用 .csv 扩展名")
    prefix = Path(name).stem
    return {
        "csv": folder / name,
        "state": folder / f"{prefix}.state.json",
        "journal": folder / f"{prefix}.operations.jsonl",
        "lock": folder / "rename.lock",
    }


def validate_entries(entries):
    sources, targets, groups = set(), set(), {}
    for entry in entries:
        source, target = file_name(entry["source"]), file_name(entry["destination"])
        if not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]):
            raise ValueError(f"缺少有效的完整 SHA-256：{source}")
        if normalized(source) in sources or normalized(target) in targets:
            raise ValueError(f"CSV 中存在重复源文件或目标文件：{source} -> {target}")
        if Path(source).suffix != Path(target).suffix:
            raise ValueError(f"必须保留原扩展名及大小写：{source} -> {target}")
        if normalized(source) == normalized(target):
            raise ValueError(f"源名与目标名相同或仅大小写/Unicode 形式不同：{source}")
        sources.add(normalized(source))
        targets.add(normalized(target))
        groups.setdefault(entry["group"], set()).add(Path(target).stem)
    if sources & targets:
        raise ValueError("不支持名称交换或目标占用其他源文件名，请拆分为独立批次")
    if any(len(stems) != 1 for stems in groups.values()):
        raise ValueError("同组文件必须使用相同的目标 stem，以保留 Live Photo/sidecar 配对")


def read_csv(paths):
    regular_file(paths["csv"])
    raw = paths["csv"].read_bytes()
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
    headers = reader.fieldnames or []
    if len(headers) != len(set(headers)):
        raise ValueError("CSV 存在重复列名")
    if not REQUIRED_COLUMNS <= set(headers):
        raise ValueError("CSV 必须包含状态、原文件名、新文件名、完整SHA256、分组")
    entries, blocked_groups = [], set()
    for row in reader:
        if None in row or any(value is None for value in row.values()):
            raise ValueError(f"CSV 第 {reader.line_num} 行列数不正确")
        source = row["原文件名"]
        group = row["分组"]
        if not group.strip():
            raise ValueError(f"CSV 第 {reader.line_num} 行缺少分组")
        status = row["状态"].strip()
        if status in ("skipped", "unchanged", "conflict"):
            blocked_groups.add(group)
            continue
        if status != "ready":
            raise ValueError(f"CSV 第 {reader.line_num} 行状态无效：{status}")
        entries.append({
            "source": source,
            "destination": row["新文件名"],
            "sha256": row["完整SHA256"].strip().lower(),
            "group": group,
        })
    if any(entry["group"] in blocked_groups for entry in entries):
        raise ValueError("同组包含不可执行成员，请将整组标记为 skipped")
    validate_entries(entries)
    return entries, hashlib.sha256(raw).hexdigest()


def target_available(root, name):
    if any(normalized(path.name) == normalized(name) for path in root.iterdir()):
        raise ValueError(f"目标已存在，禁止覆盖：{name}")


def preflight_originals(root, entries):
    snapshots = []
    for entry in entries:
        target_available(root, entry["destination"])
        snapshots.append({**entry, **verify(root / entry["source"], entry)})
    return snapshots


def read_state(paths, root):
    regular_file(paths["state"])
    raw = paths["state"].read_bytes()
    state = json.loads(raw)
    if state["version"] != 1 or state["directory"] != str(root):
        raise ValueError("状态文件版本或目录不匹配")
    validate_entries(state["entries"])
    for entry in state["entries"]:
        if not isinstance(entry.get("size"), int) or not isinstance(entry.get("mtime_ns"), int):
            raise ValueError("状态文件缺少文件大小或修改时间")
    return state, hashlib.sha256(raw).hexdigest()


def read_records(paths, state_digest, entries):
    if not os.path.lexists(paths["journal"]):
        return [], 0
    regular_file(paths["journal"])
    raw = paths["journal"].read_bytes()
    records, length = [], 0
    for line in raw.splitlines(keepends=True):
        if not line.endswith(b"\n"):
            print("日志末尾有未完成记录，将根据已持久化的 intent 与文件指纹恢复。", file=sys.stderr)
            break
        row = json.loads(line)
        if (
            not isinstance(row, dict)
            or row.get("state_sha256") != state_digest
            or type(row.get("index")) is not int
            or not 0 <= row["index"] < len(entries)
            or row.get("action") not in ("execute", "rollback", "recovery")
            or row.get("event") not in ("intent", "done")
        ):
            raise ValueError("操作日志与状态文件不一致或已损坏，停止操作")
        records.append(row)
        length += len(line)
    return records, length


def archive_partial_record(paths, length):
    path = paths["journal"]
    if not os.path.lexists(path) or path.stat().st_size == length:
        return
    with path.open("rb") as handle:
        handle.seek(length)
        tail = handle.read()
    backup = path.with_name(path.name + ".partial-" + hashlib.sha256(tail).hexdigest())
    if os.path.lexists(backup):
        regular_file(backup)
        if backup.read_bytes() != tail:
            raise ValueError("未完成日志的备份发生冲突")
    else:
        with backup.open("xb") as handle:
            handle.write(tail)
            handle.flush()
            os.fsync(handle.fileno())
    with path.open("r+b") as handle:
        handle.truncate(length)
        handle.flush()
        os.fsync(handle.fileno())


def checked_rename(source, target):
    # 普通 rename 兼容共享盘，但检查不能阻止外部程序在随后创建同名目标。
    target_available(target.parent, target.name)
    os.rename(source, target)


def locate_entries(root, entries, records):
    authorized = {row["index"] for row in records if row["action"] == "execute"}
    renamed = set()
    for index, entry in enumerate(entries):
        source, target = root / entry["source"], root / entry["destination"]
        old, new = os.path.lexists(source), os.path.lexists(target)
        if old and new:
            raise ValueError(f"源与目标同时存在，保留两份，请人工核实：{entry['source']}")
        if not old and not new:
            raise ValueError(f"源文件和目标文件都不存在：{entry['source']}")
        if new:
            if index not in authorized:
                raise ValueError(f"目标存在但没有执行记录：{entry['destination']}")
            verify(target, entry)
            target_available(root, entry["source"])
            renamed.add(index)
        else:
            verify(source, entry)
            target_available(root, entry["destination"])
    return renamed


@contextlib.contextmanager
def directory_lock(path):
    if sys.platform not in ("darwin", "linux"):
        raise ValueError("当前执行器仅支持 macOS 和 Linux")
    import fcntl

    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError("锁文件不是普通文件")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("该目录已有重命名任务正在运行") from exc
        yield


def perform(root, paths, state, state_digest, records, journal_length, action):
    entries = state["entries"]
    renamed = locate_entries(root, entries, records)
    if action == "execute":
        if renamed and len(renamed) != len(entries):
            raise ValueError("上次只完成部分改名，请先 rollback，再重新 execute")
        work = [] if renamed else list(range(len(entries)))
    else:
        work, seen = [], set()
        for record in reversed(records):
            index = record["index"]
            if record["action"] == "execute" and index in renamed and index not in seen:
                work.append(index)
                seen.add(index)
    if not work:
        print("无需操作：已处于所需状态。")
        return 0
    print(
        "使用普通 os.rename()，不复制媒体；检查与改名之间不能原子保证不覆盖，"
        "请勿让其他工具或用户同时写入这些源/目标路径。",
        file=sys.stderr,
    )
    groups = {}
    for index in work:
        groups.setdefault(entries[index]["group"], []).append(index)
    archive_partial_record(paths, journal_length)
    fd = os.open(paths["journal"], os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as journal:
        def log(index, operation, event):
            journal.write(json.dumps({
                "state_sha256": state_digest, "index": index, "action": operation, "event": event,
            }) + "\n")
            journal.flush()
            os.fsync(journal.fileno())

        def move(index, operation):
            entry = entries[index]
            forward = operation == "execute"
            source = root / entry["source" if forward else "destination"]
            target = root / entry["destination" if forward else "source"]
            verify(source, entry)
            log(index, operation, "intent")
            checked_rename(source, target)
            if os.path.lexists(source) or not os.path.lexists(target):
                raise ValueError(f"重命名未完成：{source.name}")
            verify(target, entry)
            log(index, operation, "done")
            print(f"{source.name} -> {target.name}", flush=True)

        for indexes in groups.values():
            try:
                for index in indexes:
                    move(index, action)
            except BaseException:
                if action == "execute":
                    for index in reversed(indexes):
                        entry = entries[index]
                        if not os.path.lexists(root / entry["source"]) and os.path.lexists(
                            root / entry["destination"]
                        ):
                            try:
                                move(index, "recovery")
                            except BaseException as exc:
                                print(f"组内回退失败，保留日志：{exc}", file=sys.stderr)
                raise
    print(f"完成 {len(work)} 个文件，完整 SHA-256、大小和修改时间校验通过。")
    return len(work)


def run(directory, action="preview", csv_name=DEFAULT_CSV):
    root = Path(directory).resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"不是目录：{root}")
    paths = control_paths(root, csv_name)
    if action == "preview":
        entries, csv_digest = read_csv(paths)
        if os.path.lexists(paths["state"]):
            state, digest = read_state(paths, root)
            if csv_digest != state["csv_sha256"]:
                raise ValueError("CSV 与已执行批次不同，请使用新 CSV 文件名开始新批次")
            records, _ = read_records(paths, digest, state["entries"])
            locate_entries(root, state["entries"], records)
        else:
            preflight_originals(root, entries)
        for entry in entries:
            print(f"{entry['source']} -> {entry['destination']}")
        print(f"共 {len(entries)} 项；仅预览，未改名或创建状态文件。")
        return
    if action not in ("execute", "rollback"):
        raise ValueError(f"未知操作：{action}")
    with directory_lock(paths["lock"]):
        if os.path.lexists(paths["state"]):
            state, digest = read_state(paths, root)
            if action == "execute" and read_csv(paths)[1] != state["csv_sha256"]:
                raise ValueError("CSV 已修改；请使用新 CSV 文件名开始新批次，回退仍使用旧日志")
        else:
            if action == "rollback":
                raise ValueError("没有该批次的状态记录，无法回退")
            if os.path.lexists(paths["journal"]):
                raise ValueError("存在孤立操作日志，停止以免覆盖历史批次")
            entries, csv_digest = read_csv(paths)
            entries = preflight_originals(root, entries)
            state = {
                "version": 1, "directory": str(root), "csv_sha256": csv_digest, "entries": entries,
            }
            with paths["state"].open("x", encoding="utf-8") as handle:
                json.dump(state, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            state, digest = read_state(paths, root)
        records, length = read_records(paths, digest, state["entries"])
        perform(root, paths, state, digest, records, length, action)


def main(argv=None):
    parser = argparse.ArgumentParser(description="按媒体目录中的 CSV 预览、重命名或回退")
    parser.add_argument("directory", help="媒体目录")
    parser.add_argument(
        "action", nargs="?", choices=("preview", "execute", "rollback"), default="preview"
    )
    parser.add_argument(
        "--csv", default=DEFAULT_CSV, help=f"计划路径 .rename/<批次名>.csv（默认 {DEFAULT_CSV}）"
    )
    args = parser.parse_args(argv)
    try:
        run(args.directory, args.action, args.csv)
    except PermissionError as exc:
        print(f"权限不足：{exc}", file=sys.stderr)
        print(
            "请检查源文件读取权限、媒体目录/共享盘 ACL 的改名权限，以及 .rename/ 的写入权限；"
            "不会自动提权、修改权限或复制文件。",
            file=sys.stderr,
        )
        return 1
    except (OSError, ValueError, KeyError, TypeError, csv.Error) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("操作中断；请保留状态文件和日志，使用 rollback 恢复。", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
