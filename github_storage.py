"""Encrypted, content-addressed incremental GitHub storage for CloudShell."""
import base64, hashlib, io, json, os, tarfile, threading, urllib.error, urllib.parse, urllib.request, uuid
from pathlib import Path
from datetime import datetime, timezone
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

API = "https://api.github.com"
PREFIX = os.getenv("GITHUB_STORAGE_REPO_PREFIX", "CloudShell-Private-Backup")
OWNER = os.getenv("GITHUB_STORAGE_OWNER", "sajjad10387")
TOKEN = os.getenv("GITHUB_STORAGE_TOKEN", "")
KEY_TEXT = os.getenv("BACKUP_ENCRYPTION_KEY", "")
WORKSPACE = Path(os.getenv("WORKSPACE_DIR", "/workspace")).resolve()
MAX_REPO_KB = int(os.getenv("GITHUB_STORAGE_MAX_REPO_KB", "450000"))
CHUNK_BYTES = 900 * 1024
_BACKUP_LOCK = threading.Lock()
EXCLUDED_DIRS = {".git", "__pycache__", ".cache", "node_modules", ".venv", "venv", ".ssh", ".aws"}
EXCLUDED_NAMES = {".env", ".env.local", ".env.production", "id_rsa", "id_ed25519"}

class StorageError(RuntimeError): pass

def enabled():
    return bool(TOKEN and KEY_TEXT and OWNER)

def _request(method, path, payload=None):
    if not TOKEN: raise StorageError("GITHUB_STORAGE_TOKEN is not configured")
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(API + path, data=data, method=method, headers={
        "Accept": "application/vnd.github+json", "Authorization": "Bearer " + TOKEN,
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "CloudShell-Backup/2.0",
        **({"Content-Type": "application/json"} if data is not None else {})
    })
    try:
        with urllib.request.urlopen(req, timeout=90) as res:
            raw = res.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:1200]
        raise StorageError(f"GitHub API {exc.code}: {detail}") from exc
    except Exception as exc:
        raise StorageError(f"GitHub API request failed: {exc}") from exc

def _repo_names():
    page, found = 1, []
    while True:
        batch = _request("GET", f"/user/repos?visibility=private&per_page=100&page={page}&sort=created")
        found.extend(x for x in batch if x.get("name", "").startswith(PREFIX) and x.get("owner", {}).get("login", "").lower() == OWNER.lower())
        if len(batch) < 100: break
        page += 1
    def seq(item):
        suffix = item["name"][len(PREFIX):]
        return 0 if not suffix else (int(suffix[1:]) if suffix.startswith("-") and suffix[1:].isdigit() else -1)
    return sorted(found, key=seq)

def _create_repo(name):
    return _request("POST", "/user/repos", {"name": name, "private": True, "auto_init": True, "description": "Encrypted CloudShell incremental backups"})

def _contents(repo, path):
    try: return _request("GET", f"/repos/{OWNER}/{repo}/contents/{urllib.parse.quote(path, safe='/')}")
    except StorageError as exc:
        if "GitHub API 404" in str(exc): return None
        raise

def _put(repo, path, raw, message):
    old = _contents(repo, path)
    payload = {"message": message, "content": base64.b64encode(raw).decode()}
    if old and old.get("sha"): payload["sha"] = old["sha"]
    return _request("PUT", f"/repos/{OWNER}/{repo}/contents/{urllib.parse.quote(path, safe='/')}", payload)


_REMOTE_LOCK_PATH = ".cloudshell-backup-lock-v3.json"
_REMOTE_LOCK_TTL_SECONDS = 600

