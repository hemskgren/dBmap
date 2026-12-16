# Offline certificate authority tooling

The offline tooling manages CA state independently of the running Hub deployment.
The legacy certificate generator and the existing `dBmap-local-ca` continue to
serve installations that use the legacy trust chain. Use the deployment
documentation for those installations. The new hierarchy uses an offline Root
CA and one offline Infrastructure Intermediate CA (ICA) for service TLS.
Workload and Device CAs are reserved architectural roles. Device identity
currently uses the existing device authentication flows.

## Profiles and identity

| Role | Example name | Key and certificate profile | Default validity |
| --- | --- | --- | --- |
| Root CA | `dBmap-root-ca-1` | ECDSA P-384 and SHA-384, CA path length 1, certificate and CRL signing | 30 calendar years |
| Infrastructure ICA | `dBmap-ica-1-1` | ECDSA P-384 and SHA-384, CA path length 0, certificate and CRL signing | 5 calendar years |
| Infrastructure server | `hub.local` | ECDSA P-384 key and SHA-384, TLS server EKU, digital signature usage, explicitly approved DNS/IP SANs | 180 days |

Begin leaf renewal 60 days before expiry. Plan operational retirement of a Root
CA after 15–20 years, or earlier when security requires. The initial root
service cutoff in the tool is year 20. Use `cutoff --at <UTC-ISO>` to advance
that date and `cutoff --issuance-only --at <UTC-ISO>` to stop signing earlier
while existing certificates remain in their authorized serving window.
Issuance rejects requests outside the issuer certificate and service lifetime
or after the issuer's signing cutoff. Shortening a cutoff requires reviewing
already-issued certificates and coordinating replacement or distrust. The
configured cutoff controls future issuance and CRL validity. It does not change
previously issued X.509 data or the contents of deployed trust stores.

ICA names encode the root generation and the issuer generation, for example
`dBmap-ica-1-2` and `dBmap-ica-2-1`. The workspace records environment, mode,
role and CA name. Use certificate SHA-256 fingerprints, SPKI SHA-256 key
identifiers and issuer/serial pairs to identify artifacts. Common Name alone
does not identify a trusted CA. Use the approved Root fingerprint when
activating an ICA, independently of the files delivered with its certificate.

## Workstation and ceremony

Use Python 3.11+, OpenSSL with EC, Ed25519 and X.509/CRL support, and GnuPG
with loopback pinentry. Run on a dedicated Linux offline workstation using
verified packages, operator-confirmed UTC, and encrypted owner-only volumes.
Plain CA state includes private keys and requires operating-system and
physical controls. Use separate root and issuer workspaces and custody.
Power off or unmount root storage before ordinary issuer work. Keep CA
workspaces outside this checkout, Hub volumes, automation and firmware
builders. Use a private, canonical parent directory. Use encrypted swap or
disable swap where decrypted validation data is handled in `/dev/shm`.

Before a production ceremony, approve the environment ID, operator and
witness, machine and toolchain integrity, entropy and clock, generation names,
P-384 client compatibility, custody, backup recipients and recovery rehearsal.
Use one active writer per CA. Each production operation requires an
interactive confirmation containing the exact environment and CA identity.
Use a separately reviewed SAN list and CSR provenance for every leaf.
Transfer public CSRs, certificates and CRLs using inspected removable media.
Authenticate transferred artifacts against the approved request and recorded
fingerprints. Public exports are staged files for the operator. They do not
install certificates into services or distribute device trust updates.

## Automated qualification and guided training

From the repository root, choose one of the following workflows.

```bash
python3 scripts/pki/lab.py automated
python3 scripts/pki/lab.py guided
```

**Automated qualification** runs the full exercise and prompts once for the
Lab backup passphrase and its confirmation. **Guided training** requires a
terminal and asks before each command or verification. It displays the
resolved arguments, filesystem effects and expected results, then pauses
at the end of each major stage for inspection. You can stop at any prompt.
Both workflows print the workspace up front and retain it on completion,
failure or operator stop. By default, a unique owner-only directory is
created under `${XDG_STATE_HOME:-$HOME/.local/state}/dbmap/pki-qualification/`.
Use `--workspace /absolute/new/path` to choose another new directory outside
the repository. The chosen directory must not already exist. `--resume`
continues to require the exact existing workspace path. Workspaces are not
deleted automatically; verify any retained copies before cleanup. These
workflows cannot operate on an existing Lab or a production CA.

