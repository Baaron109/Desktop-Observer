"""Guarded file and whole-folder moves, with confirmation-bound previews and undo."""
from pathlib import Path
from datetime import datetime, timedelta, timezone
import hashlib, json, secrets, shutil, threading, os

_LOCK = threading.RLock()
_PENDING = {}
_PENDING_UNDO = {}
TTL_MINUTES = 5
MAX_ITEMS = 100
MAX_TREE_FILES = 5000
LOG_FILE = Path(__file__).resolve().parents[1] / "data" / "file_operations.jsonl"
VALID_CATEGORIES = {"Documents", "Images", "Audio", "Video", "Archives", "Code", "Other", "Mixed"}


def _tree_digest(path):
    """Stable digest of a file or folder tree; refuses symlinks and excessive trees."""
    p = Path(path)
    if p.is_symlink():
        raise PermissionError("Symbolic links are not supported in move operations.")
    h = hashlib.sha256()
    total = 0
    count = 0
    if p.is_file():
        paths = [p]
        base = p.parent
    elif p.is_dir():
        base = p
        paths = []
        for current, dirs, files in os.walk(p, followlinks=False):
            current_path = Path(current)
            for dirname in dirs:
                if (current_path / dirname).is_symlink():
                    raise PermissionError(f"Folder contains a symbolic link: {current_path / dirname}")
            dirs[:] = sorted(dirs)
            for name in files:
                fp = current_path / name
                if fp.is_symlink():
                    raise PermissionError(f"Folder contains a symbolic link: {fp}")
                if fp.is_file():
                    paths.append(fp)
                    if len(paths) > MAX_TREE_FILES:
                        raise ValueError(f"Folder contains more than {MAX_TREE_FILES} files; refusing this operation.")
    else:
        raise FileNotFoundError(str(p))
    for fp in sorted(paths, key=lambda x: str(x.relative_to(base)).casefold()):
        rel = str(fp.relative_to(base)).replace("\\", "/")
        digest = hashlib.sha256()
        size = 0
        with open(fp, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                digest.update(chunk); size += len(chunk)
        h.update(rel.encode("utf-8", "surrogatepass")); h.update(b"\0")
        h.update(str(size).encode()); h.update(b"\0"); h.update(digest.digest())
        total += size; count += 1
    return h.hexdigest(), count, total


def _validate_root(root):
    raw = Path(root).expanduser()
    if raw.is_symlink(): raise ValueError("The selected folder is a symbolic link; refusing to organise it.")
    resolved = raw.resolve(strict=True)
    if not resolved.is_dir(): raise NotADirectoryError(str(resolved))
    home = Path.home().resolve()
    try: resolved.relative_to(home)
    except ValueError: raise PermissionError("For safety, organisation is limited to folders inside your user home directory.")
    forbidden = {"windows", "program files", "program files (x86)", "appdata", "$recycle.bin"}
    if any(part.casefold() in forbidden for part in resolved.parts):
        raise PermissionError("This is a protected system/application location.")
    if resolved == home: raise PermissionError("Choose a specific folder such as Downloads or Documents, not your entire user folder.")
    return resolved


def create_plan(directory, items):
    root = _validate_root(directory)
    if len(items) > MAX_ITEMS: raise ValueError(f"A single plan is limited to {MAX_ITEMS} top-level items.")
    entries = []
    for item in items:
        src = Path(item["source"]).resolve(strict=True)
        try: src.relative_to(root)
        except ValueError: raise PermissionError("A proposed item is outside the selected folder.")
        if src.parent != root or src.is_symlink() or not (src.is_file() or src.is_dir()):
            raise PermissionError("Only regular top-level files and folders can be organised.")
        if src.is_dir() and src.name in VALID_CATEGORIES:
            continue  # Never move category folders into themselves.
        category = str(item["category"])
        if category not in VALID_CATEGORIES: raise ValueError("Unrecognised destination category.")
        digest, count, size = _tree_digest(src)
        entries.append({"kind": "folder" if src.is_dir() else "file", "source": str(src),
                        "category": category, "sha256": digest, "file_count": count, "size": size})
    token = secrets.token_urlsafe(6)
    expires = datetime.now(timezone.utc) + timedelta(minutes=TTL_MINUTES)
    with _LOCK: _PENDING[token] = {"root": str(root), "entries": entries, "expires": expires}
    return token, entries, expires


def cancel_plan(token):
    with _LOCK: return _PENDING.pop(token, None) is not None


def _append_log(record):
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK, open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def execute_approved_plan(token):
    with _LOCK: plan = _PENDING.pop(token, None)
    if not plan: return "I don't have a pending plan with that token. It may have expired or already been used."
    if datetime.now(timezone.utc) > plan["expires"]: return "That approval expired. Please request a fresh organisation preview."
    root = _validate_root(plan["root"])
    moved, skipped, errors = [], [], []
    for item in plan["entries"]:
        src = Path(item["source"])
        dest_dir = root / item["category"]
        dst = dest_dir / src.name
        try:
            if src.is_symlink() or src.parent != root or not src.exists():
                skipped.append(f"{src.name}: source changed or is no longer a top-level item"); continue
            digest, count, size = _tree_digest(src)
            if digest != item["sha256"] or size != item["size"] or count != item["file_count"]:
                skipped.append(f"{src.name}: contents changed since preview"); continue
            if dest_dir.is_symlink() or (dest_dir.exists() and not dest_dir.is_dir()):
                skipped.append(f"{src.name}: destination category path is unsafe"); continue
            if dst.exists() or dst.is_symlink():
                skipped.append(f"{src.name}: destination already exists ({dst})"); continue
            dest_dir.mkdir(exist_ok=True)
            if dest_dir.is_symlink() or dst.exists():
                skipped.append(f"{src.name}: destination appeared during operation"); continue
            shutil.move(str(src), str(dst))
            check_digest, check_count, check_size = _tree_digest(dst)
            if (check_digest, check_count, check_size) != (item["sha256"], item["file_count"], item["size"]):
                errors.append(f"{src.name}: verification mismatch after move; inspect {dst}")
                continue
            moved.append({"kind": item["kind"], "source": str(src), "destination": str(dst),
                          "sha256": item["sha256"], "file_count": item["file_count"], "size": item["size"]})
        except Exception as exc:
            errors.append(f"{src.name}: {type(exc).__name__}: {exc}")
    record = {"timestamp": datetime.now(timezone.utc).isoformat(), "action": "organise", "moved": moved,
              "skipped": skipped, "errors": errors, "undo_of": None}
    _append_log(record)
    return (f"Organisation complete. Moved: {len(moved)} item(s) (including whole folders); "
            f"skipped: {len(skipped)}; errors: {len(errors)}. You can request 'undo last organisation' to preview a reversal. "
            "Nothing was overwritten or deleted.")


def _read_last_organisation():
    if not LOG_FILE.exists(): return None
    records = []
    with open(LOG_FILE, "r", encoding="utf-8") as f:
        for line in f:
            try: records.append(json.loads(line))
            except json.JSONDecodeError: continue
    undone = {r.get("undo_of") for r in records if r.get("action") == "undo" and r.get("undo_of")}
    for record in reversed(records):
        if (record.get("action") == "organise" and record.get("moved")
                and record.get("timestamp") not in undone
                and all("file_count" in item and "kind" in item and "sha256" in item for item in record.get("moved", []))):
            return record
    return None


def create_undo_plan():
    record = _read_last_organisation()
    if not record:
        return None, [], None
    entries = []
    for item in record["moved"]:
        dest = Path(item["destination"])
        source = Path(item["source"])
        if not dest.exists() or dest.is_symlink():
            continue
        try:
            digest, count, size = _tree_digest(dest)
            if (digest, count, size) != (item["sha256"], item["file_count"], item["size"]):
                continue
            entries.append({"kind": item["kind"], "current": str(dest), "restore": str(source),
                            "sha256": digest, "file_count": count, "size": size})
        except (OSError, ValueError, PermissionError):
            continue
    if not entries: return None, [], None
    token = secrets.token_urlsafe(6)
    expires = datetime.now(timezone.utc) + timedelta(minutes=TTL_MINUTES)
    with _LOCK:
        _PENDING_UNDO[token] = {"entries": entries, "original_timestamp": record["timestamp"], "expires": expires}
    return token, entries, expires


def execute_undo_plan(token):
    with _LOCK: plan = _PENDING_UNDO.pop(token, None)
    if not plan: return "I don't have a pending undo preview with that token. It may have expired or already been used."
    if datetime.now(timezone.utc) > plan["expires"]: return "That undo approval expired. Request a new undo preview."
    restored, skipped, errors = [], [], []
    for item in plan["entries"]:
        current, restore = Path(item["current"]), Path(item["restore"])
        try:
            # Only restore within the same original parent selected by the original operation.
            original_parent = _validate_root(restore.parent)
            current_parent = _validate_root(current.parent)
            if (current.is_symlink() or not current.exists() or restore.parent != original_parent
                    or current.parent.parent != original_parent or current_parent == original_parent):
                skipped.append(f"{current.name}: current item or restore location is unsafe"); continue
            if restore.exists() or restore.is_symlink():
                skipped.append(f"{current.name}: original location is occupied; nothing overwritten"); continue
            digest, count, size = _tree_digest(current)
            if (digest, count, size) != (item["sha256"], item["file_count"], item["size"]):
                skipped.append(f"{current.name}: contents changed since organisation; not restored"); continue
            current_parent = current.parent
            if current_parent.is_symlink() or not current_parent.is_dir():
                skipped.append(f"{current.name}: current parent folder is unavailable or unsafe"); continue
            shutil.move(str(current), str(restore))
            check = _tree_digest(restore)
            if check != (item["sha256"], item["file_count"], item["size"]):
                errors.append(f"{restore.name}: verification mismatch after undo; inspect {restore}")
            else:
                restored.append({"kind": item["kind"], "from": str(current), "to": str(restore)})
        except Exception as exc:
            errors.append(f"{current.name}: {type(exc).__name__}: {exc}")
    fully_restored = len(restored) == len(plan["entries"]) and not skipped and not errors
    record = {"timestamp": datetime.now(timezone.utc).isoformat(), "action": "undo",
              "undo_of": plan["original_timestamp"] if fully_restored else None,
              "restored": restored, "skipped": skipped, "errors": errors}
    _append_log(record)
    return f"Undo complete. Restored: {len(restored)}; skipped: {len(skipped)}; errors: {len(errors)}. No existing files or folders were overwritten."
