import http.client
import json
import sys
import threading
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server


@pytest.fixture
def builder(monkeypatch, tmp_path):
    artifacts = tmp_path / "artifacts"
    jobs = artifacts / ".jobs"
    artifacts.mkdir()
    jobs.mkdir()
    monkeypatch.setattr(server, "ARTIFACTS", artifacts)
    monkeypatch.setattr(server, "JOBS", jobs)
    monkeypatch.setattr(server, "ADMIN_TOKEN", "test-admin-token")
    monkeypatch.setattr(server, "active_build", None)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd, artifacts, jobs
    httpd.shutdown()
    httpd.server_close()
    thread.join()


def request(builder, method, path, body=None, token=None, idempotency_key=None):
    httpd, _, _ = builder
    connection = http.client.HTTPConnection(*httpd.server_address)
    headers = {}
    payload = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    if body is not None:
        payload = json.dumps(body)
        headers["Content-Type"] = "application/json"
    connection.request(method, path, body=payload, headers=headers)
    response = connection.getresponse()
    result = response.read()
    connection.close()
    try:
        return response.status, json.loads(result)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return response.status, result


def test_access_log_uses_the_forwarded_client(capsys) -> None:
    handler = server.Handler.__new__(server.Handler)
    handler.client_address = ("172.19.0.8", 45864)
    handler.headers = {"X-Real-IP": "2001:db8::10"}
    handler.log_message('"%s" %s', "GET /health HTTP/1.1", "200")

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "2001:db8::10 - - [" in captured.err
    assert '"GET /health HTTP/1.1" 200' in captured.err
    assert "172.19.0.8" not in captured.err


def test_access_log_keeps_the_peer_when_forwarding_is_absent(capsys) -> None:
    handler = server.Handler.__new__(server.Handler)
    handler.client_address = ("172.19.0.8", 45864)
    handler.headers = {}
    handler.log_message("%s", "GET /health HTTP/1.1")

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "172.19.0.8 - - [" in captured.err


def test_release_firmware_id_uses_node_type_not_target_chip_suffix():
    digest = "d5469ae6" + ("0" * 56)
    ear_id = server._release_firmware_id(
        {
            "target": "ear-esp32-s3",
            "node_type": "ear",
            "hardware_revision": "esp32-s3-n16r8",
            "firmware_version": "0.5.8",
        },
        digest,
    )
    assert ear_id == "dbmap-ear-esp32-s3-n16r8-0.5.8-d5469ae6"
    assert "esp32-s3-esp32-s3" not in ear_id

    output_id = server._release_firmware_id(
        {
            "target": "output-esp32",
            "node_type": "output",
            "hardware_revision": "generic",
            "firmware_version": "0.5.8",
        },
        digest,
    )
    assert output_id == "dbmap-output-generic-0.5.8-d5469ae6"


def test_builder_requires_admin_token(builder):
    assert request(builder, "GET", "/api/v1/firmware/targets")[0] == 401
    assert (
        request(builder, "GET", "/api/v1/firmware/targets", token="viewer-token")[0]
        == 403
    )
    status, targets = request(
        builder, "GET", "/api/v1/firmware/targets", token="test-admin-token"
    )
    assert status == 200
    assert targets["pagination"]["page_size"] == 200
    targets = targets["items"]
    assert [target["id"] for target in targets] == [
        "ear-esp32-s3-idf6",
        "ear-esp32-s3",
        "output-esp32",
    ]
    assert targets[0]["esp_idf_version"] == "v6.1.1"
    assert targets[0]["firmware_series"] == "0.9"
    assert targets[0]["diagnostic_profiles"] == targets[1]["diagnostic_profiles"]
    assert targets[2]["hardware_revision"] == "generic"
    assert targets[1]["chip"] == "esp32s3"
    assert targets[1]["node_type"] == "ear"
    assert targets[1]["hardware_revision"] == "esp32-s3-n16r8"
    assert "diagnostic_profiles" not in targets[2]
    assert [profile["id"] for profile in targets[1]["diagnostic_profiles"]] == list(
        server.dbmap_config.EAR_DIAGNOSTIC_PROFILES
    )


