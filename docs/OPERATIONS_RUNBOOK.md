# Operations Runbook

This runbook covers routine checks and safe recovery steps for CloudShell Terminal deployments.

## Health check

- Open the deployed service's `/health` endpoint and confirm it returns a healthy response.
- If the endpoint fails, inspect the latest Render service logs before changing configuration.
- Do not paste access tokens, GitHub tokens, or other secrets into issues or log excerpts.

## Before deploying

1. Review the changes and confirm they do not expose terminal access or weaken authentication.
2. Confirm the deployment has a strong, private `TERMINAL_TOKEN`.
3. If the optional GitHub command bridge is enabled, verify that its token is restricted to the intended private repository and has only the required Issues permissions.
4. Confirm the configured workspace directory and backup repository are correct.

## Restart and workspace recovery

Render Free services may sleep or restart, and their local filesystem is ephemeral. A restart can terminate active shell sessions and background processes and may remove workspace files.

- Save important work through the configured encrypted backup workflow before planned restarts.
- After a restart, check the service logs and verify that the latest backup manifest was restored.
- Confirm expected files are present before running dependent jobs.
- Do not treat this service as a persistent VPS or production-grade multi-user sandbox.

## Incident response

If unexpected command execution or unauthorized access is suspected:

1. Restrict access to the service and the private command repository.
2. Rotate the terminal token and any GitHub token that may have been exposed.
3. Disable the optional command bridge until its repository permissions and token scope have been reviewed.
4. Preserve relevant deployment logs without sharing secrets.
5. Restore workspace data only from a known-good encrypted backup.

## Security reminders

- Keep the command repository private and limit who can create issues in it; issue creation can request command execution when the bridge is enabled.
- Run only trusted packages and commands.
- The container runs as an unprivileged user; do not assume it provides host, root, Docker, or Render control-plane isolation.
- Report suspected vulnerabilities privately to the repository maintainers rather than publishing exploit details in an issue.
