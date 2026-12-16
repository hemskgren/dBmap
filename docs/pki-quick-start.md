# PKI Lab operator quick start

Use a **dedicated disposable USB** with at least **640 MiB**, a stable,
non-generic serial and an unambiguous `/dev/disk/by-id/usb-*` entry. Disconnect
production media. This guide is for the qualification branch and Lab identities.
For ceremony and storage details, see the [offline PKI reference](./pki-offline.md).

## 1. Install dependencies

**Where** — A Linux workstation with Python 3.11+, udev, LUKS2, ext4,
UDisks, Polkit and a system message bus. Debian 13 is one tested Lab
environment, not a platform requirement. Install required utilities using
the distribution's package manager. Run from a local terminal. The custodian needs
`sudo` with host mount privileges for preparation. The qualification
operator must be a non-root local account allowed to unlock and lock
through UDisks and run `sudo mount` and `sudo umount` for the registered
Lab mountpoints.

For Debian or Ubuntu, this is an installation example, not a requirement for
other Linux distributions:

```bash
sudo apt update
sudo apt install git python3 python3-venv openssl gnupg fdisk cryptsetup-bin \
  e2fsprogs util-linux mount udev udisks2 iproute2 openssh-client
```

**Expect** — APT exits successfully. **Changes** — Packages are installed on
the workstation. **If it fails** — Resolve the package-manager error before
preparing media. PKI tools do not install packages, start services, or change
host configuration.

### Read-only Linux readiness

Before qualification, check the selected media and local Linux environment:

```bash
python3 scripts/pki/preflight.py --device "$usb" \
  --root-storage "/etc/sp-pki/$lab_environment/root.json" \
  --ica-storage "/etc/sp-pki/$lab_environment/ica.json"
```

The check verifies required utilities and supported versions, Linux
interfaces, the system bus, UDisks and Polkit availability, registered USB
identities, locked/unmounted media, and protected mount placeholders. It does
not install packages, start or restart services, prompt for credentials,
unlock media, or write to storage. Interactive UDisks and `sudo`
authorization, and filesystem identity/options hidden inside locked volumes,
are explicitly reported as **NOT TESTED**; the normal qualification flow and
storage guard check them when needed. Use `--details` or `--json` for full
diagnostic output.

If a service or utility is missing, use the distribution's service manager or
package manager and rerun the check. Preflight never performs those changes.

#### Debian 13 troubleshooting example

On one minimal Debian 13 Lab VM, installing `polkitd` and `pkexec`, then
restarting `polkit.service` and `udisks2.service`, resolved the observed
UDisks unlock problem. This is a troubleshooting example, not a Debian
dependency or automatic PKI action. Check service state and local
authorization policy before deciding whether installation or restart is
appropriate:

```bash
sudo apt install polkitd pkexec
sudo systemctl status polkit.service udisks2.service
```

Only if an operator has decided a restart is appropriate:

```bash
sudo systemctl restart polkit.service udisks2.service
```

Optional simulated qualification, from the repository root:

```bash
python3 -m venv .venv-pki
.venv-pki/bin/python -m pip install 'pytest==9.1.1'
.venv-pki/bin/python scripts/pki/lab.py production-simulated --json
```

This retains a report and disposable test state in the persistent,
owner-only qualification workspace. A successful
run prints PASS and marks hardware checks NOT TESTED. If it fails, inspect
the printed workspace's `pytest.log`. Simulated backups need a working
local GnuPG agent.

## 2. Plan without writing

**Where** — From the repository root on the workstation holding the Lab USB.
Inspect the whole-device by-id and confirm its physical serial and capacity.

```bash
lsblk -o NAME,MODEL,SERIAL,SIZE,FSTYPE,MOUNTPOINTS
ls -l /dev/disk/by-id/usb-*
usb=/dev/disk/by-id/usb-REPLACE_WITH_EXACT_WHOLE_TEST_DEVICE_ID
lab_environment=lab-ops-big32-test1
lab_operator=$(id -un)
prepare=(python3 scripts/pki/prepare_usb.py --device "$usb"
         --environment "$lab_environment" --operator "$lab_operator")

"${prepare[@]}"
sudo "${prepare[@]}" --check-apply
```

**Expect** — `PASS  ready for confirmation` on the privileged check.
The unprivileged plan may show `NOT TESTED` for apply permissions.
**Changes** — Neither command writes or asks for destructive confirmation.
**If it fails** — Resolve every listed blocker using the distribution's
package manager or service manager, then rerun. Unmount busy Lab media yourself
or choose a different device. Stop if ownership or contents are unknown.
PKI tools default to `--brief`. Use `--details` for paths, UUIDs,
permissions and other technical metadata, or `--json` for machine output.
Media preparation still accepts `--verbose` as an alias for `--details`.
Add `--protect-registry /path/to/registry.json` to the array for any
production registry outside `/etc/sp-pki`.

