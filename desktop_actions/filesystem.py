"""Read-only filesystem inspection and conservative organisation planning."""
from pathlib import Path
from collections import defaultdict, Counter
import hashlib
import os

SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", "AppData", "$Recycle.Bin"}
MAX_WALK_FILES = 10000


def _safe_root(root):
    raw = Path(root).expanduser()
    if raw.is_symlink():
        raise ValueError("Symbolic-link roots are not supported.")
    p = raw.resolve(strict=True)
    if not p.is_dir():
        raise NotADirectoryError(str(p))
    return p


def _walk(root, max_files=MAX_WALK_FILES):
    root = _safe_root(root)
    seen = 0
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if d.casefold() not in SKIP_DIRS
                   and not (Path(current) / d).is_symlink()]
        for filename in files:
            p = Path(current) / filename
            try:
                if p.is_symlink() or not p.is_file():
                    continue
                seen += 1
                if seen > max_files:
                    return
                yield p
            except OSError:
                continue


def search_files(directory, name=None, extension=None, modified_after=None,
                 modified_before=None, min_size=None, max_size=None,
                 recursive=True, sort_by="modified", limit=20):
    root = _safe_root(directory)
    ext = ("." + extension.lstrip(".")).casefold() if extension else None
    found = []
    iterator = _walk(root) if recursive else (p for p in root.iterdir() if p.is_file() and not p.is_symlink())
    for path in iterator:
        try:
            stat = path.stat()
            if name and name.casefold() not in path.name.casefold(): continue
            if ext and path.suffix.casefold() != ext: continue
            if min_size is not None and stat.st_size < min_size: continue
            if max_size is not None and stat.st_size > max_size: continue
            if modified_after is not None and stat.st_mtime < modified_after: continue
            if modified_before is not None and stat.st_mtime > modified_before: continue
            found.append({"name": path.name, "path": str(path), "size": stat.st_size, "modified": stat.st_mtime})
        except OSError:
            continue
    key = "name" if sort_by == "name" else "size" if sort_by == "size" else "modified"
    return sorted(found, key=lambda x: x[key], reverse=(key == "modified"))[:max(1, min(limit, 100))]


def search_folders(directory, query="", limit=20):
    root = _safe_root(directory)
    matches = []
    visited = 0
    for current, dirs, _ in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if d.casefold() not in SKIP_DIRS and not (Path(current) / d).is_symlink()]
        visited += len(dirs)
        if visited > MAX_WALK_FILES: break
        for name in dirs:
            if not query or query.casefold() in name.casefold():
                matches.append(str(Path(current) / name))
                if len(matches) >= min(limit, 100): return matches
    return matches


def summarize_path(path):
    p = Path(path).expanduser().resolve()
    if not p.exists(): return f"I couldn't find {p}."
    if p.is_symlink(): return "I won't inspect a symbolic link."
    if p.is_file():
        stat = p.stat()
        details = [f"File: {p.name}", f"Location: {p.parent}", f"Type: {p.suffix or 'no extension'}", f"Size: {stat.st_size:,} bytes"]
        if p.suffix.casefold() in {".txt", ".md", ".csv", ".log"} and stat.st_size <= 200_000:
            try: details.append("Text preview: " + " ".join(p.read_text(encoding="utf-8", errors="replace").split())[:900])
            except OSError: pass
        return "\n".join(details)
    if not p.is_dir(): return f"{p} is not a regular file or folder."
    counts, total, sample = defaultdict(int), 0, []
    for item in _walk(p):
        try:
            counts[item.suffix.casefold() or "[no extension]"] += 1
            total += item.stat().st_size
            if len(sample) < 12: sample.append(item.name)
        except OSError: continue
    types = ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())) or "No files"
    return f"Folder: {p}\nFiles: {sum(counts.values())}\nTotal size: {total:,} bytes\nFile types: {types}\nExamples: {', '.join(sample) if sample else 'None'}"


def _sha256(path, chunk_size=1024*1024):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(chunk_size), b""): digest.update(chunk)
    return digest.hexdigest()


def find_duplicates(directory):
    by_size = defaultdict(list)
    for path in _walk(directory):
        try: by_size[path.stat().st_size].append(path)
        except OSError: continue
    groups = []
    for paths in by_size.values():
        if len(paths) < 2: continue
        by_hash = defaultdict(list)
        for path in paths:
            try: by_hash[_sha256(path)].append(str(path))
            except OSError: continue
        groups.extend(group for group in by_hash.values() if len(group) > 1)
    return groups


CATEGORY_BY_EXTENSION = {
    **{e: "Documents" for e in (".pdf", ".doc", ".docx", ".txt", ".rtf", ".odt", ".xls", ".xlsx", ".ppt", ".pptx", ".csv", ".md")},
    **{e: "Images" for e in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".svg")},
    **{e: "Audio" for e in (".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg")},
    **{e: "Video" for e in (".mp4", ".mov", ".mkv", ".avi", ".webm")},
    **{e: "Archives" for e in (".zip", ".7z", ".rar", ".tar", ".gz")},
    **{e: "Code" for e in (".py", ".ahk", ".js", ".ts", ".html", ".css", ".json", ".sql", ".java", ".cpp", ".h")},
}
CATEGORIES = {"Documents", "Images", "Audio", "Video", "Archives", "Code", "Other", "Mixed"}


def _folder_profile(folder):
    """Summarise a folder without following links; cap inspection for responsiveness."""
    counts = Counter()
    total_bytes = 0
    file_count = 0
    for file_path in _walk(folder, max_files=2000):
        try:
            counts[CATEGORY_BY_EXTENSION.get(file_path.suffix.casefold(), "Other")] += 1
            total_bytes += file_path.stat().st_size
            file_count += 1
        except OSError:
            continue
    name = folder.name.casefold().replace("_", " ").replace("-", " ")
    name_rules = {
        "Documents": ("document", "school", "homework", "notes", "paper", "report"),
        "Images": ("image", "photo", "picture", "screenshot", "wallpaper"),
        "Audio": ("audio", "music", "sound", "podcast"),
        "Video": ("video", "movie", "clip", "recording"),
        "Archives": ("archive", "backup", "compressed"),
        "Code": ("code", "source", "program", "development"),
    }
    for category, keywords in name_rules.items():
        if any(word in name for word in keywords):
            return category, file_count, total_bytes, counts
    if not counts:
        return "Mixed", file_count, total_bytes, counts
    category, number = counts.most_common(1)[0]
    # Only auto-suggest a content category when it clearly dominates.
    if number / sum(counts.values()) >= 0.70 and category != "Other":
        return category, file_count, total_bytes, counts
    return "Mixed", file_count, total_bytes, counts


def plan_organization(directory):
    """Preview immediate files and folders. Folder moves are whole-folder moves."""
    root = _safe_root(directory)
    plan = []
    for path in sorted(root.iterdir(), key=lambda p: p.name.casefold()):
        if path.is_symlink():
            continue
        if path.is_file():
            category = CATEGORY_BY_EXTENSION.get(path.suffix.casefold(), "Other")
            plan.append({"kind": "file", "source": str(path), "category": category,
                         "size": path.stat().st_size, "file_count": 1})
        elif path.is_dir() and path.name.casefold() not in {c.casefold() for c in CATEGORIES}:
            category, count, size, _ = _folder_profile(path)
            plan.append({"kind": "folder", "source": str(path), "category": category,
                         "size": size, "file_count": count})
    return plan