def test_dbmap_config_endpoint_returns_effective_hierarchy(builder, monkeypatch):
    repo_firmware = Path(__file__).resolve().parents[2] / "firmware"
    monkeypatch.setattr(server, "FIRMWARE_ROOT", repo_firmware)
    monkeypatch.setattr(server, "NTP_SERVER", "se.pool.ntp.org")
    monkeypatch.setitem(
        server.TARGETS,
        "ear-esp32-s3",
        {
            **server.TARGETS["ear-esp32-s3"],
            "project": repo_firmware / "esp-ear",
            "components": repo_firmware / "platform",
            "extra_component_trees": [
                {
                    "src": repo_firmware / "products" / "dbmap" / "ear",
                    "dest": "products/dbmap/ear",
                }
            ],
        },
    )
    status, payload = request(
        builder,
        "GET",
        "/api/v1/firmware/targets/ear-esp32-s3/dbmap-config",
        token="test-admin-token",
    )
    assert status == 200
    assert payload["source"] == "effective"
    observation = payload["config"]["product"]["dbmap"]["observation"]
    assert observation["EAR_OBS_L2"] is True
    assert observation["EAR_OBS_RELATIVE_END"] is True
    assert observation["EAR_OBS_REL_RETURN_MARGIN_DB_X1000"] == 4000
    assert observation["EAR_OBS_REL_EXIT_HOLD_MS"] == 2000
    assert observation["EAR_OBS_REL_CANCEL_HYST_DB_X1000"] == 1500
    assert payload["config"]["sp"]["node"]["WIFI_SSID"] == ""

    status, selected = request(
        builder,
        "GET",
        "/api/v1/firmware/targets/ear-esp32-s3/dbmap-config?profile=production",
        token="test-admin-token",
    )
    assert status == 200
    assert selected["profile"] == "production"
    diag = selected["diagnostics"]
    assert diag["requested"]["CONFIG_DBMAP_EAR_AE_SIG_CAPTURE"] is False
    assert diag["preview"]["CONFIG_DBMAP_EAR_AE_DIAG_EVERY_N"]["value"] is None
    assert "generated" not in diag
    for target, query in [
        ("ear-esp32-s3", "profile=unknown"),
        ("ear-esp32-s3", "profile=production&profile=development"),
        ("output-esp32", "profile=production"),
    ]:
        status, _ = request(
            builder,
            "GET",
            f"/api/v1/firmware/targets/{target}/dbmap-config?{query}",
            token="test-admin-token",
        )
        assert status == 422


@pytest.mark.parametrize("body", [None, {}, {"target": "unlisted"}, {"target": []}])
def test_builder_rejects_invalid_build_requests(builder, body):
    status, response = request(
        builder,
        "POST",
        "/api/v1/firmware/builds",
        body=body,
        token="test-admin-token",
    )
    assert status == 422
    assert "detail" in response


def test_build_submission_and_status_polling_preserve_queued_state(
    builder, monkeypatch
):
    monkeypatch.setattr(server, "_build", lambda job_id, target: None)
    status, queued = request(
        builder,
        "POST",
        "/api/v1/firmware/builds",
        body={"target": "output-esp32"},
        token="test-admin-token",
        idempotency_key="d8e1d748-9582-4a65-aa85-4d149b8afc9f",
    )
    assert status == 202
    assert queued["status"] == "queued"
    status, listed = request(
        builder, "GET", "/api/v1/firmware/builds", token="test-admin-token"
    )
    assert status == 200
    assert listed["items"][0]["status"] == "queued"
    assert server.active_build == queued["id"]
    assert "idempotency_key" not in listed["items"][0]
    status, retried = request(
        builder,
        "POST",
        "/api/v1/firmware/builds",
        body={"target": "output-esp32"},
        token="test-admin-token",
        idempotency_key="d8e1d748-9582-4a65-aa85-4d149b8afc9f",
    )
    assert status == 202
    assert retried["id"] == queued["id"]


def test_builder_clears_device_secrets_from_sdkconfig(tmp_path):
    sdkconfig = tmp_path / "sdkconfig"
    sdkconfig.write_text(
        'CONFIG_DBMAP_WIFI_SSID="private-network"\n'
        'CONFIG_DBMAP_WIFI_PASSWORD="private-password"\n'
        'CONFIG_DBMAP_BOOTSTRAP_TOKEN="private-token"\n',
        encoding="utf-8",
    )
    server._clear_device_secrets(sdkconfig)
    result = sdkconfig.read_text(encoding="utf-8")
    for name in server.SECRET_CONFIG:
        assert f'{name}=""' in result
    assert "private-" not in result