The exercise checks same-root Intermediate CA replacement, rejection of a
wrong hostname and an expired leaf, and CRL enforcement against the original
issuer while a healthy sibling remains valid. It also checks encrypted backup,
restore of both the replacement ICA and Root CA, and signed audit export.
The recovered Lab root issues a new ICA using its restored serial counter.
Verify that certificate against the original root exported before recovery.
The Lab checks P-384 keys and SHA-384 signatures for CSRs, certificates and
CRLs and records algorithms and recovery evidence in the summary. Existing
P-256 Lab leaf artifacts are outside this policy and will fail profile
verification. Use a fresh Lab to qualify the approved baseline.
These are local OpenSSL checks. Consumer
support for CRLs and on-device TLS behavior requires separate qualification.

The summary is in `result.json`. The `pki/root` and `pki/issuer`
directories contain the original private CA state. `replacement-issuer`
and `restored-issuer` also contain CA signing keys, and `service/server.key`
is the private TLS key. The public exports include the service chains,
trust anchors and CRLs. The retained encrypted backup is
`replacement-backup.gpg`. Use the passphrase you entered and the checkpoint
in `backup-checkpoint.txt` to verify it. The root archive and checkpoint are
`root-backup.gpg` and `root-backup-checkpoint.txt`. The workspace
`recovered-root` contains a copy of the root signing key and requires the same
protection as the original. The passphrase is kept in memory
during the exercise and is not saved. `audit-export` contains restricted
operator evidence and a public signature verification key.

Use the read-only inspector for a concise path and permission view. Snapshot
paths are current at inspection time and can change after any state-changing
command. Inside each CA workspace the current snapshot contains the keys,
certificates, certificate index, CRL state and audit journal.

The retained list includes the top-level `pki` directory. It contains two
CA workspaces, `root` and `issuer`. Set `lab_pki` to the exact retained path
ending in `/pki`, then append `/root` once. The root inventory records ICA
revocations. Use `/issuer` for revocations of leaves issued by the original ICA.

```bash
lab_pki=/exact/retained/qualification/workspace/pki
python3 scripts/pki_inspect.py layout "$lab_pki/root"
python3 scripts/pki_inspect.py revoked "$lab_pki/root"
python3 scripts/pki_inspect.py revoked "$lab_pki/issuer"
```

Set `lab_pki` to the printed persistent workspace's `pki` directory. The
`revoked` command only lists existing revocations.

After inspection, you can use the manual, confirmation-gated `lab-destroy`
command described below for the nested `pki` directory. Use the environment
printed by `status` for that Lab. The outer exercise directory also contains
the replacement issuer, isolated restore, service key and exports. Review
and dispose of that directory under your local media-handling procedure.
Neither Lab workflow destroys it automatically. For **manual production
operations**, use the individual commands below with your approved offline
ceremony and independently verify each transfer and operation.

## Start inspection from a workspace

```bash
python3 scripts/pki_inspect.py overview "$lab_pki"
python3 scripts/pki_inspect.py overview "$lab_pki/root"
python3 scripts/pki_inspect.py verify-state "$lab_pki/root"
```

The inspector defaults to concise human-readable output (`--brief`). Use
`--details` for technical metadata. Pass `--json` for
automation. It is accepted before or after the subcommand and returns the
same result fields as the earlier JSON output. Verification failures still
return a nonzero exit code and report the reason on standard error.

```bash
python3 scripts/pki_inspect.py overview "$lab_pki/root" --json
```

The first command accepts either the retained Lab directory or its nested
`pki` directory. It locates CA workspaces and known Lab exports and prints
verification commands with resolved artifact paths. A single CA overview
shows its active snapshot, root or parent certificate, SHA-256 certificate
and SPKI fingerprints, key and signature algorithms, validity, audit
public-key file hash, audit head and backup checkpoints recorded by that
signer. It also shows CRL signature and dates when a CRL exists, with
commands for full issuance and revocation inventory. The `current` file is
a pointer to private state. Pass the parent CA workspace for inspection.

Use the command that matches the evidence you want:

