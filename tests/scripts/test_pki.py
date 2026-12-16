import importlib
import os
from argparse import Namespace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    old_umask = os.umask(0o077)
    try:
        offline = importlib.import_module("lib.pki.admin")
        inspect = importlib.import_module("pki_inspect")
        common = {"mode": "lab", "environment": "lab-pki-test", "operator": "test"}

        def operate(workspace, command, **options):
            return offline.execute(Namespace(workspace=workspace, command=command, **(common | options)))

        home = tmp_path / "lab"
        operate(home, "lab-init", root_days=None, ica_days=None)
        yield offline, inspect, operate, home / "root", home / "issuer"
    finally:
        os.umask(old_umask)


def new_csr(offline, directory):
    directory.mkdir()
    offline.state.run("openssl", "req", "-new", "-newkey", "ec",
                      "-pkeyopt", "ec_paramgen_curve:secp384r1", "-sha384", "-noenc",
                      "-subj", "/CN=ignored", "-addext", "basicConstraints=critical,CA:TRUE",
                      "-keyout", "server-key.pem", "-out", "server.csr", cwd=directory)
    return directory / "server.csr"


def test_issuance_rollover_revocation_and_distrust(lab, tmp_path):
    offline, _, operate, root, issuer = lab
    ca, state = offline.ca, offline.state
    csr = new_csr(offline, tmp_path / "host")
    with pytest.raises(ValueError, match="SAN"):
        operate(issuer, "issue-leaf", csr=csr, days=None, san=["DNS:*.*"])
    issued = operate(issuer, "issue-leaf", csr=csr, days=None, san=["DNS:hub.local", "IP:127.0.0.1"])
    current = state.current(issuer)
    leaf = current / "issued" / f"{issued['serial']}.pem"
    intermediate = current / "ca.pem"
    anchor = current / "parent.pem"
    ca.verify(leaf, anchor, intermediate, dns="hub.local")
    ca.verify(leaf, anchor, intermediate, ip="127.0.0.1")
    with pytest.raises(ValueError, match="verify"):
        ca.verify(leaf, anchor, intermediate, dns="wrong.local")
    with pytest.raises(ValueError, match="verify"):
        ca.verify(leaf, anchor)
    expiry = datetime.fromisoformat(issued["certificate"]["notAfter"]) + timedelta(seconds=1)
    with pytest.raises(ValueError, match="verify"):
        ca.verify(leaf, anchor, intermediate, at=int(expiry.timestamp()))

    sibling = tmp_path / "sibling"
    operate(sibling, "init-issuer", ca="dBmap-ica-1-2")
    result = operate(root, "issue-ica", csr=state.current(sibling) / "request.pem",
                     name="dBmap-ica-1-2", days=14)
    root_state = state.current(root)
    operate(sibling, "activate-issuer", certificate=root_state / "issued" / f"{result['serial']}.pem",
            anchor=root_state / "ca.pem", anchor_fingerprint=result["ca_fingerprint_sha256"])
    healthy = operate(sibling, "issue-leaf", csr=csr, days=None, san=["DNS:hub.local"])
    sibling_state = state.current(sibling)
    healthy_leaf = sibling_state / "issued" / f"{healthy['serial']}.pem"
    ca.verify(healthy_leaf, anchor, sibling_state / "ca.pem", dns="hub.local")

    # An ICA revocation is enforced only by a consumer actually loading CRLs.
    operate(root, "revoke", serial="02", reason="CACompromise")
    operate(root, "crl", days=7)
    operate(issuer, "crl", days=7)
    operate(sibling, "crl", days=7)
    current = state.current(issuer)
    sibling_state = state.current(sibling)
    crls = tmp_path / "crls.pem"
    crls.write_bytes(b"".join((state.current(ws) / "crl.pem").read_bytes()
                             for ws in (root, issuer, sibling)))
    ca.verify(current / "issued" / "01.pem", current / "parent.pem", current / "ca.pem")
    with pytest.raises(ValueError, match="verify"):
        ca.verify(current / "issued" / "01.pem", current / "parent.pem", current / "ca.pem", crls=crls)
    ca.verify(sibling_state / "issued" / "01.pem", sibling_state / "parent.pem",
              sibling_state / "ca.pem", crls=crls)
    operate(sibling, "revoke", serial="01", reason="keyCompromise")
    operate(sibling, "crl", days=7)
    sibling_state = state.current(sibling)
    crls.write_bytes((state.current(root) / "crl.pem").read_bytes() + (sibling_state / "crl.pem").read_bytes())
    with pytest.raises(ValueError, match="verify"):
        ca.verify(sibling_state / "issued" / "01.pem", sibling_state / "parent.pem",
                  sibling_state / "ca.pem", crls=crls)
    assert ca.inventory(sibling_state)[0]["status"] == "revoked"


