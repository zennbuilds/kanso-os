# Security Policy

## Reporting a vulnerability

Kanso OS includes privileged system helpers (`polkit`), boot/encryption tooling (`cryptsetup`, Limine), a signed Arch package channel, and optional AI agent integrations. We take security issues seriously.

**Please do not report security vulnerabilities in public GitHub issues.**

Instead, use **GitHub Private Vulnerability Reporting** on this repository:
- Go to the **Security** tab of `zennbuilds/kanso-os` → **Advisories** → **Report a vulnerability**.

Please include:
- A clear description of the vulnerability and its impact.
- Affected Kanso OS version (`cat /usr/share/kanso/VERSION` or ISO version) and component.
- Minimal steps to reproduce or proof-of-concept details.

We aim to acknowledge reports within 72 hours and coordinate a fix before public disclosure.

## Verifying Kanso OS downloads and packages

- **ISO images**: Always verify the `.sha256` checksum published alongside the release before writing to USB or installing.
- **Pacman packages (`[kanso]`)**: All packages and databases are GPG-signed and verified by `pacman` (`SigLevel = Required TrustedOnly`).
  - Public key file: [kanso.asc](kanso.asc) (also at `packaging/iso/builder/kanso.asc`)
  - Fingerprint: `A4B54970B24D68A2B7895CD03280DE06A0D8983D`
  - Expiration: `2028-12-12`
- Never trust an unverified mirror or bypass pacman signature verification.

## Supported versions

Kanso OS is currently in public beta (`0.1.x`). Security fixes are applied to the latest release on `main` and shipped via signed `[kanso]` package updates.