| Command | Input and independent trust requirement |
| --- | --- |
| `verify-state` | Accepts a CA workspace and checks its internal keys, certificates, counters, CRLs and audit journal. It does not establish trust in that CA. |
| `verify` | Accepts a PEM certificate, such as an exported `issued.pem`. For a leaf, pass the issuing ICA PEM via `--chain` and the expected service name via `--dns` or `--ip`. The chain is supplied for path building. Pass approved roots as `--anchors`. |
| `verify-audit` | Accepts the directory created by `export-audit`, which contains `manifest.json`, `manifest.sig`, `audit.jsonl` and `audit-public.pem`. Pass the independently recorded audit public-key file hash as `--audit-key-sha256`. |
| `verify-backup` | Accepts the encrypted archive and prompts for its passphrase. Pass the independently recorded checkpoint for that exact backup as `--checkpoint`. |

For a certificate, obtain the approved root PEM from trusted custody or
compare its SHA-256 certificate fingerprint to the approved ceremony record
using `pki_inspect.py certificate ROOT_PEM`. A Lab export's `anchors.pem` is a
candidate until you have made that comparison. For a bundle, establish trust
for every anchor before passing it. The SPKI fingerprint identifies the key,
while the certificate fingerprint identifies the complete certificate.

For audit verification, record `audit.public_key_file_sha256` from the
original signer workspace's overview during a trusted ceremony, or retrieve
it later from independent custody. It is the SHA-256 hash of the exact
`audit-public.pem` file. In the full Lab, the audit export is signed by
the restored replacement issuer, so the trusted original replacement
issuer is the reference for that key. Do not copy the expected hash from
the export you are checking. Verification checks the signature and the
exported journal. Compare its sequence and checkpoint against earlier
accepted records to detect stale or replayed exports.

For a backup, record the checkpoint emitted when that archive is created
along with the archive name in independent custody. A trusted signer
overview lists its successful backup checkpoints and timestamps for
reconciliation. The current audit head usually changes after backup and
cannot substitute for that archive's checkpoint. Full Lab runs also retain
checkpoint text files alongside the backups for rehearsal. Treat these
as convenience copies and retain the approved checkpoint independently in
an actual recovery. If the approved fingerprint or checkpoint is missing,
retrieve it from the custodian before checking the artifact.

## Manual Lab commands

Use a fresh private directory and an environment ID beginning with `lab-`.
Lab state has independent keys, certificate indexes, serials, CRLs and audit
journals. It does not require production state.

```bash
umask 077
lab_parent=$(mktemp -d)
lab="$lab_parent/pki"
offline=(python3 scripts/pki/offline.py --mode lab --environment lab-training --operator operator-1)
inspect=(python3 scripts/pki_inspect.py)

"${offline[@]}" --workspace "$lab" lab-init
"${inspect[@]}" status "$lab/root"
"${inspect[@]}" verify-state "$lab/issuer"
"${offline[@]}" --workspace "$lab/root" export "$lab_parent/root-public"
```

The default Lab root, ICA and leaf validity is 30, 15 and 7 days respectively.
Use `lab-init --root-days 10 --ica-days 5` and `issue-leaf --days 1` for a
shorter exercise. For expiration verification use `verify --at UNIX_SECONDS`
so the verifier alone uses the simulated time. Rollover exercises can create
additional CA workspaces with `init-root` and `init-issuer` in Lab mode.
Use the separate ceremony workflow below to issue and activate their CA
certificates. Export any exercise artifacts you wish to keep to a separate
private directory and then use `lab-destroy` against the original Lab path.
Destruction requires an exact interactive confirmation. It removes the
marked disposable environment and does not securely erase underlying media.

## Routine offline commands

For a standalone ICA, `init-issuer --ca dBmap-ica-1-1` creates the key and
request on the ICA workstation. Export `request.pem` and transfer it to the
offline root. On the root, run `issue-ica --name dBmap-ica-1-1 --csr REQUEST`,
then `export DIRECTORY --serial SERIAL`. On the ICA workstation, run
`activate-issuer --certificate ISSUED_PEM --anchor ROOT_PEM
--anchor-fingerprint APPROVED_SHA256`. For an approved new hierarchy, the
root workspace is created separately using `init-root --ca dBmap-root-ca-1`
in production mode. Record its fingerprint and audit signer identity with
the witnesses before transfer. The production ceremony and activation
require deployment-specific authorization.

Generate leaf keys and CSRs at the service owner. Provide the public CSR to
the issuer. The sample below uses a Lab CSR and keeps its service key outside
both CA workspaces.

