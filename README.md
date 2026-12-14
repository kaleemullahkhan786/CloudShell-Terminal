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

## ChatGPT command bridge (optional)

The GitHub command bridge lets an authorized GitHub-connected ChatGPT session submit shell commands as issues in a private repository. The Render service polls that repository, runs each accepted command as the existing unprivileged `terminal` user in `WORKSPACE_DIR`, posts the output as an issue comment, and closes the issue.

Configure these additional Render environment variables:

- `GITHUB_COMMAND_TOKEN`: a GitHub fine-grained personal access token limited to the command repository, with **Issues: Read and write** permission.
- `GITHUB_COMMAND_REPO`: private repository in `owner/name` form (for example, `kaleemullahkhan786/CloudShell-Terminal`).
- `GITHUB_COMMAND_POLL_SECONDS`: optional polling interval; defaults to 10 seconds (minimum 5).

To submit a command, create an issue in that repository with a title beginning `[CloudShell Command] ` and put the shell command in a fenced `sh` or `bash` block in the issue body. The bridge posts a durable running marker before execution to avoid silently rerunning a command after a Render restart. Commands time out after 300 seconds. Output is truncated to the latest 45,000 characters.

**Security:** anyone who can create issues in the configured private repository may be able to request command execution. Keep repository access tightly restricted and never expose the token. Commands run with the container user's existing permissions; this does not grant root, Docker, host, or Render control-plane access. Do not deploy this feature until its token and repository access have been configured and reviewed.