def _acquire_remote_lock():
    """Acquire a GitHub-backed lock shared by all Render instances."""
    repos = _repo_names()
    repo = repos[0]["name"] if repos else _create_repo(PREFIX)["name"]
    existing = _contents(repo, _REMOTE_LOCK_PATH)
    if existing and existing.get("content"):
        try:
            lock_data = json.loads(base64.b64decode(existing["content"]))
            expires = datetime.fromisoformat(lock_data["expires_at"])
        except Exception:
            expires = datetime.now(timezone.utc)
        if expires > datetime.now(timezone.utc):
            raise StorageError("Another backup is already running on the server. Please wait for it to finish.")
        _request("DELETE", f"/repos/{OWNER}/{repo}/contents/{_REMOTE_LOCK_PATH}", {"message":"Remove expired CloudShell backup lock","sha":existing["sha"]})
    token = uuid.uuid4().hex
    lock_data = {"token":token,"expires_at":(datetime.now(timezone.utc) + __import__("datetime").timedelta(seconds=_REMOTE_LOCK_TTL_SECONDS)).isoformat()}
    payload = {"message":"Acquire CloudShell backup lock","content":base64.b64encode(json.dumps(lock_data).encode()).decode()}
    try:
        _request("PUT", f"/repos/{OWNER}/{repo}/contents/{_REMOTE_LOCK_PATH}", payload)
    except StorageError as exc:
        if "GitHub API 409" in str(exc) or "GitHub API 422" in str(exc):
            raise StorageError("Another backup is already running on the server. Please wait for it to finish.") from exc
        raise
    return {"repo":repo,"token":token}

def _release_remote_lock(lock):
    try:
        item = _contents(lock["repo"], _REMOTE_LOCK_PATH)
        if not item or not item.get("content"): return
        data = json.loads(base64.b64decode(item["content"]))
        if data.get("token") != lock["token"]: return
        _request("DELETE", f"/repos/{OWNER}/{lock['repo']}/contents/{_REMOTE_LOCK_PATH}", {"message":"Release CloudShell backup lock","sha":item["sha"]})
    except Exception as exc:
        print("CloudShell remote backup lock release warning:", str(exc), flush=True)

def _size(repo):
    return int(_request("GET", f"/repos/{OWNER}/{repo}").get("size", 0))

def _choose_repo():
    repos = _repo_names()
    if not repos: return _create_repo(PREFIX)["name"]
    current = repos[-1]["name"]
    if _size(current) >= MAX_REPO_KB:
        suffix = current[len(PREFIX):]
        index = int(suffix[1:]) if suffix.startswith("-") and suffix[1:].isdigit() else 0
        next_name = f"{PREFIX}-{index + 1}"
        existing = next((r for r in repos if r["name"] == next_name), None)
        return existing["name"] if existing else _create_repo(next_name)["name"]
    return current

def _cipher():
    if not KEY_TEXT: raise StorageError("BACKUP_ENCRYPTION_KEY is not configured")
    return AESGCM(hashlib.sha256(KEY_TEXT.encode()).digest())

def _read_manifest():
    candidates = []
    for repo in _repo_names():
        item = _contents(repo["name"], "latest.json")
        if not item or "content" not in item: continue
        try:
            data = json.loads(base64.b64decode(item["content"]))
            data["_manifest_repo"] = repo["name"]
            candidates.append(data)
        except Exception: continue
    if not candidates: return None
    return max(candidates, key=lambda x: x.get("created_at", ""))

def _iter_files():
    if not WORKSPACE.exists(): return
    for path in WORKSPACE.rglob("*"):
        rel = path.relative_to(WORKSPACE)
        if any(part in EXCLUDED_DIRS or part in EXCLUDED_NAMES for part in rel.parts): continue
        if path.is_file() and not path.is_symlink():
            try:
                stat = path.stat()
                yield path, rel.as_posix(), stat
            except OSError: continue


_INCREMENTAL_MANIFEST_PATH = "incremental.json"

def _read_incremental_manifest():
    candidates = []
    for repo in _repo_names():
        item = _contents(repo["name"], _INCREMENTAL_MANIFEST_PATH)
        if not item or "content" not in item: continue
        try:
            data = json.loads(base64.b64decode(item["content"]))
            data["_manifest_repo"] = repo["name"]
            candidates.append(data)
        except Exception: continue
    return max(candidates, key=lambda x: x.get("created_at", "")) if candidates else None