```bash
openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:secp384r1 -sha384 \
  -noenc -subj /CN=hub.local -keyout "$lab_parent/server.key" -out "$lab_parent/server.csr"
"${offline[@]}" --workspace "$lab/issuer" issue-leaf \
  --csr "$lab_parent/server.csr" --san DNS:hub.local --san DNS:nginx
# Use the returned serial, 01 for the first leaf in a fresh issuer.
"${offline[@]}" --workspace "$lab/issuer" export "$lab_parent/server-public" --serial 01
"${inspect[@]}" certificate "$lab_parent/server-public/issued.pem" --profile leaf
"${inspect[@]}" verify "$lab_parent/server-public/issued.pem" \
  --anchors "$lab_parent/server-public/anchors.pem" \
  --chain "$lab_parent/server-public/ca.pem" --dns hub.local
"${inspect[@]}" issued "$lab/issuer"
"${offline[@]}" --workspace "$lab/issuer" revoke 01 --reason keyCompromise
"${offline[@]}" --workspace "$lab/issuer" crl
"${inspect[@]}" revoked "$lab/issuer"
```

`export --additional-anchor ROOT_PEM` can include a second full root in the
public anchor bundle. For leaves, `chain.pem` contains leaf then ICA.
`anchors.pem` contains full root certificates. `crl.pem` is the latest CRL
from the selected CA, when generated. To test enforcement over a two-tier
chain, supply both current issuer CRLs in one PEM file to `verify --crls`.
Publish CRLs before their next update under the operator's release
procedure. The default CRL validity is seven days, capped by the CA service
cutoff. A CRL is enforced only by a consumer configured to check it. Current
EAR private TLS does not consume those CRLs. A compromised ICA requires
effective consumer distrust while retaining any healthy sibling under the
same root. An emergency root incident requires removal of its anchor from
relying parties independently of that root.

## CA state generations

A workspace is a stable directory. Its owner-only `current` file contains
the ID of the active snapshot, a 32-character directory name. Use
`scripts/pki_inspect.py layout WORKSPACE` to see the pointer, active
directory and any inactive entries. The snapshot ID is local storage
metadata and does not change the CA name, generation suffix, fingerprint or
key. Always pass the workspace path to the operator tools.

Each mutation takes an exclusive workspace lock, makes a complete private
copy in a temporary transaction directory and operates on that copy.
Successful commit flushes the state and directories, renames the staged
copy to its snapshot ID, then atomically replaces and flushes `current`.
Readers take a shared lock and resolve the pointer. A failure before
publication leaves the old snapshot selected. A crash after publication
can leave both directories present while `current` selects the committed
one. Some export or backup operations commit more than one revision to
record preparation and outcome. If publication was interrupted, reconcile
the external artifact and audit journal before repeating the operation.

The copy contains CA and audit private keys. On a normal commit, the tool
removes older numbered snapshot directories after publishing the pointer.
Normal staging cleanup removes its temporary directory. Power loss or a
failed cleanup can leave inactive numbered snapshots, transaction
directories or pointer files. Treat all remnants as sensitive. Inspect the
active pointer and verify state before disposing of inactive material under
the offline media policy. Removal is filesystem unlinking, without secure
erasure guarantees. The backup captures the complete selected snapshot,
including keys, CA databases, counters, CRLs, profiles and audit journal.
It excludes inactive generations, abandoned staging files and public
exports stored elsewhere.

Snapshot replacement provides local atomicity and serialization. A snapshot
ID is not a monotonic counter, and the filesystem does not prevent an
authorized writer from reinstating an older copy. Independently retained
audit checkpoints and serial/CRL records are the rollback evidence.
Operators must reconcile those records before operational restore.

## Backup, restore and audit

```bash
"${offline[@]}" --workspace "$lab/issuer" backup "$lab_parent/issuer.gpg"
# Record the checkpoint printed by backup in independent custody.
"${inspect[@]}" verify-backup "$lab_parent/issuer.gpg" --checkpoint APPROVED_CHECKPOINT
"${offline[@]}" --workspace "$lab_parent/restored-issuer" restore \
  "$lab_parent/issuer.gpg" --checkpoint APPROVED_CHECKPOINT
"${inspect[@]}" verify-state "$lab_parent/restored-issuer"
"${offline[@]}" --workspace "$lab/issuer" export-audit "$lab_parent/audit"
"${inspect[@]}" verify-audit "$lab_parent/audit" --audit-key-sha256 TRUSTED_AUDIT_KEY_SHA256
```