def test_two_root_export_and_removed_anchor(lab, tmp_path):
    offline, _, operate, root, _ = lab
    state, ca = offline.state, offline.ca
    successor = tmp_path / "successor"
    operate(successor, "init-root", ca="dBmap-root-ca-2", days=5)
    new_anchor = state.current(successor) / "ca.pem"
    output = tmp_path / "dual"
    operate(root, "export", output=output, serial=None, additional_anchor=[new_anchor])
    old_anchor = state.current(root) / "ca.pem"
    ca.verify(old_anchor, output / "anchors.pem")
    ca.verify(new_anchor, output / "anchors.pem")
    with pytest.raises(ValueError, match="verify"):
        ca.verify(old_anchor, new_anchor)
    with pytest.raises(ValueError, match="verify"):
        ca.verify(new_anchor, old_anchor)


def test_backup_restore_and_signed_audit(lab, tmp_path, monkeypatch):
    offline, inspect, operate, _, issuer = lab
    monkeypatch.setattr(offline.recovery, "password", lambda *args: "test-only backup passphrase")
    csr = new_csr(offline, tmp_path / "host")
    operate(issuer, "issue-leaf", csr=csr, days=1, san=["DNS:hub.local"])
    operate(issuer, "revoke", serial="01", reason="keyCompromise")
    operate(issuer, "crl", days=7)
    archive = tmp_path / "issuer.gpg"
    result = operate(issuer, "backup", archive=archive)
    checkpoint = result["checkpoint"]
    assert b"PRIVATE KEY" not in archive.read_bytes()
    assert inspect.execute(Namespace(command="verify-backup", archive=archive,
                                     checkpoint=checkpoint))["checkpoint"] == checkpoint
    with pytest.raises(ValueError, match="checkpoint"):
        operate(tmp_path / "bad", "restore", archive=archive, checkpoint="0" * 64)
    assert not (tmp_path / "bad").exists()
    restored = tmp_path / "restored"
    operate(restored, "restore", archive=archive, checkpoint=checkpoint)
    verified = inspect.execute(Namespace(command="verify-state", workspace=restored))
    assert verified["ca_fingerprint_sha256"] == result["ca_fingerprint_sha256"]
    assert verified["sequence"] == result["sequence"] + 1
    assert operate(restored, "issue-leaf", csr=csr, days=1, san=["DNS:hub.local"])["serial"] == "02"

    output = tmp_path / "audit"
    operate(restored, "export-audit", output=output)
    key = offline.state.digest((output / "audit-public.pem").read_bytes())
    options = Namespace(command="verify-audit", directory=output, audit_key_sha256=key)
    assert inspect.execute(options)["environment"] == "lab-pki-test"
    with (output / "audit.jsonl").open("ab") as journal:
        journal.write(b"{}\n")
    with pytest.raises((ValueError, KeyError)):
        inspect.execute(options)