def test_install_hub_ca_copies_trust_anchor_into_build_project(tmp_path, monkeypatch):
    ca_file = tmp_path / "ca.crt"
    ca_file.write_text("public hub CA certificate", encoding="utf-8")
    project_dir = tmp_path / "project"
    monkeypatch.setattr(server, "HUB_CA_FILE", ca_file)

    server._install_hub_ca(project_dir)

    assert (project_dir / "main" / "root_ca.pem").read_text(encoding="utf-8") == (
        "public hub CA certificate"
    )


def test_install_hub_ca_fails_with_actionable_message(tmp_path, monkeypatch):
    for ca_file in (tmp_path / "missing-ca.crt", tmp_path / "empty-ca.crt"):
        ca_file.touch(exist_ok=True)
        monkeypatch.setattr(server, "HUB_CA_FILE", ca_file)

        with pytest.raises(
            RuntimeError, match="mount shared/trust/ca.crt into firmware-builder"
        ):
            server._install_hub_ca(tmp_path / "project")


def test_sdkconfig_string_reads_firmware_version(tmp_path):
    sdkconfig = tmp_path / "sdkconfig"
    sdkconfig.write_text('CONFIG_DBMAP_FIRMWARE_VERSION="1.2.3"\n', encoding="utf-8")

    assert (
        server._sdkconfig_string(sdkconfig, "CONFIG_DBMAP_FIRMWARE_VERSION") == "1.2.3"
    )


def test_version_numbering_is_independent_by_series(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "JOBS", tmp_path)
    for version in ("0.8.45", "0.9.8"):
        server._persist({"id": version, "firmware_version": version})
    assert server._next_firmware_version("0.8.0") == "0.8.46"
    assert server._next_firmware_version("0.9.0") == "0.9.9"
    assert server._next_firmware_version("0.7.0") == "0.7.0"


def test_sdkconfig_syncs_app_project_ver_from_defaults(tmp_path):
    sdkconfig = tmp_path / "sdkconfig"
    sdkconfig.write_text(
        "# CONFIG_APP_PROJECT_VER_FROM_CONFIG is not set\n"
        'CONFIG_APP_PROJECT_VER="0.1.4"\n',
        encoding="utf-8",
    )
    server._ensure_sdkconfig_flag(sdkconfig, "CONFIG_APP_PROJECT_VER_FROM_CONFIG")
    server._set_sdkconfig_string(sdkconfig, "CONFIG_APP_PROJECT_VER", "0.1.15")
    text = sdkconfig.read_text(encoding="utf-8")
    assert "CONFIG_APP_PROJECT_VER_FROM_CONFIG=y" in text
    assert server._sdkconfig_string(sdkconfig, "CONFIG_APP_PROJECT_VER") == "0.1.15"


def test_short_error_keeps_job_list_to_one_line():
    dump = (
        "ESP-IDF firmware build failed.\n[969/1011] Building C object esp-idf/spiffs\n"
        + ("x" * 400)
    )
    assert server._short_error(dump) == "ESP-IDF firmware build failed."
    assert "Building C object" not in server._short_error(dump)
    long_line = "error: " + ("a" * 200)
    summary = server._short_error(long_line)
    assert "\n" not in summary
    assert len(summary) <= 160
    assert summary.endswith("…")


def test_toolchain_check_requires_pinned_esp_idf_version(tmp_path, monkeypatch):
    log_path = tmp_path / "toolchain.log"
    monkeypatch.setattr(
        server, "_run_stage", lambda command, cwd, log_path: (0, "ESP-IDF v5.4.4")
    )
    server._check_toolchain("output-esp32", tmp_path, log_path)

    monkeypatch.setattr(
        server, "_run_stage", lambda command, cwd, log_path: (0, "ESP-IDF v5.3.0")
    )
    with pytest.raises(RuntimeError, match="pinned ESP-IDF toolchain check failed"):
        server._check_toolchain("output-esp32", tmp_path, log_path)


def test_build_list_keeps_older_artifacts_visible(builder):
    _, _, jobs = builder
    for number in range(101):
        job_id = f"00000000-0000-0000-0000-{number:012d}"
        (jobs / f"{job_id}.json").write_text(
            json.dumps({"id": job_id, "status": "succeeded", "target": "output-esp32"}),
            encoding="utf-8",
        )

    status, result = request(
        builder, "GET", "/api/v1/firmware/builds", token="test-admin-token"
    )

    assert status == 200
    assert len(result["items"]) == 101
    assert result["pagination"]["page_size"] == 200