Backup takes a locked snapshot that includes keys, profiles, issued and
revoked state, serial/CRL counters, certificates, and the audit journal. A
GnuPG symmetric encrypted archive uses a separately managed high-entropy
passphrase. Keep at least two encrypted copies in geographically separated
custody and retain the passphrase recovery procedure and checkpoint
independently. Keep workstation/toolchain information, ceremony custody
records and any external manifests with the recovery runbook. Reconcile
against the latest separately retained checkpoint and issue/CRL inventory.
Verify in isolation before restoring to a new owner-only directory.
Disable the former signer before activating a restored copy. Restoring an
older authenticated backup by itself cannot prevent serial or CRL number
reuse across two independent machines.

Sensitive work on a matched workspace is serialized and recorded in a
hash-linked JSON Lines journal. It records actor, UTC time, CA/environment,
operation and outcome without private keys or backup passphrases. For
backup and exports the output uses the recorded prepared checkpoint.
A subsequent journal entry records successful publication. An interrupted
publication can leave a prepared checkpoint or a partial public export.
Reconcile the filesystem and the journal before retrying to a new destination.
A failed initialization, unknown workspace or mismatched environment has no
trusted target journal; retain these failures in the operator ceremony record.

The audit exporter signs a manifest with a dedicated offline Ed25519 key.
Pin the audit key SHA-256 from the authenticated ceremony record and retain
checkpoints independently to detect replay, gaps or truncation. Verify and
quarantine untrusted exports before import. SP Security owns audit semantics
and provenance. SP Operations can consume derived status. The command-line
verifier checks one signed export and its journal, while the receiving
process is responsible for comparing it to prior accepted checkpoints.


## Root CA disaster recovery on a second machine

1. On a separate approved offline machine, prepare the verified toolchain,
   owner-only encrypted workspace and trusted time. Bring the encrypted
   Root CA backup, separate passphrase access, the latest independently
   held checkpoint, original Root certificate and recorded certificate and
   SPKI fingerprints. Bring the last confirmed issuance inventory and
   latest published CRL number and validity as independently held records.
   Access to the former workstation or original CA state is unnecessary.
2. Run `scripts/pki_inspect.py verify-backup ARCHIVE --checkpoint CHECKPOINT`.
   Verification-only recovery checks the decrypted snapshot in restricted
   temporary storage and creates no usable CA workspace. Compare the
   certificate and SPKI fingerprints, issued and revoked entries, next
   serial, CRL number and dates, and audit continuity against your independent
   records. Match the latest approved checkpoint. An older valid backup can
   still contain obsolete counters or a stale CRL.
3. For operational recovery, establish that the former signer is deactivated
   and its storage or key access is under custodian control. Record the
   authorization and single active writer before running the existing
   confirmation-gated `restore` command into a new workspace for the same
   environment and mode. Retain the restore audit event and run
   `verify-state` again. The restore checks archive integrity, internal
   counters and the supplied checkpoint. Separate workspaces or machines
   have independent locks. The tool cannot fence the old signer, detect
   all divergent copies or determine whether the supplied checkpoint or
   backed-up CRL is the most recently distributed.
4. In a Lab exercise, generate a fresh ICA CSR, issue from the recovered
   Root CA and verify the resulting certificate with the independently
   retained original Root certificate. Confirm the new ICA consumed the
   expected next serial. In an authorized operational recovery, reconcile
   issued serials and revocations and handle stale CRLs before resuming
   signing or publishing. Stop if the authoritative counters or revocation
   history cannot be established. Merely having a working private key is
   insufficient to resume operation.

## Production storage guard and ICA finalization

Use two independently encrypted Root copies for geographic recovery. The
primary device also carries the separately encrypted ICA. Keep Root closed
during ICA administration. Root operations require all non-loopback network
interfaces down. Routine ICA operations run locally under the designated
account on the trusted laptop and may coexist with outbound SSH. Keep SSH
agent and port forwarding disabled. The deployment host receives public
service artifacts through the approved transfer procedure.

Have the storage custodian install a root-owned registry file, with
root-owned, non-writable parent directories for operators. Configure the
actual device identities after qualification. This example shows the schema.

