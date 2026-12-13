# CloudShell Terminal

A browser-accessible Linux shell hosted on Render. Commands execute on the cloud server; the browser is only the client.

## Features
- Authenticated browser terminal with multiple shell sessions
- Shell sessions remain alive when the browser disconnects (until the Render service restarts)
- Background process listing and stop controls
- Python, Git, Bash, Nmap and common network utilities
- File upload/download in `/workspace`
- Health endpoint at `/health`
- Encrypted, content-addressed incremental workspace backups stored in private GitHub repositories
- Unchanged file contents are reused between backups; only new or modified contents are uploaded
- Workspace restore from the latest backup manifest on service startup

## Backups
The backup system encrypts workspace file contents before uploading them to private GitHub storage. It tracks file paths and content hashes in a versioned manifest. Repeated backups with no workspace changes should upload zero file objects/parts (the manifest may still be refreshed). The first backup after migrating from the legacy full-archive format establishes the incremental object store and may upload the existing workspace once.

## Deploy
Deploy this repository to Render as a Docker web service. Set a strong random `TERMINAL_TOKEN` environment variable. `WORKSPACE_DIR` defaults to `/workspace`.

## Important limitations
Render Free services can sleep or restart, and their filesystem is ephemeral. A restart can terminate shell/background processes and erase workspace files. This is not a persistent VPS or a production-grade multi-user sandbox. Only install trusted packages and keep the access token private. The container runs as an unprivileged user.