def test_artifact_flash_manifest_contains_only_nvs_preserving_offsets(tmp_path):
    build_dir = tmp_path / "build"
    components = {
        "0x1000": ("bootloader/bootloader.bin", b"bootloader"),
        "0x8000": ("partition_table/partition-table.bin", b"partitions"),
        "0x10000": ("ota_data_initial.bin", b"otadata"),
        "0x20000": ("esp-output.bin", b"application"),
    }
    flash_files = {}
    for offset, (relative_path, content) in components.items():
        path = build_dir / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        flash_files[offset] = relative_path
    (build_dir / "flasher_args.json").write_text(
        json.dumps({"flash_files": flash_files}),
        encoding="utf-8",
    )
    entries = server._artifact_entries(
        build_dir,
        {
            "0x1000": "bootloader.bin",
            "0x8000": "partition-table.bin",
            "0x10000": "ota_data_initial.bin",
            "0x20000": "esp-output.bin",
        },
    )
    assert [(entry["offset"], entry["name"]) for entry in entries] == [
        ("0x1000", "bootloader.bin"),
        ("0x8000", "partition-table.bin"),
        ("0x10000", "ota_data_initial.bin"),
        ("0x20000", "esp-output.bin"),
    ]

    flash_files["0x9000"] = "esp-output.bin"
    (build_dir / "flasher_args.json").write_text(
        json.dumps({"flash_files": flash_files}),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="Unexpected ESP-IDF flash offset"):
        server._artifact_entries(
            build_dir,
            {
                "0x1000": "bootloader.bin",
                "0x8000": "partition-table.bin",
                "0x10000": "ota_data_initial.bin",
                "0x20000": "esp-output.bin",
            },
        )


def test_artifact_download_and_explicit_delete(builder):
    _, artifacts, jobs = builder
    build_id = "a13b1d81-e93d-49b0-b31c-5b88dc1722a1"
    artifact_dir = artifacts / build_id
    artifact_dir.mkdir()
    bundle = artifact_dir / "firmware.zip"
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps({"target": "output-esp32", "firmware_version": "0.1.4"}),
        )
    bundle.chmod(0o600)
    job = {
        "id": build_id,
        "target": "output-esp32",
        "status": "succeeded",
        "stage": "complete",
        "artifact": {
            "sha256": server.hashlib.sha256(bundle.read_bytes()).hexdigest(),
            "size_bytes": bundle.stat().st_size,
        },
    }
    (jobs / f"{build_id}.json").write_text(json.dumps(job), encoding="utf-8")
    status, downloaded = request(
        builder,
        "GET",
        f"/api/v1/firmware/builds/{build_id}/artifact",
        token="test-admin-token",
    )
    assert status == 200
    assert downloaded[:2] == b"PK"
    status, deleted = request(
        builder,
        "DELETE",
        f"/api/v1/firmware/builds/{build_id}",
        token="test-admin-token",
    )
    assert status == 200
    assert deleted["status"] == "deleted"
    assert not artifact_dir.exists()


def test_ear_fast_gate_missing_script_raises(monkeypatch, tmp_path):
    firmware_root = tmp_path / "firmware"
    firmware_root.mkdir()
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    monkeypatch.setattr(server, "FIRMWARE_ROOT", firmware_root)
    monkeypatch.setattr(server, "ARTIFACTS", artifacts)
    log_path = tmp_path / "build.log"
    log_path.write_text("", encoding="utf-8")
    with pytest.raises(RuntimeError, match="fast test gate script is missing"):
        server._run_ear_fast_gate(log_path)


def test_ear_fast_gate_nonzero_exit_raises(monkeypatch, tmp_path):
    firmware_root = tmp_path / "firmware"
    scripts = firmware_root / "scripts"
    scripts.mkdir(parents=True)
    gate = scripts / "run_firmware_fast_gate.sh"
    gate.write_text("#!/bin/bash\necho gate-boom\nexit 7\n", encoding="utf-8")
    gate.chmod(0o755)
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    monkeypatch.setattr(server, "FIRMWARE_ROOT", firmware_root)
    monkeypatch.setattr(server, "ARTIFACTS", artifacts)
    log_path = tmp_path / "build.log"
    log_path.write_text("", encoding="utf-8")
    with pytest.raises(RuntimeError, match="fast test gate failed"):
        server._run_ear_fast_gate(log_path)
    assert "gate-boom" in log_path.read_text(encoding="utf-8")


