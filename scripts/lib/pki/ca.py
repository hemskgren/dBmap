"""Offline CA issuance, revocation and verification."""

import re
import subprocess
from datetime import datetime, timedelta

from .profiles import (
    CA_CONFIG,
    UTC,
    extensions,
    now,
    openssl_date,
    sans,
    validity,
    years_after,
)
from .state import digest, encode, metadata, run

SERIAL = re.compile(r"[0-9A-F]{2,40}")


def cert_info(pem, cwd=None):
    info = run("openssl", "x509", "-noout", "-subject", "-issuer", "-serial",
               "-startdate", "-enddate", "-nameopt", "RFC2253", cwd=cwd, data=pem)
    result = dict(line.split("=", 1) for line in info.decode().splitlines())
    for field in ("notBefore", "notAfter"):
        result[field] = datetime.strptime(
            result[field], "%b %d %H:%M:%S %Y GMT",
        ).replace(tzinfo=UTC).isoformat()
    result["remaining_seconds"] = int((datetime.fromisoformat(result["notAfter"]) - now()).total_seconds())
    result["fingerprint_sha256"] = digest(run("openssl", "x509", "-outform", "DER", data=pem))
    public = run("openssl", "x509", "-pubkey", "-noout", data=pem)
    text = run("openssl", "x509", "-noout", "-text", data=pem).decode()
    for field, pattern in {
        "signature_algorithm": r"Signature Algorithm: (\S+)",
        "public_key_algorithm": r"Public Key Algorithm: (\S+)",
        "curve": r"ASN1 OID: (\S+)",
    }.items():
        match = re.search(pattern, text)
        if match:
            result[field] = match[1]
    result["spki_sha256"] = digest(run("openssl", "pkey", "-pubin", "-outform", "DER", data=public))
    return result


def one_pem(path, label):
    data = path.read_bytes()
    marker = f"-----BEGIN {label}-----".encode()
    end = f"-----END {label}-----".encode()
    if len(data) > 65536 or data.count(b"-----BEGIN ") != 1 or not data.strip().startswith(marker) \
            or not data.strip().endswith(end):
        raise ValueError(f"Expected exactly one PEM {label}")
    return data.strip() + b"\n"



class VerificationError(ValueError):
    def __init__(self, diagnostics):
        self.codes = tuple(int(code) for code in re.findall(r"^error (\d+) at ", diagnostics, re.MULTILINE))
        super().__init__(f"openssl verify failed (X.509 error codes: {self.codes or 'unavailable'})")


def verify(certificate, anchors, chain=None, at=None, dns=None, ip=None, crls=None, server=False):
    command = ["openssl", "verify", "-x509_strict", "-check_ss_sig", "-trusted", str(anchors)]
    if chain:
        command += ["-untrusted", str(chain)]
    if at is not None:
        command += ["-attime", str(at)]
    if server or dns or ip:
        command += ["-purpose", "sslserver"]
    if dns:
        command += ["-verify_hostname", dns]
    if ip:
        command += ["-verify_ip", ip]
    if crls:
        command += ["-CRLfile", str(crls), "-crl_check_all"]
    result = subprocess.run(
        [*command, str(certificate)], input=b"", capture_output=True, check=False,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "OPENSSL_CONF": "/dev/null"},
    )
    if result.returncode:
        raise VerificationError(result.stderr.decode(errors="replace"))


