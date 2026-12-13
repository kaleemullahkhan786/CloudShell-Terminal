import asyncio
import os
import pty
import select
import signal
import shutil
import struct
import subprocess
import termios
import fcntl
import uuid
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, UploadFile, File, Header, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

APP_TOKEN = os.environ.get("TERMINAL_TOKEN", "")
WORKSPACE = Path(os.environ.get("WORKSPACE_DIR", "/workspace")).resolve()
WORKSPACE.mkdir(parents=True, exist_ok=True)
MAX_UPLOAD = 50 * 1024 * 1024
app = FastAPI(title="CloudShell Terminal")
app.mount("/static", StaticFiles(directory="static"), name="static")
sessions = {}


def authorized(token: str | None):
    if not APP_TOKEN or not token or token != APP_TOKEN:
        raise HTTPException(status_code=401, detail="Unauthorized")


def start_session():
    sid = str(uuid.uuid4())
    master, slave = pty.openpty()
    env = os.environ.copy()
    env.update({"TERM": "xterm-256color", "HOME": str(WORKSPACE), "PS1": "\\[\\e[32m\\]cloudshell> \\[$(tput sgr0)\\]", "fish_greeting": ""})
    shell = shutil.which("fish") or "/bin/bash"
    shell_args = [shell, "-i"] if shell.endswith("/fish") else [shell, "--noprofile", "--norc", "-i"]
    proc = subprocess.Popen(
        shell_args,
        stdin=slave, stdout=slave, stderr=slave,
        cwd=WORKSPACE, env=env, close_fds=True,
        start_new_session=True,
        preexec_fn=lambda: fcntl.ioctl(slave, termios.TIOCSCTTY, 0),
    )
    os.close(slave)
    os.set_blocking(master, False)
    sessions[sid] = {"master": master, "proc": proc, "output": "", "socket": None, "pump": None}
    return sid


async def pump_session(sid: str):
    session = sessions[sid]
    master, proc = session["master"], session["proc"]
    while proc.poll() is None:
        try:
            ready, _, _ = select.select([master], [], [], 0.15)
            if ready:
                chunk = os.read(master, 8192).decode(errors="replace")
                if chunk:
                    session["output"] = (session["output"] + chunk)[-120000:]
                    ws = session.get("socket")
                    if ws is not None:
                        try:
                            await ws.send_text(chunk)
                        except Exception:
                            session["socket"] = None
        except (OSError, ValueError):
            break
        await asyncio.sleep(0)
    ws = session.get("socket")
    if ws is not None:
        try:
            await ws.send_text("\r\n\x1b[33m[Shell process exited]\x1b[0m\r\n")
        except Exception:
            pass
        session["socket"] = None


@app.on_event("shutdown")
async def shutdown_sessions():
    for session in sessions.values():
        try:
            if session["proc"].poll() is None:
                session["proc"].terminate()
            os.close(session["master"])
        except OSError:
            pass


@app.get("/health")
def health():
    return {"status": "ok", "service": "CloudShell Terminal"}


@app.get("/", response_class=HTMLResponse)
def home():
    return Path("static/index.html").read_text()


@app.websocket("/ws/{session_id}")
async def terminal_socket(ws: WebSocket, session_id: str):
    offered = ws.scope.get("subprotocols", [])
    supplied = offered[1] if len(offered) > 1 else ""
    await ws.accept(subprotocol="cloudshell")
    if not APP_TOKEN or supplied != APP_TOKEN:
        await ws.close(code=4401, reason="Invalid access token")
        return
    if session_id not in sessions:
        await ws.close(code=4404, reason="Session expired")
        return
    session = sessions[session_id]
    old = session.get("socket")
    if old is not None:
        try:
            await old.close(code=4001)
        except Exception:
            pass
    session["socket"] = ws
    await ws.send_text("\r\n\x1b[36mReconnected. Cloud process remained on the server.\x1b[0m\r\n")
    if session["output"]:
        await ws.send_text(session["output"][-120000:])
    if session["pump"] is None or session["pump"].done():
        session["pump"] = asyncio.create_task(pump_session(session_id))
    try:
        while True:
            message = await ws.receive_text()
            if message == "__PING__":
                await ws.send_text("__PONG__")
                continue
            if message.startswith("__RESIZE__:"):
                try:
                    cols, rows = map(int, message.split(":", 1)[1].split(","))
                    fcntl.ioctl(session["master"], termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
                except Exception:
                    pass
            else:
                os.write(session["master"], message.encode())
    except (WebSocketDisconnect, OSError):
        pass
    finally:
        if session.get("socket") is ws:
            session["socket"] = None


@app.get("/api/sessions")
def list_sessions(x_terminal_token: str | None = Header(default=None)):
    authorized(x_terminal_token)
    return [{"id": sid, "running": s["proc"].poll() is None} for sid, s in sessions.items()]


@app.post("/api/sessions")
async def new_session(x_terminal_token: str | None = Header(default=None)):
    authorized(x_terminal_token)
    sid = start_session()
    sessions[sid]["pump"] = asyncio.create_task(pump_session(sid))
    return {"id": sid}


@app.get("/api/processes")
def list_processes(x_terminal_token: str | None = Header(default=None)):
    authorized(x_terminal_token)
    result = subprocess.run(["ps", "-eo", "pid,etimes,stat,args", "--no-headers"], capture_output=True, text=True)
    rows = []
    for line in result.stdout.splitlines():
        parts = line.strip().split(None, 3)
        if len(parts) == 4:
            try:
                rows.append({"pid": int(parts[0]), "seconds": int(parts[1]), "state": parts[2], "command": parts[3][:240]})
            except ValueError:
                continue
    return rows


@app.post("/api/processes/{pid}/stop")
def stop_process(pid: int, x_terminal_token: str | None = Header(default=None)):
    authorized(x_terminal_token)
    if pid <= 1 or pid == os.getpid():
        raise HTTPException(400, "That process cannot be stopped")
    try:
        os.kill(pid, signal.SIGTERM)
        return {"stopped": pid}
    except ProcessLookupError:
        raise HTTPException(404, "Process not found")
    except PermissionError:
        raise HTTPException(403, "Permission denied")


@app.post("/api/upload")
async def upload(file: UploadFile = File(...), x_terminal_token: str | None = Header(default=None)):
    authorized(x_terminal_token)
    name = Path(file.filename or "upload.bin").name
    if not name or name in {".", ".."}:
        raise HTTPException(400, "Invalid filename")
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "Maximum upload size is 50 MB")
    dest = (WORKSPACE / name).resolve()
    if WORKSPACE not in dest.parents:
        raise HTTPException(400, "Invalid filename")
    dest.write_bytes(data)
    return {"uploaded": name, "size": len(data)}


@app.get("/api/download/{filename}")
def download(filename: str, x_terminal_token: str | None = Header(default=None)):
    authorized(x_terminal_token)
    name = Path(filename).name
    dest = (WORKSPACE / name).resolve()
    if WORKSPACE not in dest.parents or not dest.is_file():
        raise HTTPException(404, "File not found")
    return FileResponse(dest, filename=name)