## 3. Prepare the dedicated USB

**Where** — Same workstation and shell. Empty-media preparation may run
with networking and Docker active.

```bash
sudo "${prepare[@]}" --apply
```

**Expect** — Check the printed device model, serial, capacity and by-id.
Type the challenge without the printed single quotes. For example:

```text
Type the complete confirmation below without the single quotes.
'ERASE EXAMPLE123 usb-Vendor_Lab_EXAMPLE123-0:0 lab-ops-big32-test1'
Confirmation: ERASE EXAMPLE123 usb-Vendor_Lab_EXAMPLE123-0:0 lab-ops-big32-test1
```

Confirmation input is hidden. A typo or quoted response prompts again.
Press Enter on a blank confirmation or Ctrl-C to cancel before any writes. After confirmation, the prompts look
like this:

```text
Root LUKS2 volume. You will need it during the offline Root ceremony and to unlock that volume for later Root work.
New Root LUKS passphrase:
Repeat Root LUKS passphrase:

ICA LUKS2 volume. You will need it to unlock the ICA for physical qualification and later ICA sessions.
New ICA LUKS passphrase:
Repeat ICA LUKS passphrase:
```

Input stays hidden. Use different passphrases of at least 12 characters
with no NUL characters. Store both securely outside the USB. A rejected
entry, mismatch or reused Root passphrase prompts again for that volume.
A blank passphrase response or Ctrl-C cancels. All input is checked before
writes. Success prints `PASS  Prepared and locked` and the qualification
command.

**Changes** — The selected disk is erased; its new encrypted volumes finish
unmounted and locked. Host directories and registries are created. No CA
exists yet. **If it fails** — `preflight rejected` means no preparation
writes were attempted. For `partial preparation`, stop and inspect the
partitions, mappings and host paths before any retry.

| Location | Expected layout |
| --- | --- |
| USB GPT | Partition 1, 256 MiB Root LUKS2/ext4. Partition 2, remaining space, ICA LUKS2/ext4. Distinct `dbmap-lab-*` labels and passphrases. |
| `/etc/sp-pki/$lab_environment/` | `root.json` and `ica.json` with by-id, PARTUUID, LUKS UUID, filesystem UUID and Lab role. |
| `/mnt/sp-pki-lab/$lab_environment/` | `root/` and `ica/` mountpoints. |
| `/var/lib/sp-pki-lab/$lab_environment/` | Independent Lab recovery records. |

### Optional credential references

A reference is a non-secret lookup label, such as a password-manager
entry name or custody record ID. Never put a passphrase, fragment, or
hint in a reference. Supply labels at preparation with, for example,
`--root-credential-ref 'vault:Lab Root' --ica-credential-ref 'custody:LAB-010'`.
For already prepared Lab media, a custodian can update the registry metadata:

```bash
sudo python3 scripts/pki/credential_reference.py \
  "/etc/sp-pki/$lab_environment/ica.json" --reference 'vault:Lab ICA'
```

**Expect** — `PASS  Registry metadata updated`. **Changes** — The selected
registry only. The USB and encryption keys are untouched. Use `--clear`
to remove the reference. **If it fails** — Check that you selected the
approved Lab registry and use a `vault:` or `custody:` reference.

## 4. Qualify on physical media

**Where** — Same workstation, as the non-root operator in a local terminal.

```bash
python3 scripts/pki/lab.py production-usb --device "$usb" \
  --root-storage "/etc/sp-pki/$lab_environment/root.json" \
  --ica-storage "/etc/sp-pki/$lab_environment/ica.json"
```

The guided runner performs the read-only readiness checks before asking to
qualify the device. It does not unlock or alter storage during preflight.
Concise output is the default; add `--details` for commands and technical
metadata, or `--json` for a machine-readable report.