def test_ear_fast_gate_success(monkeypatch, tmp_path):
    firmware_root = tmp_path / "firmware"
    scripts = firmware_root / "scripts"
    scripts.mkdir(parents=True)
    gate = scripts / "run_firmware_fast_gate.sh"
    gate.write_text("#!/bin/bash\necho gate-ok\nexit 0\n", encoding="utf-8")
    gate.chmod(0o755)
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    monkeypatch.setattr(server, "FIRMWARE_ROOT", firmware_root)
    monkeypatch.setattr(server, "ARTIFACTS", artifacts)
    log_path = tmp_path / "build.log"
    log_path.write_text("", encoding="utf-8")
    server._run_ear_fast_gate(log_path)
    text = log_path.read_text(encoding="utf-8")
    assert "gate-ok" in text
    assert "Running Ear firmware fast test gate" in text


@pytest.mark.parametrize(
    ("target", "profile"),
    [
        ("ear-esp32-s3", "../production"),
        ("ear-esp32-s3", None),
        ("ear-esp32-s3", []),
        ("output-esp32", "production"),
    ],
)
def test_build_rejects_invalid_diagnostic_profile(builder, target, profile):
    status, response = request(
        builder,
        "POST",
        "/api/v1/firmware/builds",
        body={"target": target, "profile": profile},
        token="test-admin-token",
    )
    assert status == 422
    assert "diagnostic profile" in response["detail"]


def test_ear_profile_submission_and_idempotency(builder, monkeypatch):
    monkeypatch.setattr(server, "_build", lambda job_id, target: None)
    key = "d8e1d748-9582-4a65-aa85-4d149b8afc9f"

    def submit(**values):
        return request(
            builder,
            "POST",
            "/api/v1/firmware/builds",
            body={"target": "ear-esp32-s3", **values},
            token="test-admin-token",
            idempotency_key=key,
        )

    status, queued = submit(profile="production")
    assert status == 202
    assert queued["profile"] == "production"
    assert submit(profile="production")[1]["id"] == queued["id"]
    assert submit(profile="pcm-verification")[0] == 409
    assert submit()[0] == 409


@pytest.mark.parametrize(
    ("profile", "mismatch_phase"),
    [
        (None, None),
        ("production", None),
        ("production", "configuration"),
        ("production", "build"),
    ],
)
def test_profile_build_checks_generated_settings_and_keeps_catalog_shape(
    monkeypatch, tmp_path, profile, mismatch_phase
):
    project = tmp_path / "project"
    project.mkdir()
    platform = tmp_path / "platform"
    platform.mkdir()
    (platform / "VERSION").write_text("0.2.0\n", encoding="utf-8")
    artifact_root = tmp_path / "artifacts"
    jobs = artifact_root / ".jobs"
    jobs.mkdir(parents=True)
    monkeypatch.setattr(server, "ARTIFACTS", artifact_root)
    monkeypatch.setattr(server, "JOBS", jobs)
    target = "ear-esp32-s3"
    monkeypatch.setitem(
        server.TARGETS,
        target,
        {
            **server.TARGETS[target],
            "project": project,
            "components": platform,
            "extra_component_trees": [],
        },
    )
    monkeypatch.setattr(server, "_install_hub_ca", lambda _: None)
    monkeypatch.setattr(server, "_check_toolchain", lambda *_: None)
    monkeypatch.setattr(server, "_run_ear_fast_gate", lambda *_, **_options: None)
    monkeypatch.setattr(server, "_next_firmware_version", lambda _: "0.8.43")
    monkeypatch.setattr(server, "_artifact_entries", lambda *_: [])
    base = 'CONFIG_DBMAP_FIRMWARE_VERSION="0.8.0"\nCONFIG_DBMAP_EAR_AE_SIG_CAPTURE=y\n'
    (project / "sdkconfig.defaults").write_text(base, encoding="utf-8")
    overlay = server.dbmap_config.diagnostic_overlay("production")
    repo = Path(__file__).resolve().parents[2]
    overlay_text = (repo / "firmware/esp-ear" / overlay).read_text(encoding="utf-8")
    (project / overlay).write_text(overlay_text, encoding="utf-8")
    calls = []

    def fake_idf(command, cwd, _log):
        calls.append(command)
        path = cwd / "sdkconfig"
        actual = (
            base + (overlay_text if profile else "")
            if command[-2:] == ["set-target", "esp32s3"]
            else path.read_text()
        )
        phase = "configuration" if command[-1] == "esp32s3" else "build"
        if phase == mismatch_phase:
            actual += "CONFIG_DBMAP_EAR_AE_SIG_CAPTURE=y\n"
        path.write_text(actual, encoding="utf-8")
        if phase == "build":
            (cwd / "build").mkdir()
            (cwd / "build/project_description.json").write_text(
                json.dumps(
                    {
                        "target": "esp32s3",
                        "project_version": "0.8.43",
                        "git_revision": "v5.4.4",
                    }
                )
            )
        return 0, ""

    monkeypatch.setattr(server, "_run_stage", fake_idf)
    job_id = "fake-job"
    server._persist(
        {"id": job_id, "target": target, **({"profile": profile} if profile else {})}
    )
    server._build(job_id, target)
    job = server._get_job(job_id)
    assert all(
        (f"SDKCONFIG_DEFAULTS=sdkconfig.defaults;{overlay}" in call) == bool(profile)
        for call in calls
    )
    generated = job["diagnostics"]["generated"]
    if mismatch_phase is not None:
        assert job["status"] == "failed"
        assert f"mismatch after {mismatch_phase}" in job["error"]
        assert (
            "CONFIG_DBMAP_EAR_AE_SIG_CAPTURE: requested n, generated y" in job["error"]
        )
        assert generated[mismatch_phase]["mismatches"]
        assert not (artifact_root / job_id / "firmware.zip").exists()
        assert len(calls) == (1 if mismatch_phase == "configuration" else 2)
    else:
        assert job["status"] == "succeeded"
        assert len(calls) == 2
        for phase in ("configuration", "build"):
            settings = generated[phase]["settings"]
            if profile:
                assert settings == job["diagnostics"]["requested"]
            else:
                assert job["diagnostics"]["requested"] == {}
                assert settings["CONFIG_DBMAP_EAR_AE_SIG_CAPTURE"] is True
            assert generated[phase]["mismatches"] == []
        with zipfile.ZipFile(artifact_root / job_id / "firmware.zip") as bundle:
            manifest = json.loads(bundle.read("manifest.json"))
        assert manifest["target"] == target
        assert "diagnostics" not in manifest
        assert "profile" not in manifest
        assert manifest["config"]["product"]["dbmap"]["observation"][
            "EAR_AE_SIG_CAPTURE"
        ] is (profile is None)

