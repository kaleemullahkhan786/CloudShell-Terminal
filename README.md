# CloudShell Terminal

A browser-accessible Linux shell hosted on Render. Commands execute on the cloud server; the browser is only the client.

## Features
- Authenticated browser terminal with multiple shell sessions
- Shell sessions remain alive when the browser disconnects (until the Render service restarts)
- Background process listing and stop controls
- Python, Git, Bash, Nmap and common network utilities
- File upload/download in `/workspace`
- Health endpoint at `/health`

## Deploy
Deploy this repository to Render as a Docker web service. Set a strong random `TERMINAL_TOKEN` environment variable. `WORKSPACE_DIR` defaults to `/workspace`.

## Important limitations
Render Free services can sleep or restart, and their filesystem is ephemeral. A restart can terminate shell/background processes and erase workspace files. This is not a persistent VPS or a production-grade multi-user sandbox. Only install trusted packages and keep the access token private. The container runs as an unprivileged user.
