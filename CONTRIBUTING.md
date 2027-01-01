# Contributing

Thank you for contributing to repositories under `andrew-bierman`.

## Commit and PR Title Convention

Every commit subject and pull request title starts with a leading [Gitmoji](https://gitmoji.dev/) followed by a space and an **imperative** description. Optional Conventional Commit types and scopes are welcome after the Gitmoji.

Examples:

- `✨ feat(ci): add reusable shellcheck workflow`
- `🐛 Fix nil pointer when config is missing`
- `📝 docs: document reusable workflow inputs`
- `♻️ refactor(parser): simplify token matching`
- `🛡️ fix(asc): guard against duplicate uploads`

### Common Gitmojis and Automated Versioning

Repositories using [`version.yml`](https://github.com/andrew-bierman/.github/blob/main/.github/workflows/version.yml) derive semantic version bumps directly from commit subjects:

| Gitmoji | Meaning | Version bump |
| --- | --- | --- |
| `💥` | Breaking change | Breaking (major on packages >= 1.0.0, minor on apps / 0.x) |
| `✨` | New feature | Minor |
| `🐛` `🚑️` `🩹` `⚡️` `♻️` `🛡️` `🔒️` `⬆️` `⬇️` `🔧` | Bug fix, hotfix, performance, refactor, security, config, dependency update | Patch |
| `📝` `✅` `🧪` `👷` `💚` `📸` `💡` `📄` `🔖` `🙈` | Documentation, tests, CI, comments, license, gitignore | None (unless `ships` paths changed) |

## Pull Request Workflow

1. **Open or reference an issue** for non-trivial changes using the Bug Report or Feature Request template.
2. **Branch from the default branch** (`main`) using a descriptive branch name (for example, `feat/reusable-workflows` or `fix/upload-guard`).
3. **Keep commits small and focused**, each with a clear Gitmoji + imperative subject.
4. **Add or update tests and documentation** alongside code changes.
5. **Run local checks** before opening the PR (unit tests, linters, `git diff --check`).
6. **Open a pull request** targeting `main`, include `Closes #<issue>` when resolving an issue, and ensure CI checks pass.

## Code Quality and Security

- Keep GitHub Actions workflows pinned to full commit SHAs where practical and use least-privilege `permissions:`.
- Never commit secrets, API keys, certificates, or local scratch artifacts.
- Prefer standard library / minimal dependencies for automation scripts and include deterministic unit tests that run offline.
