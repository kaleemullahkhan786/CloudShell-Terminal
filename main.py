import asyncio, os, pty, select, signal, struct, subprocess, termios, fcntl, uuid
from pathlib import Path
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, UploadFile, File, Header, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
import github_storage

APP_TOKEN=os.environ.get("TERMINAL_TOKEN","")
WORKSPACE=Path(os.environ.get("WORKSPACE_DIR","/workspace")).resolve()
WORKSPACE.mkdir(parents=True,exist_ok=True)
MAX_UPLOAD=50*1024*1024
TMUX="/usr/bin/tmux"
app=FastAPI(title="CloudShell Terminal")
app.mount("/static",StaticFiles(directory="static"),name="static")
active_clients={}
backup_task=None
initial_backup_task=None
backup_jobs={}

async def periodic_backup():
    while True:
        await asyncio.sleep(300)
        try:
            result=await asyncio.to_thread(github_storage.backup)
            if result.get('enabled'): print('CloudShell backup completed:',result,flush=True)
        except Exception as exc: print('CloudShell backup failed:',str(exc),flush=True)

async def initial_backup():
    try:
        result=await asyncio.to_thread(github_storage.backup)
        print('CloudShell initial backup result:',result,flush=True)
    except Exception as exc:
        print('CloudShell initial backup FAILED:',str(exc),flush=True)

def authorized(token):
    if not APP_TOKEN or not token or token!=APP_TOKEN: raise HTTPException(401,"Unauthorized")

def tmux(*args,check=True):
    return subprocess.run([TMUX,*args],capture_output=True,text=True,check=check)

def ensure_tmux():
    if not Path(TMUX).exists(): raise RuntimeError("tmux is not installed")
    tmux("start-server",check=False)
    tmux("set-option","-g","history-limit","20000",check=False)
    tmux("set-option","-g","status","off",check=False)

def exists(sid):
    if not sid or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-_" for c in sid): return False
    return tmux("has-session","-t","cs-"+sid,check=False).returncode==0

def start_session():
    ensure_tmux()
    sid=uuid.uuid4().hex[:8]
    shell="/usr/bin/fish" if Path("/usr/bin/fish").exists() else "/bin/bash"
    tmux("new-session","-d","-s","cs-"+sid,"-c",str(WORKSPACE),shell,"-i")
    return sid

def attach(sid):
    master,slave=pty.openpty()
    env=os.environ.copy()
    env.update({"TERM":"xterm-256color","COLORTERM":"truecolor","fish_greeting":""})
    proc=subprocess.Popen([TMUX,"attach-session","-t","cs-"+sid],stdin=slave,stdout=slave,stderr=slave,cwd=WORKSPACE,env=env,close_fds=True,start_new_session=True,preexec_fn=lambda: fcntl.ioctl(slave,termios.TIOCSCTTY,0))
    os.close(slave)
    os.set_blocking(master,False)
    return master,proc

async def stream(master,proc,ws):
    while proc.poll() is None:
        try:
            ready,_,_=select.select([master],[],[],0.15)
            if ready:
                data=os.read(master,8192)
                if data: await ws.send_text(data.decode(errors="replace"))
        except (OSError,ValueError,WebSocketDisconnect): break
        await asyncio.sleep(0)

def detach(master,proc):
    try:
        if proc.poll() is None:
            proc.terminate()
            try: proc.wait(timeout=1)
            except subprocess.TimeoutExpired: proc.kill()
    except Exception: pass
    try: os.close(master)
    except OSError: pass

@app.on_event("startup")
async def startup():
    global backup_task,initial_backup_task,command_task
    try:
        restored=await asyncio.to_thread(github_storage.restore)
        print('CloudShell storage startup:',restored,flush=True)
    except Exception as exc:
        print('CloudShell restore warning:',str(exc),flush=True)
    ensure_tmux()
    # Do not block application readiness on a potentially large baseline backup.
    initial_backup_task=asyncio.create_task(initial_backup())
    backup_task=asyncio.create_task(periodic_backup())
    command_task=asyncio.create_task(command_bridge_loop())