```json
{
  "environment": "prod-sp",
  "ca": "dBmap-ica-1-1",
  "role": "ica",
  "access": "active",
  "mount": "/run/sp-pki/primary/ica",
  "mapper": "sp-pki-primary-ica",
  "device_id": "usb-APPROVED_SERIAL-part2",
  "partition_uuid": "REPLACE_WITH_PARTUUID",
  "luks_uuid": "REPLACE_WITH_LUKS_UUID",
  "filesystem_uuid": "REPLACE_WITH_EXT4_UUID",
  "records": "/secure/recovery-records/ica",
  "fingerprint": "REPLACE_WITH_APPROVED_CA_CERTIFICATE_SHA256",
  "audit_key_sha256": "REPLACE_WITH_APPROVED_AUDIT_PUBLIC_KEY_FILE_SHA256"
}
```

Record the exact partition names under `/dev/disk/by-id` and
`/dev/disk/by-partuuid`, the LUKS2 UUID, and the ext4 UUID independently of
the device. Only the active signer gets an active registry. Use a separate
registry for offline Root work. The certificate and audit key pins are
recorded at the ceremony. For an empty workspace omit the pins until the CA or ICA is activated. Enroll
missing pins with the controlled helper only after comparing the displayed
certificate and audit-key hashes with independent ceremony records:

```bash
registry=/etc/sp-pki/primary-ica.json
operator=$(id -un)
expected=$(sha256sum "$registry" | cut -d' ' -f1)
fingerprint=REPLACE_WITH_CA_SHA256_FROM_INDEPENDENT_RECORD
audit_key_sha256=REPLACE_WITH_AUDIT_KEY_SHA256_FROM_INDEPENDENT_RECORD
sudo python3 scripts/pki/registry_pins.py "$registry" \
  --expected-sha256 "$expected" \
  --fingerprint "$fingerprint" \
  --audit-key-sha256 "$audit_key_sha256" \
  --operator "$operator"
```

For ICA enrollment, first verify its certificate against the independently
pinned Root and obtain the audit-key hash from its separate trusted ceremony
record. Root enrollment records the Root certificate and audit signer
identities witnessed at the offline Root ceremony. The helper requires
interactive approval, changes only missing pins, and records the enrollment
in the registry. Matching pins are left untouched; any conflicting existing
pin is rejected. This helper is not a CA identity replacement operation.
The unmounted path must be a root-owned empty mountpoint that the operator
cannot write to. The mounted filesystem must be ext4 with
`rw,nodev,nosuid,noexec` and the CA workspace must be an owner-only direct
child named after the CA. Authorize the designated operator to mount and unmount the approved target
through sudo, and to unlock and lock the partition through UDisks. The
runner verifies that the registered mapper has no mounts after normal
`sudo umount` before it requests UDisks lock. Errors include the command
diagnostic and retry guidance.
Qualify both operations on the actual laptop and device before production
use. Do not use forced/lazy unmount or run the CA tools as root while a
session is active.

Keep `records` in a separately protected owner-only location, outside both
the USB workspace and the batch directory. Retain the signed receipts
independently with the recovery custodian. Install the latest independently
held receipt set before recovery. The tools can compare local evidence only
with the records supplied to them.

```bash
ica=(python3 scripts/pki/offline.py --mode production --environment prod-sp
     --operator operator-1 --storage /etc/sp-pki/primary-ica.json
     --workspace /run/sp-pki/primary/ica/dBmap-ica-1-1)

"${ica[@]}" issue-leaf --csr /secure/intake/hub.csr --san DNS:hub.example.internal
# Use the serial printed by issuance and a new path in a private batch parent.
"${ica[@]}" finalize --batch /secure/pki-batches/request-123 --serial 01
```

Finalize verifies the committed snapshot, builds staged exports, encrypts
the complete ICA backup with an independent passphrase and verifies the
archive by decrypting it locally. It signs receipt evidence, puts a verified
receipt in the independent records directory, unmounts and locks the ICA,
and makes the batch's `release` directory available only after the mapper
is closed. The encrypted archive remains under `sealed`. Distribute only
the selected public service directory and any separately approved audit
export. Keep the receipt and sealed archive under their custody rules. For
a CRL-only release, generate the CRL and omit `--serial`. Repeat
`--serial` for several approved existing leaves. Generate a fresh CRL
before finalizing a batch containing pending revocations.

