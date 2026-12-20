# Troubleshooting Guide

This guide covers common setup and runtime issues in CloudShell Terminal.

## The service does not start

- Check the latest deployment logs in Render for the first Python or container error.
- Confirm the service is deployed as a Docker web service from this repository.
- Confirm required environment variables are configured, especially `TERMINAL_TOKEN`.
- Redeploy after correcting configuration; avoid sharing tokens in logs or support requests.

## The browser reports an authentication error

- Confirm the token entered in the browser matches the Render `TERMINAL_TOKEN` value.
- Check for accidental leading or trailing spaces.
- If the token was exposed, rotate it in Render and update the client using the new value.

## The terminal disconnects or commands stop

- A browser disconnect does not necessarily stop a shell session, but a Render restart does.
- Render Free services may sleep or restart. This project is not a persistent VPS.
- Reconnect after the service is healthy and start any required commands again.

## Workspace files are missing after a restart

- The local container filesystem is ephemeral on Render.
- Check whether workspace backup is configured and whether the latest backup completed successfully.
- Review startup logs for restore errors before uploading new files or attempting another restore.
- Keep independent copies of important data; backups should not be treated as the only copy.

## File upload or download fails

- Check that the target path is inside the configured workspace.
- Confirm the service is healthy and the browser session is authenticated.
- Retry with a smaller file to distinguish a size or connectivity issue.

## Safe diagnostics to collect

When reporting an issue, include the approximate time, the affected feature, the deployment status, and the relevant error message with secrets and personal data removed. Never include `TERMINAL_TOKEN`, GitHub tokens, private keys, or unredacted environment variables.