def _legacy_base_index():
    """Hash files inside the existing encrypted v1 archive without uploading them again."""
    manifest = _read_manifest()
    if not manifest or manifest.get("version") == 2:
        return {}, None
    encrypted = bytearray()
    for part in manifest.get("parts", []):
        item = _contents(manifest.get("repo", manifest.get("_manifest_repo", PREFIX)), part)
        if not item or "content" not in item:
            raise StorageError(f"Existing backup part missing: {part}")
        encrypted.extend(base64.b64decode(item["content"]))
    if hashlib.sha256(encrypted).hexdigest() != manifest.get("sha256"):
        raise StorageError("Existing GitHub backup checksum mismatch; refusing to replace or bypass it")
    plain = _cipher().decrypt(bytes(encrypted[:12]), bytes(encrypted[12:]), b"CloudShell-Workspace-v1")
    index = {}
    directories = []
    with tarfile.open(fileobj=io.BytesIO(plain), mode="r:gz") as tar:
        for member in tar.getmembers():
            rel_name = Path(member.name).as_posix()
            while rel_name.startswith("./"): rel_name = rel_name[2:]
            rel_parts = Path(rel_name).parts
            if member.isdir() and rel_name and not any(p in EXCLUDED_DIRS or p in EXCLUDED_NAMES for p in rel_parts):
                directories.append(rel_name.rstrip("/"))
            if not member.isfile(): continue
            rel = Path(member.name).as_posix()
            while rel.startswith("./"): rel = rel[2:]
            parts = Path(rel).parts
            if not rel or any(p in EXCLUDED_DIRS or p in EXCLUDED_NAMES for p in parts): continue
            stream = tar.extractfile(member)
            if stream is None: continue
            raw = stream.read()
            index[rel] = {"sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw),
                          "mode": member.mode & 0o777, "source": "base"}
    return index, manifest.get("created_at"), sorted(set(directories))

