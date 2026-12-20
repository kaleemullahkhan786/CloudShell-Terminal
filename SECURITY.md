# Security Policy

CloudShell Terminal executes commands inside a hosted container. Treat access to the terminal and its GitHub command bridge as sensitive.

## Supported versions

Security fixes are intended for the latest code on the default branch. Older deployments may not receive fixes.

## Reporting a vulnerability

Please do not publish credentials, access tokens, exploit details, or sensitive workspace data in a public issue.

Use GitHub's private vulnerability reporting feature for this repository if it is enabled. Otherwise, contact the repository maintainer privately through GitHub and provide:

- A concise description of the issue and its potential impact.
- The affected component or configuration.
- Reproduction steps that do not expose real secrets or third-party data.
- Any suggested mitigation.

Please allow time for investigation and a fix before publicly disclosing a vulnerability.

## Operational security notes

- Keep the terminal access token private and use a strong random value.
- Restrict access to the GitHub command repository. Anyone who can submit accepted command issues may be able to request command execution.
- Use a fine-grained GitHub token with only the required repository permissions.
- Do not expose secrets in command output, issue comments, logs, or screenshots.
- The container runs as an unprivileged user; this does not make it a production-grade multi-user security boundary.
- Render Free services may restart and use ephemeral storage. Do not rely on them as durable or isolated infrastructure for sensitive workloads.