def init_ca(stage, args, role):
    match = re.fullmatch(r"dBmap-(root-ca)-(\d+)|dBmap-(ica)-(\d+)-(\d+)", args.ca)
    if not match or (role == "root") != bool(match.group(1)):
        raise ValueError("Invalid CA name for role")
    generations = [item for item in (match.group(2), match.group(4), match.group(5)) if item]
    if any(not re.fullmatch(r"[1-9][0-9]{0,8}", item) for item in generations):
        raise ValueError("CA generations must be positive integers without leading zeroes")
    (stage / "issued").mkdir()
    (stage / "index").touch()
    (stage / "index.attr").write_text("unique_subject = no\n")
    (stage / "serial").write_text("01\n")
    (stage / "crlnumber").write_text("01\n")
    (stage / "audit.jsonl").touch()
    (stage / "openssl.cnf").write_text(CA_CONFIG)
    run("openssl", "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:secp384r1",
        "-out", "key.pem", cwd=stage)
    run("openssl", "genpkey", "-algorithm", "ED25519", "-out", "audit-key.pem", cwd=stage)
    run("openssl", "pkey", "-in", "audit-key.pem", "-pubout", "-out", "audit-public.pem", cwd=stage)
    run("openssl", "req", "-new", "-key", "key.pem", "-sha384", "-subj", f"/CN={args.ca}",
        "-out", "request.pem", cwd=stage)
    state = {"version": 1, "environment": args.environment, "mode": args.mode, "ca": args.ca,
             "role": role, "created_at": now().isoformat(),
             "openssl_version": run("openssl", "version").decode().strip()}
    if role == "root":
        start = now()
        end = validity(role, args.mode, start, args.days)
        (stage / "profile.cnf").write_text(extensions(role))
        run("openssl", "ca", "-batch", "-selfsign", "-config", "openssl.cnf",
            "-extfile", "profile.cnf", "-extensions", "profile", "-in", "request.pem",
            "-notext", "-out", "ca.pem", "-startdate", openssl_date(start),
            "-enddate", openssl_date(end), cwd=stage)
        inspect_profile((stage / "ca.pem").read_bytes(), "root")
        verify(stage / "ca.pem", stage / "ca.pem")
        # Reserve the root serial without treating its self-signature as subordinate issuance.
        (stage / "issued" / "01.pem").unlink()
        (stage / "index").write_text("")
        state["service_cutoff"] = min(end, years_after(start, 20)).isoformat()
        state["issuance_cutoff"] = state["service_cutoff"]
    (stage / "state.json").write_bytes(encode(state))
    return issuer_details(stage)


def issuer_details(stage):
    state = metadata(stage)
    result = {"ca": state["ca"], "role": state["role"]}
    if (stage / "ca.pem").exists():
        info = cert_info((stage / "ca.pem").read_bytes())
        result["ca_fingerprint_sha256"] = info["fingerprint_sha256"]
    return result


def csr_info(pem, role):
    result = subprocess.run(
        ["openssl", "req", "-verify", "-noout", "-text"], input=pem, capture_output=True,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "OPENSSL_CONF": "/dev/null"}, check=False,
    )
    if result.returncode or not any(line.endswith(b"verify OK") for line in (result.stdout + result.stderr).splitlines()):
        raise ValueError(f"{role} CSR self-signature verification failed")
    text = result.stdout.decode()
    if "ASN1 OID: secp384r1\n" not in text or re.findall(
        r"Signature Algorithm: (\S+)", text,
    ) != ["ecdsa-with-SHA384"]:
        raise ValueError(f"{role} CSR must use P-384 and ECDSA with SHA-384")
    public = run("openssl", "req", "-pubkey", "-noout", data=pem)
    return {
        "curve": "secp384r1", "public_key_algorithm": "id-ecPublicKey",
        "signature_algorithm": "ecdsa-with-SHA384",
        "spki_sha256": digest(run("openssl", "pkey", "-pubin", "-outform", "DER", data=public)),
    }


def csr_key(pem, role):
    csr_info(pem, role)
    return run("openssl", "req", "-pubkey", "-noout", data=pem)


def crl_info(path, issuer):
    result = subprocess.run(
        ["openssl", "crl", "-in", str(path), "-CAfile", str(issuer), "-verify",
         "-noout", "-text", "-crlnumber"], capture_output=True, check=False,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "OPENSSL_CONF": "/dev/null"},
    )
    if result.returncode or b"verify OK" not in (result.stdout + result.stderr).splitlines():
        raise ValueError("CRL signature could not be verified against the issuer")
    text = result.stdout.decode()
    if re.findall(r"Signature Algorithm: (\S+)", text) != ["ecdsa-with-SHA384"] * 2:
        raise ValueError("CRL signature must use ECDSA with SHA-384")
    number = re.search(r"^crlNumber=(0x[0-9A-Fa-f]+)$", text, re.MULTILINE)
    if not number:
        raise ValueError("CRL number missing")
    dates = dict(re.findall(r"^\s*(Last Update|Next Update): ([^\n]+)", text, re.MULTILINE))
    return {"number": number[1], "signature_algorithm": "ecdsa-with-SHA384",
            "last_update": dates.get("Last Update"), "next_update": dates.get("Next Update"),
            "sha256": digest(path.read_bytes())}