If interrupted, repeat the same finalize command with the same batch and
serials. A sealed batch is verified against its signed digests and can
resume after unmount or lock without decrypting again. Do not run issuance
or revocation again. While a sealed batch is pending, the guard rejects
further mutation. If pre-seal validation fails, correct the cause and retry
the same batch. If a hard interruption left a pending marker before sealing,
resume that batch. Stop and reconcile if its state or receipt diverges.
Failed finalization cannot promote staging material to release. Protect any
abandoned staging files until a custodian can dispose of them. Use
`--json` before the subcommand for machine-readable status.

Transfer the ciphertext separately when the approved backup destination
is available. Use an authorized, already mounted backup store that supports
atomic hard links. The command checks the explicit mountpoint before
writing. Qualify the mount and destination independently.

```bash
"${ica[@]}" transfer-backup --batch /secure/pki-batches/request-123 \
  --destination-mount /secure/backup-store \
  --destination /secure/backup-store/request-123.gpg
```

The transfer checks the destination digest, refuses to overwrite a different
object, and records completion or failure without affecting the release.
Until transferred, the batch reports pending. Retry an interrupted
transfer with the same destination. The initial local archive must be
retained independently of the USB even when external storage is unavailable.

For a production ICA restore, obtain the latest verified archive and
independently retained signed receipt. Compare the receipt with the
published CRL and issuance high-water marks before restore. Disconnect and
quarantine the previous signer and have a custodian approve the replacement
registry as active. Run the existing `restore` command with the approved
checkpoint and `--retired-signer PREVIOUS_PARTUUID` for the previous
partition. The tool rejects stale checkpoints, mismatched archive or
snapshot digests, divergent journal lineage and a retired device still
present locally. After verifying the restored state, reconcile CRL
freshness and publish current revocation data before resuming when required.
The local guard cannot fence a device on another host. Physical custody and
retirement confirmation remain necessary. Root recovery uses its separately
held checkpoints and physical media verification.

## Qualify production operations with disposable Lab certificates

Keep using `lab.py automated` or `lab.py guided` for the regular Lab. The
production-operations qualifications use the same guarded administrative
entry points, signer, finalize, backup, transfer and recovery code with
short Lab certificate profiles. They do not authorize a production ceremony.

From the repository root, run the simulated cases with a Python environment
that has pytest and access to a local GnuPG agent.

```bash
hub/.venv/bin/python scripts/pki/lab.py production-simulated
hub/.venv/bin/python scripts/pki/lab.py production-simulated --json
```

The runner retains `result.json`, pytest output, JUnit and test
workspaces. Checks show PASS, FAIL or NOT TESTED. The simulation injects
device and mount observations, interruption and transfer faults, and runs
real CA operations on disposable state. It cannot qualify a USB device,
independent passphrases, a live SSH session or a second machine.

### Prepare and identify dedicated test media

