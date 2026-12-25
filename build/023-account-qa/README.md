# Disposable account integration QA

`tests/integration_accounts_023.py` is a privileged integration test for an
**isolated disposable AMD64 target container or QA VM**, with the built 0.2.3
component installed. Never run its destructive mode on the host/workstation.
It creates temporary Linux accounts, tests actual PAM and `/etc/shadow` changes,
and removes only its own fixture users/records afterwards. It does not launch
Docker or modify the host's `/etc`.

Inside the disposable target as root, explicitly create the required marker:

```sh
umask 077
printf 'SOLAROS_DISPOSABLE_ACCOUNTS_QA_V1\n' > /run/solaros-accounts-qa.disposable
/usr/bin/python3 /path/to/integration_accounts_023.py --disposable-target
```

The marker must be a root-owned, regular 0600 file. Container detection must
also pass (`/.dockerenv` or `/run/.containerenv`). A VM instead requires the
explicit kernel boot flag `solaros.accounts.qa=1`. The test refuses to run via
pkexec, requires root-owned installed helpers, and loads only the installed
module at `/usr/lib/originos/originos/accounts_backend.py`.

The test exercises:

- Real existing-password PAM authentication, including rejection of bad proof.
- Password-authenticated recovery enrollment, a real recovery-key reset through
  `chpasswd`, acceptance of the new password, and rejection of the old one.
- Fixture-only private migration, idempotence, and hash-only recovery storage.
- The **actual installed LightDM PAM stack and shipped pam_exec helper**, with
  an explicitly root-seeded temporary fixture grant: display mismatch rejects
  without consuming it, the matching display consumes it once, replay fails,
  and ordinary password authentication still works afterwards.
- The shipped helper rejects pkexec, remote, and other-service contexts.

This container test deliberately substitutes only the desktop session context
for backend enrollment, because a container has no real LightDM/logind seat.
It does not claim to test the greeter's grant issuance or the GUI installer.
The root-only migration sees only its two fixture users and uses a temporary
private state directory, never every account on the target.

For the real session boundary, boot the installed image and run this **read-only**
probe as the actual normal desktop user (no sudo):

```sh
/usr/bin/python3 /path/to/integration_accounts_023.py --probe-session
```

It invokes the fixed helper through pkexec, asks for public status, and checks
that logind identifies the caller as its own active local desktop user. Retain
the JSON output as evidence. Interactive QA must additionally test the real
login-screen reset/one-time legacy flow, shutdown enrollment prompt, and a full
Calamares installation followed by account/recovery/avatar verification.
