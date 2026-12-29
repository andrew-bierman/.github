# Security Policy

## Reporting a Vulnerability

**Please do not report security vulnerabilities through public GitHub issues or pull requests.**

To report a security issue in any repository under `andrew-bierman`:

1. Open the affected repository's **Security** tab on GitHub and click **Report a vulnerability** (GitHub Private Vulnerability Reporting).
2. If private vulnerability reporting is not enabled on that repository, open a private security advisory on [`andrew-bierman/.github`](https://github.com/andrew-bierman/.github/security/advisories/new) and name the affected repository in the report.

## What to Include

Providing the details below helps reproduce and resolve the issue quickly:

- Affected repository, branch, release tag, or commit SHA
- Clear description of the vulnerability and potential impact
- Minimal steps to reproduce or proof-of-concept
- Any suggested fix or mitigation (optional)

## Response Process

- Reports are reviewed on a best-effort basis with acknowledgment as soon as practical.
- Please allow reasonable time to investigate, patch, and publish a fix before disclosing details publicly.
- Once resolved, fixes are released through normal repository channels with credit to the reporter if desired.

## Secrets and Workflow Hygiene

- Never commit API keys, signing certificates (`.p8`, `.p12`, `.mobileprovision`), tokens, or `.env` files containing credentials.
- Reusable GitHub Actions workflows in this organization follow least-privilege `permissions:` and avoid interpolating untrusted event inputs directly into shell `run:` blocks.
