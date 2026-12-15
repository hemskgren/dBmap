"""Offline encrypted backup handling and CA-state verification."""

import json
import subprocess
import sys
import tempfile
from datetime import datetime

from . import ca, interactive, state


def gpg(data, passphrase, decrypt=False):
    if len(data) > state.MAX_BACKUP:
        raise ValueError("Backup exceeds supported size")
    # Keep passphrase on stdin and data in an owner-only file descriptor, never in argv.
    with tempfile.TemporaryDirectory(prefix="dbmap-pki-gpg-") as home, tempfile.TemporaryFile(dir="/dev/shm") as source:
        source.write(data)
        source.seek(0)
        command = ["gpg", "--no-options", "--homedir", home, "--batch", "--no-tty",
                   "--no-symkey-cache", "--max-output", str(state.MAX_BACKUP),
                   "--pinentry-mode", "loopback", "--passphrase-fd", "0", "--output", "-"]
        command += ["--decrypt"] if decrypt else ["--symmetric", "--cipher-algo", "AES256"]
        command += [f"/proc/self/fd/{source.fileno()}"]
        try:
            result = subprocess.run(
                command, input=(passphrase + "\n").encode(), stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, pass_fds=(source.fileno(),), check=False,
            )
        finally:
            subprocess.run(
                ["gpgconf", "--homedir", home, "--kill", "gpg-agent"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
            )
        if result.returncode:
            raise ValueError("Backup encryption or authentication failed")
        if len(result.stdout) > state.MAX_BACKUP:
            raise ValueError("Backup exceeds supported size")
        return result.stdout


def password(confirm_password=False):
    print("Use the encrypted CA backup passphrase. Input is hidden. "
          "Press Enter on an empty line or Ctrl-C to cancel.", file=sys.stderr)
    while True:
        value = interactive.hidden_input("Backup passphrase: ")
        if not value:
            raise interactive.Cancelled("Operator cancelled at the backup passphrase prompt")
        if not confirm_password:
            return value
        repeated = interactive.hidden_input("Repeat backup passphrase: ")
        if not repeated:
            raise interactive.Cancelled("Operator cancelled at the backup passphrase prompt")
        if value == repeated:
            return value
        print("Backup passphrases did not match. Re-enter both entries.", file=sys.stderr)


def validate_snapshot(snapshot):
    settings = state.metadata(snapshot)
    sequence, head = state.audit_head(snapshot)
    if sequence < 1:
        raise ValueError("Backup does not contain a complete audit journal")
    if (snapshot / "openssl.cnf").read_text() != ca.CA_CONFIG:
        raise ValueError("Unexpected CA configuration")
    for filename in ("serial", "crlnumber"):
        if not ca.SERIAL.fullmatch((snapshot / filename).read_text().strip()):
            raise ValueError("Invalid serial state")
    ca_public = state.run("openssl", "pkey", "-in", "key.pem", "-pubout", cwd=snapshot)
    request = (snapshot / "request.pem").read_bytes()
    csr = ca.csr_info(request, settings["role"])
    if ca_public != state.run("openssl", "req", "-pubkey", "-noout", data=request):
        raise ValueError("CA private key and CSR do not match")
    audit_public = state.run("openssl", "pkey", "-in", "audit-key.pem", "-pubout", cwd=snapshot)
    if audit_public != (snapshot / "audit-public.pem").read_bytes():
        raise ValueError("Audit private and public keys do not match")
    certificate = snapshot / "ca.pem"
    parent = snapshot / "parent.pem"
    info = None
    if certificate.exists():
        ca.inspect_profile(certificate.read_bytes(), settings["role"])
        cert_public = state.run("openssl", "x509", "-in", str(certificate), "-pubkey", "-noout")
        if cert_public != ca_public:
            raise ValueError("CA private key and certificate do not match")
        info = ca.cert_info(certificate.read_bytes())
        issuer_time = int(datetime.fromisoformat(info["notBefore"]).timestamp())
        ca.verify(certificate, parent if parent.exists() else certificate, at=issuer_time)
    rows = ca.inventory(snapshot)
    serials = [row["serial"] for row in rows]
    stored = {path.stem for path in (snapshot / "issued").glob("*.pem")}
    upcoming = int((snapshot / "serial").read_text(), 16)
    if set(serials) != stored or len(serials) != len(stored) or any(
        int(item, 16) >= upcoming for item in serials
    ):
        raise ValueError("Issued certificate index or serial counter is inconsistent")
    for item in rows:
        issued = snapshot / "issued" / f"{item['serial']}.pem"
        leaf = settings["role"] == "ica"
        ca.inspect_profile(issued.read_bytes(), "leaf" if leaf else "ica")
        ca.verify(issued, parent if leaf else certificate, certificate if leaf else None,
                  at=int(datetime.fromisoformat(item["notBefore"]).timestamp()), server=leaf)
    crl = snapshot / "crl.pem"
    crl_data = ca.crl_info(crl, certificate) if crl.exists() else None
    next_crl = (snapshot / "crlnumber").read_text().strip()
    if crl_data and int(crl_data["number"], 16) >= int(next_crl, 16):
        raise ValueError("CRL counter is inconsistent")
    for item in rows:
        item.pop("remaining_seconds")
    if info:
        info.pop("remaining_seconds")
    previous = json.loads((snapshot / "audit.jsonl").read_bytes().splitlines()[-1])
    return {"sequence": sequence, "checkpoint": head, "previous_checkpoint": previous["previous_sha256"],
            "state": {"certificate": info, "csr": csr, "issued": rows,
                      "next_serial": (snapshot / "serial").read_text().strip(),
                      "next_crl": next_crl, "crl": crl_data,
                      "index_sha256": state.digest((snapshot / "index").read_bytes())},
            **ca.issuer_details(snapshot)}
