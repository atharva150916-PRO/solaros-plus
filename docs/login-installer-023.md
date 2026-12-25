# SolarOS 0.2.3 login and installer integration

The package supplies `solaros-greeter`, an unprivileged GTK3 LightDM greeter.
Normal sign-in is a real LightDM conversation: `authenticate`, PAM prompts,
`respond`, and authenticated `start_session_sync("originos")`. Failed or
mismatched authentication never starts a session. Passwords are cleared after
each response. Canceling one conversation finishes before starting another.
The greeter lists lowercase Unix usernames, preselects LightDM's selected user,
loads its profile image, and uses LightDM's authorized shutdown/restart APIs.
Live-image LightDM autologin is retained.

“Forgot Password?” launches `/usr/bin/originos --app recovery --account USER`.
Passwords, answers and recovery keys never appear in argv. A successful Qt
recovery window prints exactly one nonsecret JSON result and exits zero:
`{"action":"password-reset","username":"alice"}` or
`{"action":"legacy-skip","username":"alice"}`. Cancellation exits nonzero.
A reset asks the user to enter the new password in the greeter. The legacy
result starts normal LightDM authentication; it does **not** bypass LightDM.
Only the backend's one-use, short-lived PAM grant can authenticate that request.
See [accounts-recovery-023.md](accounts-recovery-023.md) for its trust boundary.

`originos.login_integration.configure_lightdm(root)` is an offline integration
function called by package defaults/postinst. It inserts the account helper
only before LightDM's existing `@include common-auth`; it never changes SSH,
sudo, login, or lightdm-autologin. Unknown PAM stacks are left unchanged. A
failed grant falls through to normal PAM authentication. Administrator-selected
alternative greeters are preserved. Installation does not restart LightDM;
users keep their current session until the next normal login.

The SolarOS installer keeps its existing Windows/partition safety review,
then opens an **account extras prewizard before Calamares**. This is not a
claim that the upstream Calamares users page was rewritten. The extras screen
supports a profile picture, a generated recovery key, three security
questions, or a warned “Continue without recovery” choice. A key must be
confirmed saved. It also supports additional standard/administrator accounts
with separate passwords and recovery choices. Calamares still asks for the
primary username/password and presents its final disk summary/confirmation.

Additional usernames are temporarily added to Calamares' documented
`user.forbidden_names` in users.conf, preserving existing forbidden names and
all other settings. Therefore the primary username cannot collide with an
additional account when users reach Calamares' users page, before installing.
The launcher's finally block restores the original live users.conf.

`configure_calamares(root)` registers `/usr/lib/solaros-plus/calamares` as a
module directory and inserts the Python `solarosaccounts` job directly after
`users`, before target unmount. It preserves other parsed YAML values,
module-search directories and job ordering. Reapplying is idempotent. A custom
installer without a normal users stage or with `dont-chroot: true` is rejected
instead of guessing a target. Upstream API/configuration references checked:

- Calamares v3.3.14 `settings.conf`: modules-search and sequence ordering.
- `src/modules/dummypython/main.py`: run() returns None or (title, description).
- `src/modules/users/Config.cpp`: globalstorage `username`.
- `src/modules/users/CreateUserJob.cpp`: globalstorage `rootMountPoint`.
- `src/modules/users/users.conf`: `user.forbidden_names`.

The root prewizard is live-only and has a dedicated Polkit policy preserving
its X display. Its runtime plan is `/run/solaros-installer/accounts.json`, in a
root-owned 0700 directory, regular root-owned 0600 file, never a symlink or hard
link. The plan contains SHA-512-crypt additional password hashes and salted
scrypt recovery hashes; it contains **no plaintext passwords, recovery keys or
answers**. Picture input is limited to PNG/JPEG/WebP/BMP, at most 8 MiB and
25 megapixels, decoded and re-encoded as a bounded PNG.

The job uses only the exact mounted `rootMountPoint`, refusing `/`, symlinks,
relative roots and unmounted directories. It reads target `/etc/passwd`,
requires local human users with homes within target `/home`, and creates
additional accounts with `useradd --root TARGET` and
`chpasswd --root TARGET --encrypted` (password hashes over stdin). It cannot
choose arbitrary groups; administrator means the target's existing sudo
group. Avatars become the target user's `.face` with its own UID/GID.
Finally it runs the target's `solaros-accounts-helper --initialize-install`
inside `chroot`, sending only hashed recovery records over stdin. Fresh
accounts never receive the legacy one-time login. The plan is removed after
success and on installer exit. A direct administrator launch of Calamares
without a prewizard plan initializes pending recovery instead of legacy Skip.

Dependencies: `python3-gi`, `gir1.2-gtk-3.0`, `gir1.2-lightdm-1`, and
`python3-yaml`, in addition to the existing Qt, LightDM, Calamares, OpenSSL,
shadow (`useradd`/`chpasswd`), coreutils (`chroot`), and Polkit components.
The Debian 13 LightDM 1.32.0 GIR was extracted to a temporary directory to
verify all used introspection names, including secret prompt enum value,
user lists, authentication, session and power APIs; it was not installed on
the host.

Validation: 22 focused login/installer fixture tests plus all 9 existing
installer safety tests passed. They cover authenticating only the requested
user, canceled conversations, recovery-result bounds, offline PAM/YAML
idempotence, administrator configuration preservation, target-root refusal,
pre-install name collision checks, password stdin, typed hash plans, warned
recovery choices, raster normalization, and target-only account command
construction. No host account, password, PAM configuration or disk was changed.
A complete guest installation and actual login/recovery must additionally be
checked in the release VM; these fixture tests do not claim bare-metal QA.
