"""Encrypted, rotating GitHub snapshot storage for CloudShell workspace."""
import base64, hashlib, io, json, os, tarfile, time, threading, urllib.error, urllib.parse, urllib.request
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
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "CloudShell-Backup/1.0",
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
        found.extend(x for x in batch if x.get("name", "").startswith(PREFIX) and x.get("owner", {}).get("login","").lower() == OWNER.lower())
        if len(batch) < 100: break
        page += 1
    def seq(item):
        name = item["name"]
        suffix = name[len(PREFIX):]
        return 0 if not suffix else (int(suffix[1:]) if suffix.startswith("-") and suffix[1:].isdigit() else -1)
    return sorted(found, key=seq)

def _create_repo(name):
    return _request("POST", "/user/repos", {"name": name, "private": True, "auto_init": True, "description": "Encrypted CloudShell runtime snapshots"})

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

def _size(repo):
    info = _request("GET", f"/repos/{OWNER}/{repo}")
    return int(info.get("size", 0))

def _choose_repo():
    repos = _repo_names()
    if not repos:
        return _create_repo(PREFIX)["name"]
    current = repos[-1]["name"]
    if _size(current) >= MAX_REPO_KB:
        suffix = current[len(PREFIX):]
        current_index = int(suffix[1:]) if suffix.startswith("-") and suffix[1:].isdigit() else 0
        next_name = f"{PREFIX}-{current_index + 1}"
        existing = next((r for r in repos if r["name"] == next_name), None)
        return existing["name"] if existing else _create_repo(next_name)["name"]
    return current

def _cipher():
    if not KEY_TEXT: raise StorageError("BACKUP_ENCRYPTION_KEY is not configured")
    return AESGCM(hashlib.sha256(KEY_TEXT.encode()).digest())

def _archive(progress=None):
    stream = io.BytesIO()
    files = []
    if WORKSPACE.exists():
        for path in WORKSPACE.rglob("*"):
            rel = path.relative_to(WORKSPACE)
            if any(part in EXCLUDED_DIRS or part in EXCLUDED_NAMES for part in rel.parts): continue
            if path.is_file() and not path.is_symlink(): files.append((path, rel))
    total = max(len(files), 1)
    with tarfile.open(fileobj=stream, mode="w:gz") as tar:
        for index, (path, rel) in enumerate(files, 1):
            try: tar.add(path, arcname=str(rel), recursive=False)
            except (OSError, PermissionError): pass
            if progress and (index == total or index % 5 == 0):
                progress({"percent": 5 + int(25 * index / total), "stage": "Preparing workspace archive", "detail": f"{index}/{len(files)} files processed"})
    return stream.getvalue()

def backup(progress=None):
    if not enabled(): return {"enabled": False, "message": "Storage credentials not configured"}
    if not _BACKUP_LOCK.acquire(blocking=False):
        raise StorageError("Another backup is already running. Please wait for it to finish.")
    try:
        if progress: progress({"percent": 2, "stage": "Starting backup", "detail": "Preparing secure snapshot"})
        raw = _archive(progress)
        if progress: progress({"percent": 35, "stage": "Encrypting backup", "detail": "Securing workspace archive"})
        nonce = os.urandom(12)
        encrypted = nonce + _cipher().encrypt(nonce, raw, b"CloudShell-Workspace-v1")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        if progress: progress({"percent": 40, "stage": "Connecting to GitHub", "detail": "Selecting private backup repository"})
        repo = _choose_repo()
        parts = []
        total_parts = max(1, (len(encrypted) + CHUNK_BYTES - 1) // CHUNK_BYTES)
        for offset in range(0, len(encrypted), CHUNK_BYTES):
            index = offset // CHUNK_BYTES
            path = f"snapshots/{stamp}/part-{index:05d}.enc"
            _put(repo, path, encrypted[offset:offset+CHUNK_BYTES], f"CloudShell encrypted backup {stamp}")
            parts.append(path)
            if progress: progress({"percent": 40 + int(50 * len(parts) / total_parts), "stage": "Uploading encrypted backup", "detail": f"{len(parts)}/{total_parts} parts uploaded"})
        if progress: progress({"percent": 95, "stage": "Finalizing backup", "detail": "Writing latest backup manifest"})
        manifest = {"version":1,"created_at":stamp,"repo":repo,"parts":parts,"bytes":len(encrypted),"sha256":hashlib.sha256(encrypted).hexdigest()}
        _put(repo, "latest.json", json.dumps(manifest, separators=(",",":")).encode(), f"Update CloudShell backup manifest {stamp}")
        result = {"enabled":True,"repo":repo,"created_at":stamp,"bytes":len(encrypted),"parts":len(parts)}
        if progress: progress({"percent":100,"stage":"Backup completed","detail":"Encrypted snapshot saved successfully"})
        return result
    finally:
        _BACKUP_LOCK.release()

def restore():
    if not enabled(): return {"enabled":False,"message":"Storage credentials not configured"}
    manifests = []
    for repo in _repo_names():
        item = _contents(repo["name"], "latest.json")
        if not item or "content" not in item: continue
        try:
            manifest = json.loads(base64.b64decode(item["content"]))
            manifest["repo"] = repo["name"]
            manifests.append(manifest)
        except Exception: continue
    if not manifests: return {"enabled":True,"restored":False,"message":"No backup manifest found"}
    manifest = max(manifests, key=lambda x:x.get("created_at",""))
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
    return {"enabled":True,"restored":True,"repo":manifest["repo"],"created_at":manifest["created_at"],"files":len(tar.getmembers())}

def status():
    if not enabled(): return {"enabled":False,"configured_token":bool(TOKEN),"configured_encryption_key":bool(KEY_TEXT),"owner":OWNER}
    repos = _repo_names()
    return {"enabled":True,"owner":OWNER,"repositories":[{"name":r["name"],"size_kb":r.get("size",0)} for r in repos],"max_repo_kb":MAX_REPO_KB}