def inspect_profile(pem, role, names=()):
    text = run("openssl", "x509", "-noout", "-text", data=pem).decode()
    curve = "secp384r1"
    if re.findall(r"Signature Algorithm: (\S+)", text) != ["ecdsa-with-SHA384"] * 2:
        raise ValueError("Certificate signature algorithm does not match the approved profile")
    if f"ASN1 OID: {curve}\n" not in text:
        raise ValueError(f"{role} certificate must use {curve}")
    output = run("openssl", "x509", "-noout", "-ext",
                 "basicConstraints,keyUsage,extendedKeyUsage,subjectAltName,subjectKeyIdentifier,authorityKeyIdentifier",
                 data=pem).decode()
    blocks = {
        label: (critical, value.strip())
        for label, critical, value in re.findall(r"^X509v3 ([^:]+):\s*(critical)?\n([^\n]+)", output, re.MULTILINE)
    }
    expected_constraints = "CA:FALSE" if role == "leaf" else f"CA:TRUE, pathlen:{int(role == 'root')}"
    expected_usage = "Digital Signature" if role == "leaf" else "Certificate Sign, CRL Sign"
    if (blocks.get("Basic Constraints") != ("critical", expected_constraints)
            or blocks.get("Key Usage") != ("critical", expected_usage)
            or not {"Subject Key Identifier", "Authority Key Identifier"} <= blocks.keys()):
        raise ValueError(f"Certificate does not match the {role} profile")
    if role == "leaf":
        if blocks.get("Extended Key Usage", (None, None))[1] != "TLS Web Server Authentication":
            raise ValueError("Leaf does not have the approved server EKU")
        output_sans = blocks.get("Subject Alternative Name", (None, ""))[1]
        if names and set(sans(output_sans.replace("IP Address:", "IP:").split(", "))) != set(names):
            raise ValueError("Leaf SANs do not match approved names")
    elif {"Extended Key Usage", "Subject Alternative Name"} & blocks.keys():
        raise ValueError("Unexpected CA certificate extensions")


def activate(stage, args):
    state = metadata(stage)
    if state["role"] != "ica" or (stage / "ca.pem").exists():
        raise ValueError("Activation requires a pending ICA")
    certificate = one_pem(args.certificate, "CERTIFICATE")
    root = one_pem(args.anchor, "CERTIFICATE")
    inspect_profile(certificate, "ica")
    inspect_profile(root, "root")
    parent_name = f"dBmap-root-ca-{state['ca'].split('-')[-2]}"
    info = cert_info(certificate)
    root_info = cert_info(root)
    if info["subject"] != f"CN={state['ca']}" or root_info["subject"] != f"CN={parent_name}":
        raise ValueError("Unexpected issuer hierarchy identity")
    if root_info["fingerprint_sha256"] != args.anchor_fingerprint:
        raise ValueError("Root fingerprint does not match independently approved value")
    public = run("openssl", "pkey", "-in", "key.pem", "-pubout", cwd=stage)
    if public != run("openssl", "x509", "-pubkey", "-noout", data=certificate):
        raise ValueError("ICA certificate does not match its stored key")
    (stage / "ca.pem").write_bytes(certificate)
    (stage / "parent.pem").write_bytes(root)
    verify(stage / "ca.pem", stage / "parent.pem")
    parent_start = datetime.fromisoformat(root_info["notBefore"])
    start = datetime.fromisoformat(info["notBefore"])
    end = datetime.fromisoformat(info["notAfter"])
    if (start < parent_start or end > datetime.fromisoformat(root_info["notAfter"])
            or end > years_after(parent_start, 20) or end > validity("ica", args.mode, start)):
        raise ValueError("ICA exceeds approved lifecycle")
    state["service_cutoff"] = end.isoformat()
    state["issuance_cutoff"] = end.isoformat()
    (stage / "state.json").write_bytes(encode(state))
    return issuer_details(stage)