**Expect** — A quoted `QUALIFY …` challenge on its own line. Enter the text
without quotes; input is hidden. After the tool shows the Root or ICA role,
environment, purpose and credential reference, the next prompt is the
**Root or ICA LUKS2 passphrase**. It is not the workstation sudo password
or the encrypted-backup passphrase. A later sudo prompt takes the
**workstation credential**. The separately labelled encrypted-backup
passphrase is requested only for backup encryption or recovery. Look for
`PASS  Unlock ICA verified` and
`PASS  Mount ICA` (or the corresponding Root messages).
When a CA or audit identity pin is missing, the runner displays both
witnessed hashes and asks for explicit enrollment approval in this same
terminal. Compare them with independent ceremony records. Existing matching
pins continue without rewrite or another prompt; a conflicting pin stops
the run and cannot be replaced by this operation. Take all non-loopback interfaces
down before the **Root ceremony**. Reconnect after Root is locked.
**Changes** — Creates disposable CA state and releases a Lab bundle. The
retained workspace contains `result.json`, `original-root/ca.pem`,
`batch/release/`, and `batch/sealed/ica-backup.gpg`. Use the printed report
paths. **If it fails** — Use the displayed credential and correct storage or
permission failures. A failed unlock never advances to mount. After a
failure, type `retry` at the hidden retry prompt or press Enter to stop.
Ctrl-C cancels at the unlock prompt. At a confirmation, enter the quoted
challenge without quotes or press Enter to stop. Backup and recovery ask
for the separate encrypted-backup passphrase through hidden input. The default
workspace is retained under
`${XDG_STATE_HOME:-$HOME/.local/state}/dbmap/pki-qualification/`. Its
directory is owner-only; no automatic cleanup occurs. Record the printed
workspace path. After a normal stop, rerun the same command with
`--resume --workspace /exact/retained/workspace`. Completed CA commands are
skipped. If the ICA request was already exported and both volumes are
locked, resume verifies the close and proceeds to the Root ceremony without
unlocking ICA or recreating the request.

The runner uses `sudo umount` for its `sudo mount`, then locks with UDisks.
If close fails, inspect the reported error. For a manually mounted
qualification volume, confirm the registered mount and mapper with
`findmnt` and `lsblk`. Close it normally before resuming if the previous
session left it open:

```bash
sudo umount -- "$registered_mount"
udisksctl lock --block-device "/dev/disk/by-partuuid/$registered_partuuid"
```

Set both variables from the approved registry. Skip the first command if
already unmounted. Skip both if already locked. Never force or lazy-unmount,
and lock only after verifying that the mapper has no mounts. A command
interrupted after it may have committed requires
audit/state reconciliation before continuing. Do not reissue to retry.
Check reference [physical run and recovery](./pki-offline.md#run-physical-qualification)
for optional SSH and external backup checks.

## 5. Inspect and verify

**Where** — From the repository root. Set `run` to the exact retained
qualification workspace printed by the tool.

```bash
run=/exact/retained/qualification/workspace
python3 scripts/pki_inspect.py overview "/mnt/sp-pki-lab/$lab_environment/ica/dBmap-ica-1-1"
python3 -m json.tool "$run/result.json"
```

**Expect** — A mounted workspace overview shows CA identity and resolved
paths. The report lists PASS, FAIL and NOT TESTED. **Changes** — Inspection
is read-only. **If it fails** — The released ICA should be locked. Inspect
the retained report first, or mount the correct Lab volume for workspace
inspection. Use the report's original Root and independently recorded
audit key hash and backup checkpoint when verifying artifacts. See
[verification inputs](./pki-offline.md#start-inspection-from-a-workspace).
Before removing the USB or shutting down a guest that holds the only copy,
verify copied artifacts with an independently generated checksum manifest.
Keep the original and copied workspace protected until that comparison
passes. After retention requirements are met, remove only the exact selected
run directory; qualification workspaces are never deleted automatically.

## 6. Recover or clean up

**Where** — Recovery on the approved second workstation with replacement
Lab media. Cleanup on the workstation with the identified Lab filesystem.

```bash
python3 scripts/pki/lab.py production-usb --device "$replacement_usb" \
  --recovery-storage /etc/sp-pki/lab-ica-recovery.json \
  --archive /secure/recovery-intake/ica-backup.gpg \
  --recovery-anchor /secure/trusted-lab-root/ca.pem \
  --retired-signer PREVIOUS_LAB_PARTUUID
```

Set `replacement_usb` to the replacement disk's whole-device by-id and
replace the retired PARTUUID. Follow the [witnessed recovery procedure](./pki-offline.md#witnessed-second-machine-ica-recovery)
to install the separately retained receipt and quarantine the old signer.
**Expect** — PASS for restored counters and a new leaf against the original
Root. **Changes** — The replacement becomes the active Lab signer.
**If it fails** — Keep the old signer quarantined and reconcile the
archive, receipt and counters before signing.

For ICA cleanup, mount the identified Lab volume and run:

```bash
python3 scripts/pki/offline.py --mode lab --qualify-storage \
  --environment "$lab_environment" --operator "$lab_operator" \
  --storage "/etc/sp-pki/$lab_environment/ica.json" \
  --workspace "/mnt/sp-pki-lab/$lab_environment/ica/dBmap-ica-1-1" \
  cleanup-lab-storage
```

**Expect** — A typed confirmation followed by `removed_lab_workspace`.
**Changes** — Only the verified Lab workspace is removed. Unmount and
lock afterward. Keep needed reports and backups. For Root, use its
confirmed registry and workspace with all non-loopback interfaces down.
**If it fails** — Leave the media in place and resolve identity, mounts
or pending batches. Cleanup does not securely erase the device.
