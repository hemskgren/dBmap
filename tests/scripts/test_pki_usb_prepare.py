"""Media preparation tests with simulated block devices and subprocesses."""

import importlib
from argparse import Namespace
from contextlib import contextmanager
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
USB = Path("/dev/disk/by-id/usb-Lab_MEDIA47X")
PARTITION = "11991199-abcd-4123-aabb-229922992299"


@pytest.fixture
def prepare(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    module = importlib.import_module("pki.prepare_usb")
    monkeypatch.setattr(module, "REGISTRY_BASE", tmp_path / "registries")
    monkeypatch.setattr(module.pwd, "getpwnam", lambda _: Namespace(pw_uid=1000, pw_gid=1000))
    monkeypatch.setattr(module, "locations", lambda env: tuple(
        tmp_path / directory / env for directory in ("registries", "mounts", "records")
    ))
    return module


def settings(**overrides):
    args = {"device": USB, "environment": "lab-ops-test", "operator": "operator", "protect_registry": []}
    return Namespace(**(args | overrides))


def inventory(**overrides):
    disk = {"type": "disk", "tran": "usb", "serial": "MEDIA47X", "size": 2 * 1024**3,
            "model": "Test device", "path": "/dev/sdz",
            "children": [{"type": "part", "path": "/dev/sdz1", "partuuid": PARTITION, "fstype": "vfat"}]}
    return {"selected_by_id": str(USB), "resolved_path": "/dev/sdz", "device": disk | overrides}


def test_read_only_plan_detects_capacity_and_never_uses_write_tools(prepare, monkeypatch):
    monkeypatch.setattr(prepare.storage, "usb_inventory", lambda _: inventory(size=480))
    monkeypatch.setattr(prepare.storage, "check_idle_usb", lambda _: None)
    monkeypatch.setattr(prepare, "serial_quality", lambda _: None)
    monkeypatch.setattr(prepare, "run", lambda *_: pytest.fail("Planning called a privileged utility"))
    plan = prepare.plan(settings())
    assert plan["device"]["children"][0]["fstype"] == "vfat"
    assert "640 MiB" in " ".join(plan["blockers"])
    assert "MEDIA47X" in plan["confirmation"]
    assert {volume["role"] for volume in plan["volumes"]} == {"root", "ica"}


@pytest.mark.parametrize("role", ["root", "ica"])
def test_known_production_partition_is_protected(prepare, tmp_path, role):
    path = tmp_path / "production.json"
    path.write_text(f'{{"access":"active","role":"{role}","partition_uuid":"{PARTITION}"}}')
    with pytest.raises(ValueError, match="protected media"):
        prepare.check_protected(inventory(), [path])


def test_unknown_encrypted_media_and_generic_serial_are_rejected(prepare):
    encrypted = inventory(children=[{"path": "/dev/sdz1", "fstype": "crypto_LUKS"}])
    with pytest.raises(ValueError, match="encrypted"):
        prepare.check_protected(encrypted, [])
    with pytest.raises(ValueError, match="generic"):
        prepare.serial_quality("000000000000")


@pytest.mark.parametrize("stage", ["confirmation", "passphrase", "shared credentials", "media changed"])
def test_apply_refuses_before_destructive_command(prepare, monkeypatch, stage):
    operation = inventory() | {"blockers": [], "confirmation": "ERASE exact device"}
    confirmations = iter(["typo", ""] if stage == "confirmation" else [operation["confirmation"]])
    root = "test-root-passphrase"
    passphrases = iter({
        "confirmation": [],
        "passphrase": ["short", ""],
        "shared credentials": [root, root, root, root, ""],
        "media changed": [root, root, "test-ica-passphrase", "test-ica-passphrase"],
    }[stage])
    monkeypatch.setattr(prepare.interactive, "hidden_input",
                        lambda prompt: next(confirmations if prompt.startswith("Confirmation") else passphrases))
    monkeypatch.setattr(prepare, "plan", lambda _: operation | {"resolved_path": "/dev/swapped"})
    monkeypatch.setattr(prepare, "run", lambda *_args, **_kwargs: pytest.fail("Destructive command was reached"))
    with pytest.raises(ValueError, match="cancelled|changed after confirmation"):
        prepare.apply(settings(), operation, on_mutation=lambda: pytest.fail("Mutation was marked"))


@pytest.mark.parametrize("failure", [False, True])
def test_volume_checks_mapping_guard_and_cleanup(prepare, monkeypatch, tmp_path, failure):
    block = Path("/dev/sdz1")
    alias = Path(f"{USB}-part1")
    partition = Path("/dev/disk/by-partuuid") / PARTITION
    original_resolve = Path.resolve

    def resolve(self, strict=False):
        if self in {alias, partition}:
            return block
        return original_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    monkeypatch.setattr(prepare.storage, "usb_inventory", lambda _: inventory())
    monkeypatch.setattr(prepare.storage, "check_idle_usb", lambda _: None)
    monkeypatch.setattr(prepare.storage, "check_mapping", lambda *_: "253:7")
    monkeypatch.setattr(prepare.storage, "mounts", list)
    monkeypatch.setattr(prepare.os, "chown", lambda *_: None)
    mount = tmp_path / "mount"
    mount.mkdir()
    commands = []
    luks = "bb002200-abcd-4123-aabb-229922992299"

    def run(*argv, data=None):
        commands.append(argv)
        if argv[:2] in {("cryptsetup", "luksFormat"), ("cryptsetup", "open")}:
            assert data == b"test credential"
            assert "test credential" not in argv
        return {"luksUUID": luks, "-p": "test-filesystem"}.get(argv[1], "")

    def prepare_mount(entry, uid, gid):
        commands.append(("guard", entry["mount"]))
        assert entry["partition_uuid"] == PARTITION
        if failure:
            raise ValueError("guard rejected mount")
        assert (uid, gid) == (1000, 1000)
        mount.chmod(0o700)

    monkeypatch.setattr(prepare, "run", run)
    monkeypatch.setattr(prepare.storage, "prepare_empty_lab_mount", prepare_mount)
    args = settings()
    operation = inventory() | {"records": str(tmp_path / "records")}
    volume = {"role": "root", "ca": "dBmap-root-ca-1", "label": "dbmap-lab-r12345", "mount": str(mount)}
    operator = Namespace(pw_uid=1000, pw_gid=1000)
    if failure:
        with pytest.raises(ValueError, match="guard rejected"):
            prepare.provision_volume(args, operation, volume, 1, PARTITION, b"test credential", operator)
    else:
        entry = prepare.provision_volume(args, operation, volume, 1, PARTITION, b"test credential", operator)
        assert entry["device_id"] == alias.name
        assert entry["mapper"] == f"luks-{luks}"
        assert entry["filesystem_uuid"] == "test-filesystem"
        assert mount.stat().st_mode & 0o777 == 0o700
    assert commands[-2] == ("umount", str(mount))
    assert commands[-1] == ("cryptsetup", "close", f"luks-{luks}")


def test_apply_retries_interactive_input_and_installs_two_lab_registries(prepare, monkeypatch, tmp_path, capsys):
    operation = inventory() | {
        "blockers": [], "confirmation": "ERASE exact device", "records": str(tmp_path / "records"),
        "volumes": [
            {"role": "root", "registry": str(tmp_path / "root.json")},
            {"role": "ica", "registry": str(tmp_path / "ica.json")},
        ],
    }
    monkeypatch.setattr(prepare.os, "geteuid", lambda: 0)
    monkeypatch.setattr(prepare.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(prepare.sys.stderr, "isatty", lambda: True)
    monkeypatch.setattr(prepare.storage, "offline", lambda: pytest.fail("Preparation checked network state"))
    monkeypatch.setattr(prepare.shutil, "which", lambda *_args, **_kwargs: "/bin/mock")
    confirmation = iter(["'" + operation["confirmation"] + "'", operation["confirmation"]])
    root = "separate root test credential"
    ica = "separate ica test credential"
    inputs = iter(["short", root, "mismatched entry", root, root, root, root, ica, ica])
    monkeypatch.setattr(prepare.interactive, "hidden_input",
                        lambda prompt: next(confirmation if prompt.startswith("Confirmation") else inputs))
    monkeypatch.setattr(prepare, "plan", lambda _: operation)
    monkeypatch.setattr(prepare, "prepare_host_paths", lambda *_: None)
    commands = []
    installed = []

    def run(*argv, data=None):
        commands.append((argv, data))

    def volume(_args, _operation, volume, number, partition_id, passphrase, _operator):
        assert passphrase == f"separate {volume['role'].casefold()} test credential".encode()
        return {"role": volume["role"], "partition_uuid": partition_id, "number": number}

    def registry(path, *, qualification):
        assert qualification
        installed.append(prepare.state.read_json(path))

    monkeypatch.setattr(prepare, "run", run)
    monkeypatch.setattr(prepare, "provision_volume", volume)
    monkeypatch.setattr(prepare.storage, "registry", registry)
    result = prepare.apply(settings(), operation)
    assert commands[0][0][0] == "sfdisk"
    assert commands[0][0][-1] == str(USB)
    assert b"size=256MiB" in commands[0][1]
    assert {item["role"] for item in installed} == {"root", "ica"}
    assert len({item["partition_uuid"] for item in installed}) == 2
    assert "production-usb" in result["qualification_command"]
    assert result["status"] == "prepared and locked"
    prompts = capsys.readouterr().err
    assert "\n'ERASE exact device'\n" in prompts
    assert "without the single quotes" in prompts
    assert "Confirmation did not match" in prompts
    assert "12 characters" in prompts and "Passphrases did not match" in prompts
    assert "ICA must use a different passphrase from Root" in prompts
    assert "Input is hidden" in prompts and "outside the USB" in prompts
    assert all(value not in prompts for value in (root, ica, "mismatched entry"))


def test_network_up_allows_empty_mount_setup_and_blocks_root_operations(prepare, monkeypatch, tmp_path):
    admin = importlib.import_module("lib.pki.admin")
    mount, records = tmp_path / "mount", tmp_path / "records"
    mount.mkdir()
    records.mkdir(mode=0o700)
    interface = tmp_path / "docker0"
    interface.mkdir()
    flags = interface / "flags"
    flags.write_text("0x1")
    original_glob = Path.glob

    def glob(self, pattern):
        if self == Path("/sys/class/net") and pattern == "*/flags":
            return iter([flags])
        return original_glob(self, pattern)

    monkeypatch.setattr(Path, "glob", glob)
    entry = {
        "mount": str(mount), "role": "root", "ca": "dBmap-root-ca-1", "access": "qualification",
        "environment": "lab-ops-test", "label": "dbmap-lab-r12345", "records": str(records),
    }
    workspace = mount / entry["ca"]

    @contextmanager
    def verified_mount(_):
        fd = prepare.os.open(mount, prepare.os.O_DIRECTORY)
        try:
            yield fd
        finally:
            prepare.os.close(fd)

    monkeypatch.setattr(prepare.storage, "_verified_mount", verified_mount)
    monkeypatch.setattr(prepare.storage, "mounts", list)
    monkeypatch.setattr(prepare.os, "fchown", lambda *_: None)
    prepare.storage.prepare_empty_lab_mount(entry, 1000, 1000)
    assert mount.stat().st_mode & 0o777 == 0o700
    assert not workspace.exists()
    monkeypatch.setattr(prepare.storage, "registry", lambda *_, **__: entry)
    for command in ("init-root", "issue-ica", "backup", "restore", "export"):
        with pytest.raises(ValueError, match="network interfaces down"):
            admin.execute(Namespace(command=command, mode="lab", qualify_storage=True, operator="tester",
                                    environment=entry["environment"], workspace=workspace, storage=None))
    assert not workspace.exists()
    # Existing state must not be opened or assigned new ownership through the preparation path.
    workspace.mkdir()
    signing_key = workspace / "key.pem"
    signing_key.write_text("existing test signing material")
    monkeypatch.setattr(prepare.os, "fchown", lambda *_: pytest.fail("Nonempty mount ownership was changed"))
    with pytest.raises(ValueError, match="empty filesystem"):
        prepare.storage.prepare_empty_lab_mount(entry, 1000, 1000)
    assert signing_key.read_text() == "existing test signing material"


@pytest.mark.parametrize("after_mutation", [False, True])
def test_failure_message_distinguishes_preflight_and_mutation(prepare, monkeypatch, capsys, after_mutation):
    monkeypatch.setattr(prepare, "parse", lambda: Namespace(apply=True, output="brief"))
    monkeypatch.setattr(prepare, "plan", lambda _: {"blockers": []})
    monkeypatch.setattr(prepare, "render_plan", lambda *_: "test plan")

    def fail(_args, _operation, *, on_mutation):
        if after_mutation:
            on_mutation()
        raise ValueError("simulated failure")

    monkeypatch.setattr(prepare, "apply", fail)
    mask = prepare.os.umask(0o077)
    try:
        assert prepare.main() == 1
    finally:
        prepare.os.umask(mask)
    output = capsys.readouterr().err
    assert ("No USB media or host preparation paths were changed" in output) is not after_mutation
    assert ("Media mutation was attempted" in output) is after_mutation


def test_plan_reports_missing_and_incompatible_utilities_together(prepare, monkeypatch):
    def which(tool, **_):
        return None if tool in {"cryptsetup", "sfdisk"} else f"/bin/{tool}"

    def probe(argv, **_):
        name = Path(argv[0]).name
        output = {"mkfs.ext4": b"mke2fs 1.45.0", "udevadm": b"255"}.get(name, b"util-linux 2.40")
        return Namespace(stdout=output, stderr=b"", returncode=0)

    monkeypatch.setattr(prepare.shutil, "which", which)
    monkeypatch.setattr(prepare.subprocess, "run", probe)
    monkeypatch.setattr(prepare.storage, "usb_inventory", lambda _: inventory())
    monkeypatch.setattr(prepare.storage, "check_idle_usb", lambda _: None)
    monkeypatch.setattr(prepare, "serial_quality", lambda _: None)
    plan = prepare.plan(settings())
    assert plan["status"] == "preflight rejected"
    assert "cryptsetup is missing" in plan["blockers"]
    assert "sfdisk is missing" in plan["blockers"]
    assert "mkfs.ext4 1.45.0 is below the supported minimum 1.46" in plan["blockers"]
    assert plan["remediation"] == [
        "Install the packages providing cryptsetup, sfdisk with this distribution's package manager, then rerun the preflight.",
        "Upgrade the packages providing mkfs.ext4 to the supported minimum versions, then rerun the preflight.",
    ]
    human = prepare.render_plan(plan)
    assert "Required utilities" in human
    assert "FAIL  preflight rejected" in human
    assert "Diagnostic detail" not in human
    assert "Diagnostic detail" in prepare.render_plan(plan, verbose=True)
    monkeypatch.setattr(prepare.interactive, "hidden_input",
                        lambda _: pytest.fail("A blocked apply prompted for confirmation"))
    with pytest.raises(ValueError, match="cryptsetup is missing"):
        prepare.apply(settings(), plan)


def test_dependency_change_after_confirmation_stops_before_partitioning(prepare, monkeypatch):
    operation = inventory() | {"blockers": [], "confirmation": "ERASE exact device"}
    monkeypatch.setattr(prepare.interactive, "hidden_input", lambda _: operation["confirmation"])
    monkeypatch.setattr(prepare, "credential", lambda role, **_: role.encode())
    monkeypatch.setattr(prepare, "plan", lambda _: operation | {"blockers": ["cryptsetup is missing"]})
    monkeypatch.setattr(prepare, "run", lambda *_args, **_kwargs: pytest.fail("Destructive command was reached"))
    with pytest.raises(ValueError, match="changed after confirmation.*cryptsetup"):
        prepare.apply(settings(apply=True), operation, on_mutation=lambda: pytest.fail("Mutation was marked"))


def test_check_apply_is_read_only_even_when_preflight_passes(prepare, monkeypatch, capsys):
    monkeypatch.setattr(prepare, "parse", lambda: settings(apply=False, check_apply=True, output="json"))
    monkeypatch.setattr(prepare, "plan", lambda _: {"blockers": [], "status": "ready for confirmation"})
    monkeypatch.setattr(prepare, "apply", lambda *_: pytest.fail("Read-only privilege check attempted preparation"))
    mask = prepare.os.umask(0o077)
    try:
        assert prepare.main() == 0
    finally:
        prepare.os.umask(mask)
    assert '"status":"ready for confirmation"' in capsys.readouterr().out