def issue(stage, args, role):
    state = metadata(stage)
    if state["role"] != ("root" if role == "ica" else "ica"):
        raise ValueError("Selected issuer cannot issue this profile")
    request = one_pem(args.csr, "CERTIFICATE REQUEST")
    csr_key(request, role)
    names = []
    if role == "ica":
        generation = state["ca"].rsplit("-", 1)[1]
        if not re.fullmatch(rf"dBmap-ica-{generation}-[1-9][0-9]{{0,8}}", args.name):
            raise ValueError("ICA name must identify this root generation")
        subject = args.name
    else:
        names = sans(args.san)
        subject = names[0].split(":", 1)[1]
        if len(subject) > 64:
            raise ValueError("First SAN must fit the X.509 commonName limit")
    start = now()
    end = validity(role, args.mode, start, args.days)
    parent = cert_info((stage / "ca.pem").read_bytes())
    cutoff = min(datetime.fromisoformat(parent["notAfter"]),
                 datetime.fromisoformat(state["service_cutoff"]))
    if (start >= datetime.fromisoformat(state["issuance_cutoff"])
            or start < datetime.fromisoformat(parent["notBefore"]) or end <= start or end > cutoff):
        raise ValueError("Requested validity exceeds issuing CA lifecycle")
    (stage / "profile.cnf").write_text(extensions(role, names))
    (stage / "incoming.pem").write_bytes(request)
    serial = (stage / "serial").read_text().strip()
    run("openssl", "ca", "-batch", "-config", "openssl.cnf", "-extfile", "profile.cnf",
        "-extensions", "profile", "-in", "incoming.pem", "-subj", f"/CN={subject}",
        "-startdate", openssl_date(start), "-enddate", openssl_date(end), "-notext", cwd=stage)
    (stage / "incoming.pem").unlink()
    issued = stage / "issued" / f"{serial}.pem"
    inspect_profile(issued.read_bytes(), role, names)
    verify(issued, stage / ("parent.pem" if role == "leaf" else "ca.pem"),
           stage / "ca.pem" if role == "leaf" else None, server=role == "leaf")
    return {"serial": serial, "certificate": cert_info(issued.read_bytes()), **issuer_details(stage)}


def inventory(snapshot):
    rows = []
    for line in (snapshot / "index").read_text().splitlines():
        status, _, revoked, serial, _, _ = line.split("\t")
        info = cert_info((snapshot / "issued" / f"{serial}.pem").read_bytes())
        if info["serial"] != serial:
            raise ValueError("Certificate serial does not match issuance index")
        rows.append({"status": "revoked" if status == "R" else
                     ("expired" if info["remaining_seconds"] <= 0 else "issued"),
                     "revoked": revoked or None, **info})
    return rows


def revoke(stage, args):
    serial = args.serial.upper()
    if not SERIAL.fullmatch(serial):
        raise ValueError("Invalid certificate serial")
    run("openssl", "ca", "-batch", "-config", "openssl.cnf", "-revoke", f"issued/{serial}.pem",
        "-crl_reason", args.reason, cwd=stage)
    return {"serial": serial, "reason": args.reason, **issuer_details(stage)}


def generate_crl(stage, days):
    if not 1 <= days <= 365:
        raise ValueError("CRL validity must be 1–365 days")
    time = now()
    end = min(time + timedelta(days=days), datetime.fromisoformat(metadata(stage)["service_cutoff"]))
    if end <= time:
        raise ValueError("Issuer has passed its operational cutoff")
    number = (stage / "crlnumber").read_text().strip()
    run("openssl", "ca", "-config", "openssl.cnf", "-gencrl", "-crl_lastupdate",
        openssl_date(time), "-crl_nextupdate", openssl_date(end), "-out", "crl.pem", cwd=stage)
    info = crl_info(stage / "crl.pem", stage / "ca.pem")
    return {"crl_number": number, "next_update": end.isoformat(), **info, **issuer_details(stage)}