def test_lab_boundaries_and_failed_operation_audit(lab, tmp_path, monkeypatch):
    offline, inspect, operate, root, issuer = lab
    with pytest.raises(ValueError, match="match stored"):
        operate(root, "crl", days=7, environment="lab-other")
    with pytest.raises(ValueError, match="Lab mode"):
        operate(tmp_path / "forbidden", "lab-init", mode="production", environment="production",
                root_days=None, ica_days=None)
    with pytest.raises(ValueError, match="Cutoff"):
        operate(root, "cutoff", at=datetime.now(offline.UTC) + timedelta(days=40), issuance_only=False)
    initial = inspect.execute(Namespace(command="status", workspace=issuer))
    with pytest.raises(ValueError, match="cannot issue"):
        operate(issuer, "issue-ica", csr=tmp_path / "unused", days=1, name="dBmap-ica-1-2")
    final = inspect.execute(Namespace(command="status", workspace=issuer))
    assert final["audit_sequence"] == initial["audit_sequence"] + 1
    monkeypatch.setattr(offline, "confirm", lambda *_: None)
    operate(root.parent, "lab-destroy")
    assert not root.parent.exists()


def test_production_profile_defaults_without_production_state(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    profiles = importlib.import_module("lib.pki.profiles")
    start = datetime.fromisoformat("2028-02-29T12:00:00+00:00")
    assert profiles.validity("root", "production", start).isoformat() == "2058-02-28T12:00:00+00:00"
    assert profiles.validity("ica", "production", start).isoformat() == "2033-02-28T12:00:00+00:00"
    assert profiles.validity("leaf", "production", start) == start + timedelta(days=180)
    with pytest.raises(ValueError, match="Lab-only"):
        profiles.validity("leaf", "production", start, 1)


def test_concurrent_issuance_reserves_unique_serials(lab, tmp_path):
    import json
    import subprocess
    import sys

    offline, inspect, _, _, issuer = lab
    csr = new_csr(offline, tmp_path / "host")
    command = [
        sys.executable, str(SCRIPTS / "pki" / "offline.py"), "--workspace", str(issuer),
        "--mode", "lab", "--environment", "lab-pki-test", "--operator", "test",
        "issue-leaf", "--csr", str(csr), "--san", "DNS:hub.local", "--json",
    ]
    with (subprocess.Popen(command, stdout=subprocess.PIPE) as first,
          subprocess.Popen(command, stdout=subprocess.PIPE) as second):
        result = [child.communicate(timeout=20)[0] for child in (first, second)]
        assert first.returncode == second.returncode == 0
    assert {json.loads(output)["serial"] for output in result} == {"01", "02"}
    assert inspect.execute(Namespace(command="verify-state", workspace=issuer))["sequence"] == 4


def test_layout_is_read_only_and_classifies_artifacts(lab):
    offline, inspect, _, root, _ = lab
    original = offline.state.current(root)
    with pytest.raises(ValueError, match="Select a CA workspace"):
        inspect.execute(Namespace(command="layout", workspace=root.parent))
    layout = inspect.execute(Namespace(command="layout", workspace=root))
    assert layout["workspace"] == str(root)
    assert layout["workspace_mode"] == "0700"
    paths = {Path(item["path"]).name: item for item in layout["artifacts"]}
    assert paths["key.pem"]["classification"] == "secret"
    assert paths["ca.pem"]["classification"] == "public"
    assert paths["audit.jsonl"]["classification"] == "restricted"
    assert offline.state.current(root) == original


@pytest.mark.parametrize("guided", [False, True])
def test_complete_lab_workflow(tmp_path, monkeypatch, capsys, guided):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    runner = importlib.import_module("pki.lab")
    monkeypatch.setattr(runner.recovery, "password", lambda *args: "test-only Lab passphrase")
    monkeypatch.setattr(runner.interactive, "hidden_input",
                        lambda prompt: "yes" if prompt.startswith("Run ") else "")
    monkeypatch.setattr(runner.sys.stdin, "isatty", lambda: True)
    work = tmp_path / "exercise"
    monkeypatch.setattr(runner.sys, "argv", ["lab.py", "guided" if guided else "automated",
                                            "--workspace", str(work), "--operator", "test"])
    original_umask = os.umask(0o077)
    try:
        assert runner.main() == 0
    finally:
        os.umask(original_umask)
    summary = runner.state.read_json(work / "result.json")
    assert summary["result"] == "PASS"
    assert summary["ca_workspaces"]["root"] == str(work / "pki" / "root")
    assert len(summary["steps"]) >= 30
    assert (work / "replacement-backup.gpg").is_file()
    assert (work / "restored-issuer" / "current").is_file()
    assert (work / "pki" / "lab.json").is_file()
    assert (work / "audit-export" / "manifest.sig").is_file()
    evidence = summary["verification_evidence"]
    recovered = evidence["Verify restored root-backup CA state"]
    backed_up = evidence["Verify encrypted root-backup archive"]
    assert recovered["state"] == backed_up["state"]
    assert recovered["previous_checkpoint"] == backed_up["checkpoint"]
    assert recovered["state"]["next_serial"] == "04"
    assert recovered["state"]["issued"][0]["status"] == "revoked"
    assert recovered["state"]["crl"]["signature_algorithm"] == "ecdsa-with-SHA384"
    assert evidence["Verify the service CSR cryptographic policy"]["curve"] == "secp384r1"
    assert evidence["Verify the newly issued ICA cryptographic policy"]["issuer"] == "CN=dBmap-root-ca-1"
    assert (work / "root-backup.gpg").is_file()
    assert "Reject the revoked ICA with CRL enforcement" in capsys.readouterr().out


def test_default_qualification_workspace_is_persistent_and_private(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    runner = importlib.import_module("pki.lab")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    mask = os.umask(0o077)
    try:
        workspace = runner.persistent_workspace()
    finally:
        os.umask(mask)
    assert workspace.parent == tmp_path / "state" / "dbmap" / "pki-qualification"
    assert workspace.stat().st_mode & 0o777 == 0o700
    assert workspace.stat().st_uid == os.getuid()
    assert not workspace.is_relative_to(SCRIPTS.parent)


def test_guided_decline_preserves_workspace_without_initializing(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    runner = importlib.import_module("pki.lab")
    monkeypatch.setattr(runner.interactive, "hidden_input", lambda _: "n")
    monkeypatch.setattr(runner.sys.stdin, "isatty", lambda: True)
    work = tmp_path / "exercise"
    monkeypatch.setattr(runner.sys, "argv", ["lab.py", "guided", "--workspace", str(work), "--operator", "test"])
    original_umask = os.umask(0o077)
    try:
        assert runner.main() == 1
    finally:
        os.umask(original_umask)
    assert runner.state.read_json(work / "result.json")["result"] == "STOPPED"
    assert not (work / "pki").exists()


def test_lab_cannot_use_an_existing_ca_workspace(lab, monkeypatch):
    _, _, _, _, issuer = lab
    runner = importlib.import_module("pki.lab")
    for path in (issuer, issuer / "nested-lab"):
        monkeypatch.setattr(runner.sys, "argv", ["lab.py", "automated", "--workspace", str(path)])
        assert runner.main() == 1
    assert not (issuer / "nested-lab").exists()


@pytest.mark.parametrize(("curve", "digest"), [("prime256v1", "-sha384"), ("secp384r1", "-sha256")])
def test_leaf_rejects_nonbaseline_csr(lab, tmp_path, curve, digest):
    offline, _, operate, _, issuer = lab
    request = tmp_path / "outside-policy.csr"
    offline.state.run("openssl", "req", "-new", "-newkey", "ec",
                      "-pkeyopt", f"ec_paramgen_curve:{curve}", digest, "-noenc",
                      "-subj", "/CN=hub.local", "-keyout", str(tmp_path / "key.pem"), "-out", str(request))
    with pytest.raises(ValueError, match="P-384 and ECDSA with SHA-384"):
        operate(issuer, "issue-leaf", csr=request, days=None, san=["DNS:hub.local"])
    assert offline.ca.inventory(offline.state.current(issuer)) == []


def test_snapshot_failure_preserves_active_revision_and_success_cleans_up(lab):
    offline, inspect, operate, _, issuer = lab
    state = offline.state
    current = state.current(issuer)
    serial = (current / "serial").read_bytes()
    with (state.locked(issuer, True), pytest.raises(RuntimeError, match="interrupted"),
          state.transaction(issuer, current) as stage):
        (stage / "serial").write_text("FF\n")
        raise RuntimeError("interrupted before commit")
    assert state.current(issuer) == current
    assert (current / "serial").read_bytes() == serial
    assert {item.name for item in issuer.iterdir()} == {"current", current.name}

    operate(issuer, "crl", days=7)
    active = state.current(issuer)
    assert active != current
    assert not current.exists()
    layout = inspect.execute(Namespace(command="layout", workspace=issuer))
    assert layout["active_pointer"] == str(issuer / "current")
    assert layout["inactive_entries"] == []


def test_overview_resolves_ca_paths_without_selecting_trust(lab):
    offline, inspect, operate, root, issuer = lab
    operate(root, "crl", days=7)
    active = offline.state.current(root)
    top = inspect.execute(Namespace(command="overview", workspace=root.parent))
    assert top["ca_workspaces"]["root"]["path"] == str(root)
    assert top["ca_workspaces"]["issuer"]["path"] == str(issuer)
    overview = inspect.execute(Namespace(command="overview", workspace=root))
    assert overview["active_snapshot"] == str(active)
    assert overview["ca_certificate"]["curve"] == "secp384r1"
    assert overview["audit"]["public_key_file_sha256"] == offline.state.digest(
        (active / "audit-public.pem").read_bytes(),
    )
    assert overview["crl"]["status"] == "current by time"
    assert "APPROVED_ROOT_PEM" in overview["verification"]["certificate_trust"]
    assert "RECORDED_AUDIT_KEY_SHA256" in overview["verification"]["signed_audit_export"]
    assert offline.state.current(root) == active


def test_verification_guides_missing_arguments_and_rejects_artifact_key(lab, tmp_path):
    _, inspect, operate, root, _ = lab
    output = tmp_path / "audit-export"
    operate(root, "export-audit", output=output)
    with pytest.raises(ValueError, match="overview WORKSPACE"):
        inspect.execute(inspect.parse(["verify", str(root)]))
    with pytest.raises(ValueError, match="not a signed audit export directory"):
        inspect.execute(inspect.parse(["verify-audit", str(root / "current")]))
    with pytest.raises(ValueError, match="trusted original signer"):
        inspect.execute(inspect.parse(["verify-audit", str(output), "--audit-key-sha256"]))
    with pytest.raises(ValueError, match="independently trusted key"):
        inspect.execute(inspect.parse(["verify-audit", str(output), "--audit-key-sha256", "0" * 64]))
    archive = tmp_path / "candidate.gpg"
    archive.touch()
    with pytest.raises(ValueError, match="recorded independently for this backup"):
        inspect.execute(inspect.parse(["verify-backup", str(archive)]))


def test_inspector_cli_human_default_and_json_compatibility(lab, monkeypatch, capsys):
    import json
    import sys

    _, inspect, _, root, _ = lab
    expected = inspect.execute(inspect.parse(["status", str(root)]))
    monkeypatch.setattr(sys, "argv", ["pki_inspect.py", "status", str(root)])
    assert inspect.main() == 0
    human = capsys.readouterr().out
    assert "Workspace  " in human
    assert expected["ca_fingerprint_sha256"] in human
    assert not human.startswith("{")
    for argv in (["--json", "status", str(root)], ["status", str(root), "--json"]):
        monkeypatch.setattr(sys, "argv", ["pki_inspect.py", *argv])
        assert inspect.main() == 0
        assert json.loads(capsys.readouterr().out) == expected
    monkeypatch.setattr(sys, "argv", ["pki_inspect.py", "verify", str(root), "--json"])
    assert inspect.main() == 1
    errors = capsys.readouterr()
    assert errors.out == ""
    assert "PEM certificate file" in errors.err