def test_build_history_server_pages_and_filter(builder):
    _, _, jobs = builder
    for index, status in enumerate(("succeeded", "deleted", "running", "failed")):
        job_id = f"00000000-0000-0000-0000-{index:012d}"
        (jobs / f"{job_id}.json").write_text(json.dumps({
            "id": job_id, "status": status, "created_at": index + 1,
        }))
    path = "/api/v1/firmware/builds?page_size=1&status=not_deleted&order=oldest"
    code, first = request(builder, "GET", path, token="test-admin-token")
    assert code == 200
    assert first["pagination"]["total_count"] == 3
    assert first["active_count"] == 1 and first["deleted_count"] == 1
    assert first["items"][0]["status"] == "succeeded"
    snapshot = first["pagination"]["snapshot_id"]
    code, second = request(builder, "GET", f"{path}&page=2&snapshot_id={snapshot}", token="test-admin-token")
    assert code == 200
    assert second["items"][0]["status"] == "running"
    code, _ = request(builder, "GET", "/api/v1/firmware/builds?page_size=501", token="test-admin-token")
    assert code == 422


def test_builder_delegates_hub_session_and_fails_closed(builder, monkeypatch):
    from urllib.error import HTTPError, URLError

    monkeypatch.setattr(server, "AUTHORIZATION_URL", "https://hub:8443/api/v1/firmware/build-authorization")
    monkeypatch.setattr(server.ssl, "create_default_context", lambda **_: object())

    class Authorized:
        status = 204

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    def authorize(req, **_):
        assert req.full_url == server.AUTHORIZATION_URL
        token = req.get_header("Authorization")
        if token == "Bearer session-admin":
            return Authorized()
        if token == "Bearer session-member":
            raise HTTPError(req.full_url, 403, "Denied", {}, None)
        raise URLError("unavailable")

    monkeypatch.setattr(server.urllib.request, "urlopen", authorize)
    path = "/api/v1/firmware/targets"
    assert request(builder, "GET", path, token="session-admin")[0] == 200
    assert request(builder, "GET", path, token="session-member")[0] == 403
    assert request(builder, "GET", path, token="test-admin-token")[0] == 503
    assert request(builder, "GET", path)[0] == 401