@app.on_event("shutdown")
async def shutdown():
    global backup_task,initial_backup_task,command_task
    if backup_task:
        backup_task.cancel()
    if initial_backup_task:
        initial_backup_task.cancel()
    if command_task:
        command_task.cancel()
    try:
        await asyncio.to_thread(github_storage.backup)
    except Exception as exc: print('CloudShell shutdown backup warning:',str(exc),flush=True)
    for master,proc in list(active_clients.values()): detach(master,proc)

@app.get("/health")
def health(): return {"status":"ok","service":"CloudShell Terminal"}

@app.get("/api/storage/status")
def storage_status(x_terminal_token:str|None=Header(default=None)):
    authorized(x_terminal_token)
    try: return github_storage.status()
    except Exception as exc: raise HTTPException(503,"Storage status unavailable: "+str(exc))

async def run_manual_backup(job_id):
    def report(state):
        backup_jobs[job_id].update(state)
    try:
        result = await asyncio.to_thread(github_storage.backup, report)
        backup_jobs[job_id].update({"status":"completed","percent":100,"stage":"Backup completed","detail":"Backup Completed Successfully!","result":result})
    except Exception as exc:
        backup_jobs[job_id].update({"status":"failed","stage":"Backup failed","error":str(exc)})

@app.post("/api/storage/backup")
async def storage_backup(x_terminal_token:str|None=Header(default=None)):
    authorized(x_terminal_token)
    job_id=uuid.uuid4().hex
    backup_jobs[job_id]={"status":"running","percent":0,"stage":"Queued","detail":"Waiting to start"}
    asyncio.create_task(run_manual_backup(job_id))
    return {"job_id":job_id,"status":"running"}

@app.get("/api/storage/backup/{job_id}")
def storage_backup_progress(job_id:str,x_terminal_token:str|None=Header(default=None)):
    authorized(x_terminal_token)
    job=backup_jobs.get(job_id)
    if not job: raise HTTPException(404,"Backup job not found")
    return job

@app.get("/",response_class=HTMLResponse)
def home(): return Path("static/index.html").read_text()

@app.websocket("/ws/{session_id}")
async def terminal_socket(ws:WebSocket,session_id:str):
    offered=ws.scope.get("subprotocols",[])
    supplied=offered[1] if len(offered)>1 else ""
    await ws.accept(subprotocol="cloudshell")
    if not APP_TOKEN or supplied!=APP_TOKEN:
        await ws.close(code=4401,reason="Invalid access token"); return
    if not exists(session_id):
        await ws.close(code=4404,reason="Session expired"); return
    try: master,proc=attach(session_id)
    except Exception:
        await ws.close(code=1011,reason="Could not attach tmux session"); return
    key=str(uuid.uuid4())
    active_clients[key]=(master,proc)
    streamer=asyncio.create_task(stream(master,proc,ws))
    try:
        while True:
            msg=await ws.receive()
            if msg.get("type")=="websocket.disconnect": break
            if msg.get("bytes") is not None:
                data=msg["bytes"]
                if data==b"__PING__": await ws.send_bytes(b"__PONG__")
                else: os.write(master,data)
                continue
            data=msg.get("text","")
            if data=="__PING__": await ws.send_text("__PONG__")
            elif data.startswith("__RESIZE__:"):
                try:
                    cols,rows=map(int,data.split(":",1)[1].split(","))
                    fcntl.ioctl(master,termios.TIOCSWINSZ,struct.pack("HHHH",rows,cols,0,0))
                except Exception: pass
            else: os.write(master,data.encode())
    except (WebSocketDisconnect,OSError): pass
    finally:
        streamer.cancel()
        detach(master,proc)
        active_clients.pop(key,None)

@app.get("/api/sessions")
def list_sessions(x_terminal_token:str|None=Header(default=None)):
    authorized(x_terminal_token); ensure_tmux()
    result=tmux("list-sessions","-F","#{session_name}",check=False)
    return [{"id":n[3:],"running":True} for n in result.stdout.splitlines() if n.startswith("cs-")]

