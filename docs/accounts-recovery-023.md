# SolarOS 0.2.3 account and recovery interface

`pkexec /usr/lib/solaros-plus/solaros-accounts-helper` accepts **one JSON object
on stdin** (maximum 614400 bytes), returns one JSON object, and exits 0 on success
or 1 on error. Never pass passwords, answers, or keys in argv or logs. Success
is `{"ok":true,...}`; failure is `{"ok":false,"error":"human text","code":"stable_code"}`.
Clients must display backend failures and never claim success on a failed exit.

Caller UID comes from pkexec, not JSON. Desktop mutations require the caller's
own active local logind user session. Login recovery requires LightDM's system
`lightdm` UID and an active local `Class=greeter` session. No root/system/remote
account can be a target. Local personal UIDs are 1000–65533, with unique UID,
an entry in `/etc/passwd`, and a login shell. `nobody` is excluded.

## Requests

Every request has `action`; most include `username`. Omit `username` to select
the desktop caller's own user. Requests return only the fields described here;
stored answer/key hashes are never public.

| Action | Extra request fields | Success fields |
|---|---|---|
| `list_users` | none | `users:[{username,uid,display_name,administrator}]` |
| `status` | `username` | `username,uid,configured,has_key,has_questions,opted_out,enrollment_pending,legacy_skip_available,bootstrap_available,retry_after_seconds` |
| `get_questions` | `username` | `questions:[text,text,text]`, or `[]` |
| `setup_key` | `auth` | `recovery_key` **shown once**, plus status |
| `setup_questions` | `auth,questions:[3],answers:[3]` | status |
| `opt_out` | `auth,confirmed:true` | status |
| `reset_password` | `username,auth,new_password` | `message` |
| `add_user` | caller's `username,auth,new_username,display_name,new_password,administrator:false`, optional `profile_png,recovery` | new `username,uid,message` |
| `issue_legacy_skip` | `username,display:":0"` | `grant_valid_for_seconds:90,enrollment_pending:true` |

`auth` is one of:

```json
{"method":"password","secret":"current password"}
{"method":"key","secret":"existing recovery key"}
{"method":"questions","answers":["first","second","third"]}
{"method":"bootstrap"}
```

Password proof uses PAM (`/etc/pam.d/solaros-accounts`: common-auth and
common-account). Recovery setup/change/opt-out accepts password, existing key,
or all three answers. Password reset accepts **key or all three answers**.
Adding accounts accepts only the existing current administrator's password,
requires membership of `sudo`, allows no arbitrary groups, and has a limit of
32 personal accounts. The default new account is standard, not administrator.
New passwords have 8–256 characters and no line breaks/NUL. New usernames begin
with a lowercase letter, followed by lowercase letters, digits, `_` or `-`,
up to 32 characters. Secret values go to `chpasswd` through stdin, never argv.

`bootstrap` is available only for the **same UID's new local user session after
consuming its legacy login grant**, on the same boot, within one hour. Setup or
explicit opt-out consumes bootstrap immediately. After generating a key, use
that returned key as proof to additionally set questions. A normal upgraded
user who signs in with their existing password enrolls using password proof.

Questions must be three different labels (8–200 characters), with three
different answers of at least three characters. Answer comparison applies
Unicode NFKC, case folding, and whitespace collapsing. Key comparison ignores
case, spaces, and hyphens. Keys contain 256 random bits. Every secret is stored
only as independently salted scrypt-16384-8-1; comparison uses constant-time
digest comparison. Five failed proofs cause a five-minute cooldown, increasing
to at most one hour. Reading public question labels is limited to ten requests
per minute per target. Clients should honor `retry_after_seconds`.

`opt_out` must have an explicit UI warning and Continue/Cancel before sending
`confirmed:true`. It clears the recovery methods, resolves enrollment pending,
and permanently disables the legacy emergency login for this record.

Profile pictures are handled by the unprivileged user UI (decode/re-encode PNG
and write that user's `.face`); this root service never copies arbitrary paths.

## Legacy one-time emergency login

This intentionally permits a person at the physical computer to unlock an
eligible old account once without its forgotten password. **The greeter must
show that warning before issuing the grant.** This is not available for fresh
accounts, configured recovery, opt-out, or a previously consumed grant.

`--initialize-legacy PREVIOUS_VERSION` is a separate **true-root-only** packaging
entry point, forbidden through pkexec. Packaging must first establish that the
previous installed component was authentic SolarOS/OriginOS. Valid previous
versions are >=0.1.1 and <0.2.3; repeated initialization never rewrites a record
or a used tombstone. The root-owned records must be preserved across upgrades
and package removal/reinstallation. An erased installation cannot preserve
historical records, so a fresh image must never run this migration entry point.

`issue_legacy_skip` is restricted to the verified local greeter and matching
display. It consumes eligibility **at issuance**, even if abandoned. The grant
expires after 90 seconds and cannot survive reboot. The PAM helper consumes it
once under the same flock used for all account changes.

Before LightDM's ordinary common-auth include, add:

```text
auth [success=done default=ignore] pam_exec.so quiet /usr/lib/solaros-plus/solaros-login-grant
```

The helper accepts no argv/stdin. It requires real/effective root, absence of
`PKEXEC_UID`, `PAM_TYPE=auth`, `PAM_SERVICE=lightdm`, no `PAM_RHOST`, a local
`PAM_TTY` (or `DISPLAY` fallback), matching `PAM_USER`, and an unused grant.
It returns 0 only when consuming the grant; other attempts return 1 so normal
PAM continues. It does not bypass the PAM account/session stacks. This helper
must **not** be installed as a pkexec action or added to lightdm-autologin.

## Fresh Calamares installation

True-root-only `--initialize-install` accepts JSON stdin:

```json
{"accounts":[{"username":"alex","key":null,"questions":[],"opted_out":true}]}
```

Each account must already exist in target `/etc/passwd`. Invoke the target
helper within the target root after Calamares users/additional users creation.
Maximum 32 records; existing records are never overwritten. No entry gets
legacy skip. An empty non-opted-out entry is marked enrollment pending.

To enroll without carrying plaintext secrets across installer jobs, import
`hash_secret`, `normalize_key`, and `normalize_answer` in the live prewizard.
`key` is null or a `hash_secret(normalize_key(key))` object. `questions` is empty
or three `{question:text,answer:hash_secret(normalize_answer(answer))}` objects.
Hash objects have exactly `algorithm:"scrypt-16384-8-1",salt:32_lowercase_hex,
hash:64_lowercase_hex`. Generate keys with 32 random bytes, Base32 encoding, and
hyphen grouping. Show/save the plaintext key once, then discard it. Never put
plaintext answers/passwords in Calamares globalstorage or diagnostic output.

The store is `/var/lib/solaros-accounts` (0700), per-UID JSON and lock files
(0600), root-owned regular files with one hard link. No symlinks are accepted.
Every request is serialized by flock; writes use fsync and atomic replacement.
There are no environment overrides for trusted paths in the shipped helper.

Pro+ account creation additionally accepts a normalized PNG as `profile_png`
and hashed recovery data `{key,questions,opted_out}` using the installer schema.
These fields are validated before creating the account. New UIDs exclude every
preserved recovery tombstone; new accounts never inherit legacy emergency login.
