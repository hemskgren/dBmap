"""Replay shared MQTT retry and Stage 3 callback sequences on the host."""

import os
import re
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
COMPONENT = HERE.parent
FUNCTIONS = (
    "cancel_timer",
    "arm_oneshot",
    "defer_mqtt_op",
    "arm_recovery_timer",
    "clear_watchdog",
    "begin_attempt",
    "fail_attempt",
    "start_mqtt_attempt",
    "arm_progress_timer",
    "try_reconnect",
    "schedule_reconnect",
    "reconnect_timer_cb",
    "connect_watchdog_cb",
    "mqtt_on_connect_watchdog",
    "stable_timer_cb",
    "on_connected",
    "on_disconnected",
    "note_verified_progress",
    "mqtt_event",
    "sp_mqtt_request_reconnect",
)


def source_function(source: str, name: str) -> str:
    # Selected definitions use the repository's column-zero closing brace convention.
    match = re.search(
        rf"^(?:static )?(?:void|bool|uint32_t|esp_err_t) {name}\([^;{{]*\)\n\{{\n.*?^\}}",
        source,
        re.MULTILINE | re.DOTALL,
    )
    if match is None:
        raise ValueError(f"Cannot find {name} in hub_mqtt.c")
    return match[0]


def main() -> int:
    source = (COMPONENT / "hub_mqtt.c").read_text()
    supervisor = (COMPONENT / "connectivity_supervisor.c").read_text()
    with tempfile.TemporaryDirectory(prefix="sp-mqtt-replay-") as directory:
        temp = Path(directory)
        (temp / "mqtt_replay_slice.h").write_text(
            "\n\n".join(
                [source_function(source, name) for name in FUNCTIONS]
                + [
                    source_function(supervisor, "sp_connectivity_note_wifi_has_ip"),
                    source_function(supervisor, "s3_on_got_ip"),
                ]
            )
        )
        binary = temp / "replay"
        subprocess.run(
            [
                os.environ.get("CC", "cc"),
                "-std=c11",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-I",
                temp,
                "-I",
                COMPONENT / "include",
                "-I",
                HERE,
                COMPONENT / "backoff.c",
                COMPONENT / "mqtt_progress.c",
                COMPONENT / "connectivity_stage3_sm.c",
                HERE / "replay_mqtt_reconnect.c",
                "-o",
                binary,
            ],
            check=True,
        )
        return subprocess.run([binary], check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