@app.post("/api/sessions")
async def new_session(x_terminal_token:str|None=Header(default=None)):
    authorized(x_terminal_token)
    try: sid=start_session()
    except Exception as exc: raise HTTPException(500,"Could not create tmux session: "+str(exc))
    return {"id":sid}

@app.get("/api/processes")
def list_processes(x_terminal_token:str|None=Header(default=None)):
    authorized(x_terminal_token)
    result=subprocess.run(["ps","-eo","pid,etimes,stat,args","--no-headers"],capture_output=True,text=True)
    rows=[]
    for line in result.stdout.splitlines():
        parts=line.strip().split(None,3)
        if len(parts)==4:
            try: rows.append({"pid":int(parts[0]),"seconds":int(parts[1]),"state":parts[2],"command":parts[3][:240]})
            except ValueError: pass
    return rows

@app.post("/api/processes/{pid}/stop")
def stop_process(pid:int,x_terminal_token:str|None=Header(default=None)):
    authorized(x_terminal_token)
    if pid<=1 or pid==os.getpid(): raise HTTPException(400,"That process cannot be stopped")
    try: os.kill(pid,signal.SIGTERM); return {"stopped":pid}
    except ProcessLookupError: raise HTTPException(404,"Process not found")
    except PermissionError: raise HTTPException(403,"Permission denied")

@app.post("/api/upload")
async def upload(file:UploadFile=File(...),x_terminal_token:str|None=Header(default=None)):
    authorized(x_terminal_token)
    name=Path(file.filename or "upload.bin").name
    if not name or name in {".",".."}: raise HTTPException(400,"Invalid filename")
    data=await file.read(MAX_UPLOAD+1)
    if len(data)>MAX_UPLOAD: raise HTTPException(413,"Maximum upload size is 50 MB")
    dest=(WORKSPACE/name).resolve()
    if WORKSPACE not in dest.parents: raise HTTPException(400,"Invalid filename")
    dest.write_bytes(data)
    return {"uploaded":name,"size":len(data)}

@app.get("/api/download/{filename}")
def download(filename:str,x_terminal_token:str|None=Header(default=None)):
    authorized(x_terminal_token)
    name=Path(filename).name
    dest=(WORKSPACE/name).resolve()
    if WORKSPACE not in dest.parents or not dest.is_file(): raise HTTPException(404,"File not found")
    return FileResponse(dest,filename=name)


# GitHub-backed command bridge. Commands are submitted as issues in a private
# repository by the connected GitHub account and executed as the Render
# container's unprivileged "terminal" user.
import json, re, urllib.parse, urllib.request, urllib.error

COMMAND_TOKEN = os.environ.get("GITHUB_COMMAND_TOKEN", "")
COMMAND_REPO = os.environ.get("GITHUB_COMMAND_REPO", "")
COMMAND_POLL_SECONDS = max(5, int(os.environ.get("GITHUB_COMMAND_POLL_SECONDS", "10")))
COMMAND_TITLE_PREFIX = "[CloudShell Command] "
COMMAND_TIMEOUT_SECONDS = 300
COMMAND_ALLOWED_USER = os.environ.get("GITHUB_COMMAND_ALLOWED_USER", "kaleemullahkhan786").strip().lower()
command_task = None
command_inflight = set()

def _command_github_request(method, path, payload=None):
    if not COMMAND_TOKEN or not COMMAND_REPO:
        raise RuntimeError("GitHub command bridge is not configured")
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        "https://api.github.com" + path,
        data=data,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + COMMAND_TOKEN,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "CloudShell-Command-Bridge/1.0",
            **({"Content-Type": "application/json"} if data is not None else {}),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as response:
            raw = response.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:500]
        raise RuntimeError(f"GitHub command API {exc.code}: {detail}") from exc

def _command_issue_body(body):
    match = re.search(r"```(?:bash|sh)\s*\n([\s\S]*?)\n```", body or "")
    if not match:
        return None
    command = match.group(1).strip()
    return command if command else None

