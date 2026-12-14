"""X.509 profiles shared by production and disposable Lab PKI."""

import ipaddress
import re
from datetime import UTC, datetime, timedelta

DAYS = {"root": 30, "ica": 15, "leaf": 7}
DNS = re.compile(r"(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)*[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?")
CA_CONFIG = """[ca]
default_ca = issuer
[issuer]
database = index
serial = serial
crlnumber = crlnumber
new_certs_dir = issued
certificate = ca.pem
private_key = key.pem
default_md = sha384
default_crl_days = 7
policy = names
copy_extensions = none
unique_subject = no
crl_extensions = crl
[names]
commonName = supplied
[crl]
authorityKeyIdentifier = keyid:always
"""


def now():
    return datetime.now(UTC).replace(microsecond=0)


def years_after(start, years):
    try:
        return start.replace(year=start.year + years)
    except ValueError:
        return start.replace(year=start.year + years, day=28)


def validity(role, mode, start, days=None):
    if mode == "lab":
        if days is not None and not 1 <= days <= DAYS[role]:
            raise ValueError(f"{role} Lab lifetime must be 1–{DAYS[role]} days")
        return start + timedelta(days=DAYS[role] if days is None else days)
    if days is not None:
        raise ValueError("Lifetime overrides are Lab-only")
    if role == "leaf":
        return start + timedelta(days=180)
    return years_after(start, 30 if role == "root" else 5)


def openssl_date(value):
    return value.strftime("%Y%m%d%H%M%SZ")


def sans(values):
    result = []
    for value in values:
        kind, separator, name = value.partition(":")
        if separator and kind == "IP":
            result.append(f"IP:{ipaddress.ip_address(name)}")
        elif separator and kind == "DNS" and len(name) <= 253 and DNS.fullmatch(name):
            result.append(f"DNS:{name.lower()}")
        else:
            raise ValueError("SAN must be a DNS hostname or IP address (DNS:name or IP:address)")
    if not result or len(set(result)) != len(result):
        raise ValueError("Supply at least one approved SAN, without duplicates")
    return result


def extensions(role, names=()):
    if role == "leaf":
        constraints = [
            "basicConstraints = critical,CA:false",
            "keyUsage = critical,digitalSignature",
            "extendedKeyUsage = serverAuth",
            f"subjectAltName = {','.join(names)}",
        ]
    else:
        constraints = [
            f"basicConstraints = critical,CA:true,pathlen:{int(role == 'root')}",
            "keyUsage = critical,keyCertSign,cRLSign",
        ]
    return "\n".join([
        "[profile]", *constraints, "subjectKeyIdentifier = hash",
        "authorityKeyIdentifier = keyid:always", "",
    ])