Follow the [operator quick start](./pki-quick-start.md#2-plan-without-writing)
for dependencies, read-only preflight and the confirmation-gated
`prepare_usb.py` command. The preparation tool creates and verifies
empty storage only. It refuses previously encrypted or protected media
and does not open or create CA state. Root CA operations still require
all non-loopback interfaces down.

For separately prepared media, use the following registry requirements.

For each partition, prepare a root-owned registry using the production
schema above with these differences:

- Use `access` of `qualification` and the same unique environment starting
  with `lab-ops-` for both registries. Keep the standard CA generation
  names within that separate Lab environment. Use the prepared partition's
  actual USB by-id link, PARTUUID, LUKS2 UUID, ext4 UUID, mount and mapper.
- Set `label` to the actual ext4 label. Use distinct labels such as
  `dbmap-lab-root` and `dbmap-lab-ica`. A promotion partition can use
  `dbmap-lab-recov`. The real guard checks these labels.
- Use root-owned, operator-unwritable mount placeholders and a dedicated
  owner-only Lab records directory outside the USB. During preparation,
  after verifying the live mount, make the mounted ext4 root writable only
  by the designated CA account. Keep the unmounted placeholder root-owned.
  Omit the certificate and audit pins for fresh state. The guided run
  displays the witnessed Root and ICA identities and offers explicit
  enrollment only for missing pins. Keep Root and ICA mappings separate.

### Run physical qualification

```bash
python3 scripts/pki/lab.py production-usb --device "$usb" \
  --root-storage /etc/sp-pki/lab-root.json \
  --ica-storage /etc/sp-pki/lab-ica.json
```

Optionally add `--backup-mount /absolute/test-backup-mount` for a prepared,
authorized writable mount with an owner-only root and hard-link support.
Omit it to exercise the pending transfer status. Add `--json` for the
final machine-readable report on stdout. Guidance remains on stderr.

Follow the guided storage prompt. It names the environment, volume role,
and optional non-secret registry `credential_ref` before invoking UDisks
unlock. It validates the cleartext mapping before invoking the authorized
mount and rechecks the verified mount before any CA operation. Record
the mapper name actually created by the workstation and qualify normal
unmount and lock with the local policy. Unlock ICA to prepare
its CSR, then close it. Bring every non-loopback interface down before
opening Root. The guard checks this on Root operations. After signing the
ICA and closing Root, you may reconnect and open an approved outbound SSH
session in another local terminal with agent and port forwarding disabled.
The Lab checks for a locally visible established SSH client around ICA
issuance. Unobservable or absent SSH is reported as NOT TESTED. Complete
the Root and ICA pin enrollment decisions, issue a pair of disposable leaves, revoke one, generate
the CRL and finalize the other. The runner repeats finalize after locking,
compares the encrypted backup against the pre-finalize counters, and uses
the original Root export and pinned audit key for independent verification.
Transfer is optional and separate. The report lists any physical scenarios
that were not exercised.

A lock or transfer failure leaves the reports and the batch in place. Use
the exact printed `offline.py` finalize command with the same batch and
serial, or the transfer command with the same destination. Do not reissue
or revoke to retry a batch. For a guided stop, retry the same qualification or recovery command with
`--resume --workspace RETAINED_RUN` and the same device, registries and inputs.
The private journal skips recorded CA operations. If a non-repeatable
command was interrupted mid-operation, the runner refuses automatic replay.
Inspect the audit and committed state and continue with reviewed individual
commands. If termination left an open mount, close the registered volume
before resuming. If the ICA request export was journaled and its volume is
already locked, resume verifies the locked state and records the close
without reopening the ICA. A fresh qualification run refuses existing CA state.
The registry reference is only a lookup label. It does not change the LUKS
credential, encryption keys, identity pins, or Root offline requirement.

### Witnessed second-machine ICA recovery

On an independently identified approved workstation, install the same
verified toolchain and a **different disposable** replacement USB
partition with its own encryption. Disconnect and quarantine the original
Lab signer. Deliver the encrypted ICA archive separately from the
independently retained signed receipt set, Root certificate and recovery
passphrase. The custodian verifies the receipt pins and latest checkpoint,
compares counters with published Lab state, records the previous partition
as retired and approves the replacement registry. Fill the registry's
certificate and audit key pins and point it at the independently populated
records directory. Use an empty replacement filesystem with a Lab label.

```bash
replacement_usb=/dev/disk/by-id/usb-REPLACE_WITH_EXACT_RECOVERY_DEVICE_ID
python3 scripts/pki/lab.py production-usb --device "$replacement_usb" \
  --recovery-storage /etc/sp-pki/lab-ica-recovery.json \
  --archive /secure/recovery-intake/ica-backup.gpg \
  --recovery-anchor /secure/trusted-lab-root/ca.pem \
  --retired-signer PREVIOUS_LAB_PARTUUID
```

The recovery run verifies the archive against the independent receipt,
restores using the same single-signer guard, issues from the preserved next
serial, finalizes and verifies the recovered leaf against the original
Root. The tool cannot identify the witness or prove the machine is
independent. The witness records host and media identity, old signer
quarantine, verified checkpoint, next serial and CRL counter, successful
original-root verification and final mapper lock beside the retained
report. With separate disposable fixtures, repeat verification with an
older archive/checkpoint and a divergent receipt/state. Rejection is
expected before authorizing a new signing operation.

For cleanup, close and retain any evidence needed first. To remove an
individual mounted **qualification** CA workspace, use its printed
`offline.py` invocation with `--mode lab --qualify-storage` and replace
the operation and its arguments with `cleanup-lab-storage`. The command
checks the mount and Lab identity and requires the exact typed challenge.
It removes the verified workspace only. Disconnect networking for Root
cleanup, then unmount and lock the media. Review the separate report and
backup directories before disposing of local Lab artifacts under the
approved test-media procedure. Workspace removal is not secure erase.
