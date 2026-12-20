# Contributing

Thanks for your interest in improving CloudShell Terminal.

## Before you start

- Check existing issues and pull requests to avoid duplicating work.
- For larger changes, open an issue first to discuss the proposed behavior.
- Keep changes focused and explain the user-facing impact.

## Development workflow

1. Fork the repository and create a feature branch.
2. Make a focused change with clear commit messages.
3. Run the relevant checks locally, including a build or container check when changing deployment files.
4. Update documentation when behavior, configuration, or limitations change.
5. Open a pull request describing the problem, the solution, and how you tested it.

## Security-sensitive changes

Changes involving authentication, command execution, file access, backup encryption, or GitHub tokens need extra care. Never commit credentials, tokens, private keys, personal data, or real backup contents. Use placeholders in examples.

## Pull request checklist

- [ ] The change has a clear purpose and limited scope.
- [ ] Documentation is updated where needed.
- [ ] No secrets or private user data are included.
- [ ] Tests or manual verification steps are described.
- [ ] Known limitations and risks are documented.