def _command_comment(number, body):
    _command_github_request(
        "POST",
        f"/repos/{COMMAND_REPO}/issues/{number}/comments",
        {"body": body},
    )

def _process_command_issue(issue):
    number = int(issue["number"])
    author = ((issue.get("user") or {}).get("login") or "").strip().lower()
    if not COMMAND_ALLOWED_USER or author != COMMAND_ALLOWED_USER:
        _command_comment(number, "<!-- CLOUDSHELL:DONE -->\\nRejected: command issue author is not authorized.")
        _command_github_request("PATCH", f"/repos/{COMMAND_REPO}/issues/{number}", {"state": "closed"})
        return
    if number in command_inflight:
        return
    command_inflight.add(number)
    try:
        comments = _command_github_request(
            "GET", f"/repos/{COMMAND_REPO}/issues/{number}/comments?per_page=100"
        )
        comment_text = "\n".join(c.get("body", "") for c in comments)
        if "<!-- CLOUDSHELL:RUNNING -->" in comment_text or "<!-- CLOUDSHELL:DONE -->" in comment_text:
            return
        command = _command_issue_body(issue.get("body", ""))
        if not command:
            _command_comment(number, "<!-- CLOUDSHELL:DONE -->\nRejected: add the command in a fenced `sh` code block.")
            _command_github_request("PATCH", f"/repos/{COMMAND_REPO}/issues/{number}", {"state": "closed"})
            return
        # Write the durable claim before executing, so a Render restart cannot
        # silently execute the same command twice.
        _command_comment(number, "<!-- CLOUDSHELL:RUNNING -->\nCloudShell accepted this command and started execution.")
        try:
            result = subprocess.run(
                ["/bin/bash", "-lc", command],
                cwd=str(WORKSPACE),
                capture_output=True,
                text=True,
                timeout=COMMAND_TIMEOUT_SECONDS,
                env=os.environ.copy(),
            )
            output = (result.stdout or "") + (("\n[stderr]\n" + result.stderr) if result.stderr else "")
            status = f"Exit code: {result.returncode}"
        except subprocess.TimeoutExpired as exc:
            stdout = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            stderr = exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            output = stdout + (("\n[stderr]\n" + stderr) if stderr else "")
            status = f"Timed out after {COMMAND_TIMEOUT_SECONDS} seconds"
        except Exception as exc:
            output, status = "", "Execution error: " + str(exc)
        output = output[-45000:] if output else "(no output)"
        safe_output = output.replace("```", "` ``")
        _command_comment(number, "<!-- CLOUDSHELL:DONE -->\n**" + status + "**\n\n```text\n" + safe_output + "\n```")
        _command_github_request("PATCH", f"/repos/{COMMAND_REPO}/issues/{number}", {"state": "closed"})
        print(f"CloudShell command issue #{number} finished: {status}", flush=True)
    except Exception as exc:
        print(f"CloudShell command bridge issue #{number} failed: {exc}", flush=True)
    finally:
        command_inflight.discard(number)

async def command_bridge_loop():
    if not COMMAND_TOKEN or not COMMAND_REPO:
        print("CloudShell command bridge disabled: GITHUB_COMMAND_TOKEN or GITHUB_COMMAND_REPO missing", flush=True)
        return
    print("CloudShell GitHub command bridge enabled for configured private repository", flush=True)
    while True:
        try:
            issues = await asyncio.to_thread(
                _command_github_request,
                "GET",
                f"/repos/{COMMAND_REPO}/issues?state=open&per_page=100&sort=created&direction=asc",
            )
            for issue in issues:
                if issue.get("pull_request") or not (issue.get("title") or "").startswith(COMMAND_TITLE_PREFIX):
                    continue
                await asyncio.to_thread(_process_command_issue, issue)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print("CloudShell command bridge polling warning:", str(exc), flush=True)
        await asyncio.sleep(COMMAND_POLL_SECONDS)