def backup(progress=None):
    if not enabled(): return {"enabled": False, "message": "Storage credentials not configured"}
    if not _BACKUP_LOCK.acquire(blocking=False):
        raise StorageError("Another backup is already running. Please wait for it to finish.")
    remote_lock = None
    try:
        remote_lock = _acquire_remote_lock()
        if progress: progress({"percent": 2, "stage": "Comparing existing GitHub backup", "detail": "Checking the existing snapshot before uploading anything"})
        previous = _read_incremental_manifest()
        if previous:
            old_files = previous.get("files", {})
            base_files = previous.get("base_files", [])
            base_created_at = previous.get("base_created_at")
            base_dirs = previous.get("base_directories", [])
        else:
            old_files, base_created_at, base_dirs = _legacy_base_index()
            base_files = sorted(old_files)
            if not old_files:
                raise StorageError("No readable existing backup was found. Refusing a full upload without a verified baseline.")
        current_files, changed = {}, []
        current_dirs = []
        for directory in WORKSPACE.rglob("*"):
            if directory.is_symlink() or not directory.is_dir(): continue
            rel_dir = directory.relative_to(WORKSPACE).as_posix()
            parts = Path(rel_dir).parts
            if any(part in EXCLUDED_DIRS or part in EXCLUDED_NAMES for part in parts): continue
            current_dirs.append(rel_dir)
        current_dirs = sorted(set(current_dirs))
        new_dirs = sorted(set(current_dirs) - set(base_dirs))
        scanned = 0
        for path, rel, stat in _iter_files():
            try: raw = path.read_bytes()
            except (OSError, PermissionError): continue
            digest = hashlib.sha256(raw).hexdigest()
            scanned += 1
            prior = old_files.get(rel)
            if prior and prior.get("sha256") == digest and prior.get("size") == len(raw):
                current_files[rel] = prior
            else:
                changed.append((rel, raw, digest, stat.st_mode & 0o777))
        deleted = sorted(set(base_files) - set(current_files))
        if progress: progress({"percent": 25, "stage": "Comparison completed", "detail": f"{scanned} files checked; {len(changed)} changed/new; {len(new_dirs)} new folders; {len(deleted)} deleted"})
        repo = _choose_repo()
        uploaded_parts = 0
        total_parts = sum(max(1, (len(raw) + CHUNK_BYTES - 1) // CHUNK_BYTES) for _, raw, _, _ in changed)
        done_parts = 0
        for rel, raw, digest, mode in changed:
            nonce = os.urandom(12)
            encrypted = nonce + _cipher().encrypt(nonce, raw, ("CloudShell-File-v2:" + digest).encode())
            part_paths = []
            for offset in range(0, len(encrypted), CHUNK_BYTES):
                part_index = offset // CHUNK_BYTES
                object_path = f"objects/{digest}/part-{part_index:05d}.enc"
                _put(repo, object_path, encrypted[offset:offset + CHUNK_BYTES], f"Store changed CloudShell file {digest[:12]}")
                part_paths.append({"repo": repo, "path": object_path})
                done_parts += 1
                uploaded_parts += 1
                if progress: progress({"percent": 25 + int(60 * done_parts / max(total_parts, 1)), "stage": "Uploading changed files", "detail": f"{done_parts}/{total_parts} encrypted parts uploaded"})
            current_files[rel] = {"sha256": digest, "size": len(raw), "mode": mode, "source": "object", "parts": part_paths}
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        manifest = {"format": "CloudShell-incremental", "created_at": stamp, "base_created_at": base_created_at,
                    "base_files": base_files, "base_directories": sorted(set(base_dirs)), "directories": current_dirs, "files": current_files}
        if progress: progress({"percent": 95, "stage": "Saving change index", "detail": "Recording changed files and deletions; unchanged files remain in the original GitHub snapshot"})
        _put(repo, _INCREMENTAL_MANIFEST_PATH, json.dumps(manifest, separators=(",", ":")).encode(),
             f"Update CloudShell incremental changes {stamp}")
        if progress: progress({"percent": 100, "stage": "Backup completed", "detail": f"{len(changed)} changed/new files uploaded; {len(deleted)} deletions recorded"})
        return {"enabled": True, "repo": repo, "created_at": stamp, "files_scanned": scanned,
                "files_uploaded": len(changed), "files_unchanged": scanned - len(changed),
                "files_deleted": len(deleted), "folders_added": len(new_dirs), "folders_tracked": len(current_dirs), "parts_uploaded": uploaded_parts, "incremental": True}
    finally:
        if remote_lock: _release_remote_lock(remote_lock)
        _BACKUP_LOCK.release()

def _restore_legacy():
    manifests = []
    for repo in _repo_names():
        item = _contents(repo["name"], "latest.json")
        if not item or "content" not in item: continue
        try:
            manifest = json.loads(base64.b64decode(item["content"]))
            if manifest.get("version") == 2: continue
            manifest["repo"] = repo["name"]
            manifests.append(manifest)
        except Exception: continue
    if not manifests: return None
    manifest = max(manifests, key=lambda x: x.get("created_at", ""))
    encrypted = bytearray()
    for path in manifest["parts"]:
        item = _contents(manifest["repo"], path)
        if not item or "content" not in item: raise StorageError(f"Backup part missing: {path}")
        encrypted.extend(base64.b64decode(item["content"]))
    if hashlib.sha256(encrypted).hexdigest() != manifest["sha256"]: raise StorageError("Backup checksum mismatch")
    plain = _cipher().decrypt(bytes(encrypted[:12]), bytes(encrypted[12:]), b"CloudShell-Workspace-v1")
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(plain), mode="r:gz") as tar:
        root = WORKSPACE.resolve()
        for member in tar.getmembers():
            target = (root / member.name).resolve()
            if target != root and root not in target.parents: raise StorageError("Unsafe path in backup archive")
        tar.extractall(root, filter="data")
        count = len(tar.getmembers())
    return {"enabled": True, "restored": True, "legacy": True, "repo": manifest["repo"], "created_at": manifest["created_at"], "files": count}

def restore():
    if not enabled(): return {"enabled": False, "message": "Storage credentials not configured"}
    incremental = _read_incremental_manifest()
    if incremental:
        base_result = _restore_legacy()
        if not base_result or not base_result.get("restored"):
            raise StorageError("Incremental backup requires its original base snapshot, but it could not be restored")
        restored = 0
        for rel_dir in incremental.get("directories", incremental.get("base_directories", [])):
            directory = (WORKSPACE / rel_dir).resolve()
            if directory != WORKSPACE and WORKSPACE not in directory.parents: raise StorageError("Unsafe directory path in incremental manifest")
            directory.mkdir(parents=True, exist_ok=True)
        active = set(incremental.get("files", {}))
        for rel, entry in incremental.get("files", {}).items():
            if entry.get("source") != "object": continue
            target = (WORKSPACE / rel).resolve()
            if target != WORKSPACE and WORKSPACE not in target.parents: raise StorageError("Unsafe path in incremental manifest")
            encrypted = bytearray()
            for part in entry.get("parts", []):
                item = _contents(part["repo"], part["path"])
                if not item or "content" not in item: raise StorageError(f"Backup object missing: {part['path']}")
                encrypted.extend(base64.b64decode(item["content"]))
            digest = entry["sha256"]
            plain = _cipher().decrypt(bytes(encrypted[:12]), bytes(encrypted[12:]), ("CloudShell-File-v2:" + digest).encode())
            if hashlib.sha256(plain).hexdigest() != digest: raise StorageError(f"File checksum mismatch: {rel}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(plain)
            try: target.chmod(int(entry.get("mode", 0o644)))
            except OSError: pass
            restored += 1
        for rel in incremental.get("base_files", []):
            if rel in active: continue
            target = (WORKSPACE / rel).resolve()
            if target != WORKSPACE and WORKSPACE not in target.parents: raise StorageError("Unsafe deletion path in incremental manifest")
            try:
                if target.is_file() or target.is_symlink(): target.unlink()
            except FileNotFoundError: pass
        return {"enabled": True, "restored": True, "incremental": True, "repo": incremental.get("_manifest_repo"),
                "created_at": incremental.get("created_at"), "files": base_result.get("files", 0) + restored}
    manifest = _read_manifest()
    if not manifest:
        legacy = _restore_legacy()
        return legacy or {"enabled": True, "restored": False, "message": "No backup manifest found"}
    if manifest.get("version") != 2:
        legacy = _restore_legacy()
        return legacy or {"enabled": True, "restored": False, "message": "No supported backup manifest found"}
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    restored = 0
    for rel, entry in manifest.get("files", {}).items():
        target = (WORKSPACE / rel).resolve()
        if target != WORKSPACE and WORKSPACE not in target.parents: raise StorageError("Unsafe path in backup manifest")
        encrypted = bytearray()
        for part in entry.get("parts", []):
            item = _contents(part["repo"], part["path"])
            if not item or "content" not in item: raise StorageError(f"Backup object missing: {part['path']}")
            encrypted.extend(base64.b64decode(item["content"]))
        digest = entry["sha256"]
        plain = _cipher().decrypt(bytes(encrypted[:12]), bytes(encrypted[12:]), ("CloudShell-File-v2:" + digest).encode())
        if hashlib.sha256(plain).hexdigest() != digest: raise StorageError(f"File checksum mismatch: {rel}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(plain)
        try: target.chmod(int(entry.get("mode", 0o644)))
        except OSError: pass
        restored += 1
    return {"enabled": True, "restored": True, "incremental": True, "repo": manifest.get("_manifest_repo"), "created_at": manifest.get("created_at"), "files": restored}

def status():
    if not enabled(): return {"enabled": False, "configured_token": bool(TOKEN), "configured_encryption_key": bool(KEY_TEXT), "owner": OWNER}
    repos = _repo_names()
    manifest = _read_manifest()
    return {"enabled": True, "owner": OWNER, "repositories": [{"name": r["name"], "size_kb": r.get("size", 0)} for r in repos], "max_repo_kb": MAX_REPO_KB, "backup_version": "incremental-over-legacy" if _read_incremental_manifest() else (manifest.get("version") if manifest else None), "tracked_files": len(_read_incremental_manifest().get("files", {})) if _read_incremental_manifest() else (len(manifest.get("files", {})) if manifest and manifest.get("version") == 2 else None)}
