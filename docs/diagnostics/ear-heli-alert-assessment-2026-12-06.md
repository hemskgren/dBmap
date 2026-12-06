# Helicopter and alert assessment investigation (2026-12-06)

Investigation of repeated BBC helicopter playback producing both
`AIRCRAFT > Helicopter` and `ALARM` / `SE_PUBLIC_ALERT` assessments.
No firmware, threshold, or architecture change was made.

An earlier Grok TUI session collected the device list, firmware versions,
and open-issue inventory, then stopped before observations, playback, and
this report. Those device facts were rechecked and reused.

## Test conditions

| Item | Value |
| --- | --- |
| Hub | Local Hub, `GET /api/v1/observations` via `scripts/hub_event_track.py list` |
| Snapshots | `841` (historical page, 200 newest of 841) and `895` (after controlled playback, 200 newest of 895) |
| Player | Home Assistant `media_player.vardagsrum`, volume **0.25** |
| BBC clip | `http://192.168.96.5/dbmap/bbc_helicopter_nhu0509724.mp3`, duration 81 s. HA `play_media` verified `playing` at 2026-12-06T14:51:06Z. Player later reported the clip finished (`media_position_updated_at` 14:52:27Z). |
| Faran över | Official MCF URL, duration 38 s. HA verified `playing` at 14:53:42Z. `media_stop` accepted at 14:55:32Z. |
| USB | Only `/dev/ttyACM2`, by-id `usb-1a86_USB_Single_Serial_5D16090833-if00`. Boot line: `node_id=EAR-004 firmware_version=0.9.7`. Log: `usb-ear-ttyACM2-5D16090833.txt` in this directory. |
| Classifier | `1.1` on every EAR |

Playback was one pass of each clip, with the BBC observation ended before
Faran över started. Mono EARs were not on USB.

### Firmware and microphones (`scripts/hub_admin.py show`)

| Node | Firmware | Mics configured / live | Mic health at inspection | Role in this test |
| --- | --- | --- | --- | --- |
| EAR-001 | 0.8.0 | 1 / 1 | `disconnected_suspected`, RMS −120 dBFS, `digital_silence` | No observations. Not a classifier comparison. |
| EAR-002 | 0.9.5 | 1 / 1 | `signal_present` | Historical ALARM only. Silent during the controlled passes. |
| EAR-003 | 0.8.0 | 1 / 1 | `signal_present` | Historical helicopter, alert, and one concurrent pair. Silent during the controlled passes. |
| EAR-004 | 0.9.7 | 2 / 2 | `signal_present`, both channels active | USB device. Controlled BBC → helicopter. Controlled Faran över → alert. |

Reported diag counters include `pol_*`, `obs_*`, and `mic_pcm_overwrites`.
EAR-004 USB also prints `ear_dec` AS-001, AS-002, CE, and policy lines, plus
L0 window lines. That is enough to separate a per-window gate reject from
the assessment stored on the Hub. EAR-002 and EAR-003 were not on the
console, so their historical alerts do not have per-window gate lines.

## Historical hour (before the controlled passes)

Source: snapshot 841, reports with `received_time_utc` from 13:44Z to 14:36Z.
Semantics: one lifecycle per `(node_id, observation_id)`. Assessments are
`acoustic.assessment` (`ear_hyp_v2`).

| Start (event time) | Node | Assessment actually published | Episode | Notes |
| --- | --- | --- | --- | --- |
| 13:44:32Z | EAR-004 | `ALARM`, then `ALARM > SE_PUBLIC_ALERT` | 142 s | Confidence jumps once, then stays at 0.880 / 0.886 |
| 13:50:47Z | EAR-003 | `ALARM` only | 63 s | Confidence frozen at 0.770 |
| 13:59:29Z | EAR-002 | `ALARM` only | 87 s | Confidence frozen at 0.833 after the first periodic |
| 14:16:22Z | EAR-003 | `AIRCRAFT` then `AIRCRAFT > Helicopter` | 192 s | One confidence for the whole episode |
| 14:21:33Z | EAR-004 | `ALARM` only | 60 s | |
| 14:30:58Z | EAR-003 | `AIRCRAFT > Helicopter` | ~85 s | Interleaved with the next row |
| 14:31:31Z | EAR-003 | `ALARM` only | 176 s | Same node, overlapping the helicopter observation |

The overlapping pair is device-side, not a Hub merge. Sequence numbers
alternate (`3333` helicopter, `3341` alarm start, then odd/even). Several
pairs share `event_time_utc`, `interval_duration_ms`, and RMS to 0.1 dB
(for example both −43.7 dBFS at 14:31:31Z). The loudest helicopter window
in that pair is about −24 dBFS. The controlled pass below, at volume 0.25,
peaked near −42 dBFS on EAR-004 and did not open an alert.

Published interval spectra often fail the live gates. Example: EAR-003
helicopter periodic at 14:31:00Z has dominant 334 Hz and flatness 0.392.
That dominant sits in the AS-001/AS-002 overlap (300–450 Hz). Flatness is
above the AS-001 maximum (0.32) and inside the AS-002 maximum (0.42), while
crest 15 dB is above the AS-002 crest maximum (14 dB). Those numbers are
interval aggregates. They show acoustic overlap. They are not themselves
the matcher input.

## Controlled playback

Source: snapshot 895. Only EAR-004 opened observations.

### BBC, 14:51:06Z–about 14:52:27Z

Observation `76b17cb8-3bf6-4355-8cfc-f7f0e4fe4408`.

- START 14:51:23Z, path `AIRCRAFT`, confidence 0.732, no signature block.
- First PERIODIC event time 14:51:22Z, one second before START, path
  `AIRCRAFT > Helicopter`, confidence 0.732 / 0.682.
- That confidence is the admission distance. USB: one AS-001 match,
  `seq=11403 gate=match dist=4.59 rms=-42.48 bg=-46.69`. Leaf confidence
  `0.95 - 0.35 * (4.59/6) = 0.682`. The next window is
  `seq=11404 gate=distance dist=6.80` and does not match.
- Same window `seq=11403` is `AS002 gate=dominant` and `allow=0`.
  Zero windows in the BBC capture had `allow=1`.
- PERIODIC reports continue through event time 14:53:10Z, after the clip
  has finished, still labeled helicopter, with flatness about 0.52–0.58.
  USB rejects those later windows on dominant or flatness.
- END received 14:53:21Z, event time **14:52:20Z**, interval **60108 ms**,
  episode 117351 ms, termination `natural`, same frozen helicopter path.
  The END interval covers the same minute already reported as 6 s PERIODICs,
  and its event time is earlier than PERIODICs that were received before it.

USB during the clip: AS-001 gates were 1 match, then `rms`, `dominant`,
`flatness`, or `distance`. AS-002 rejects were `dominant` or `rms`.
No window qualified for both.

### Faran över, 14:53:42Z

Observation `d218c4ac-52bf-4605-8696-f4ea3f551677`.

- USB promotes once: `seq=11547 as002=qualified decision=1 profile=2`
  at streak 3. The streak then runs `allow=1` through `seq=11571` (25 windows).
- Hub START is `ALARM` 0.834. The next PERIODIC is already
  `ALARM > SE_PUBLIC_ALERT` at the 0.95 cap, and it stays there.
- Siren-like published windows (dominant 343.75 Hz, flatness about 0.18)
  last about 20 s. Later PERIODICs are broadband (dominant under 300 Hz,
  flatness above 0.5) and are still labeled `SE_PUBLIC_ALERT`.
- END is a 1000 ms interval at 14:55:10Z, episode 84 s. That matches
  signature-absence END (about one window) after the 60 s absence hold,
  not the 60 s overlapping END used for the helicopter observation.
- No AS-001 promotion during this clip.

EAR-002 and EAR-003 published nothing for either controlled clip.
EAR-001 remained in digital silence.

## What is intentional

- AS-001 START is parent `AIRCRAFT`. Helicopter is added on PERIODIC and END
  (`ear_cls_as001`, `as001_maybe_deepen`).
- AS-002 START can be `ALARM` and deepen to `SE_PUBLIC_ALERT` after five
  tonal windows (`EAR_SIREN_SE_MIN_STREAK`). Leaf `FARAN_OVER` is not set
  by the shared siren evidence.
- Promotion allows a second observation when the open one has a different
  profile id (`select_primary` skips only the same `relevance_profile_id`).
  Two slots are enough for helicopter and alert at once.
- AS-002 absence hold defaults to 60 s so a short gap does not end a siren
  (`DBMAP_EAR_OBS_AS002_SIGNATURE_ABSENCE_HOLD_MS`). A tonal vote resets
  that timer for every open AS-002 binding, from the global siren window,
  not from a source identity.
- Non-AS-002 bindings whose candidate has exited stay open until the
  detached watchdog, also default 60 s
  (`DBMAP_EAR_OBS_DETACHED_END_TIMEOUT_MS`). The END interval is
  `(detached_since, now)`.

## Confirmed defects

1. **Assessment is frozen at admission and kept after the gates fail.**
   One AS-001 window (`dist=4.59`) labels every later report, including
   post-clip noise. AS-002 confidence stays at the value captured when the
   streak was long, including PERIODICs whose published spectra are not
   tonal. `as001_maybe_deepen` always reapplies `snap.relevance_match_distance`.
   Siren refinement runs only when
   `candidate.last_window_seq == snap.window_seq`
   (`ear_sig_product.c`). A binding that does not own the current window
   never deepens and never clears.

2. **Helicopter END overlaps earlier PERIODICs.** On 0.9.7 the END event
   time is the detach instant and the interval is the full ~60 s watchdog.
   Receivers that sort by event time place END before later PERIODICs.
   The same shape is on EAR-003 observation `7ae17c7d` (END event 14:31:24Z,
   interval 60014 ms, received after PERIODICs through 14:32:16Z).
   Faran över END does not do this. It uses the signature-absence path.

3. **The same node can publish both assessments for one playback.**
   EAR-003 at 14:30–14:34Z held helicopter and alert together, with
   duplicated measurement rows. That matches the two-profile rule. It is
   not Hub overwrite. At volume 0.25 on EAR-004 the siren dominant gate
   rejected the helicopter match window, so the split is not universal.

4. **PERIODIC event time can precede START.** START carries a fixed
   5000 ms interval and often no signature. The first PERIODIC interval
   starts about a second earlier. Episode duration on that first PERIODIC
   is about 5 s while the interval duration is 6 s.

5. **EAR-001 capture is digital silence.** `mic_pcm` classifies the only
   channel as `disconnected_suspected`. It cannot corroborate either
   signature. This is the open EAR-001 background/mic issue, not a
   classifier result.

## Suspected defects

- Historical EAR-003 and EAR-002 alerts never deepened to
  `SE_PUBLIC_ALERT`, while EAR-004 did on the next periodic. The frozen
  confidence (identical float for every report) fits the owner-seq refine
  rule, or an older 0.8.0 build that stamps admission evidence only.
  Those nodes were not on USB, so the gate streak was not observed.
- Office noise sits around −47 to −50 dBFS. USB shows activity
  `state=ACTIVE` with `enter=-45.0 exit=-55.0` at RMS −47. Absolute exit
  is below the room floor, so an episode that has entered does not leave
  when the clip stops. Relative-end flags were present (`rel_end=1`) and
  did not close the promoted observation before the 60 s watchdog.
- AS-001 dominant gate is 100–450 Hz and AS-002 is 300–750 Hz. The shared
  300–450 Hz band, plus flatness overlap 0.12–0.32, can accept both on a
  loud rotor window. The −24 dBFS EAR-003 windows are the plausible case.
  The volume 0.25 EAR-004 capture did not produce that window.

## Evidence limitations

- Mono EAR gate traces were not captured. One USB cable was connected, and
  it is EAR-004.
- Hub `signature` on a PERIODIC is an interval aggregate. A failed
  aggregate does not by itself prove the 1 s matcher rejected that second.
  The USB `ear_dec` lines are the matcher evidence, and they exist for
  EAR-004 only.
- HA verification shows player state, not acoustic level at each EAR.
- PCM overwrite counters stayed at 5 on EAR-004 through the capture
  (`overwrite=5`, `pcm_cap=16000`). This run does not show capture loss as
  the reason the two assessments differ. Issue #101 remains a separate
  rate-accounting question.
- `docs/acoustic-profiles/AS-002/PROFILE.md` still says no firmware matcher
  and no observation creator. The running classifier does both.

## Source references

- Gates: `firmware/products/dbmap/ear/signature_engine/include/ear_siren_se_public.h`,
  `firmware/products/dbmap/ear/acoustic_profile/as_profile_as001.c`
- Promotion of a second profile: `ear_promotion_policy.c` `select_primary`
- Frozen AS-001 distance and conditional AS-002 refine:
  `ear_obs_manager.c` `as001_maybe_deepen`, `ear_sig_product.c`
  `apply_siren_cls_evidence`
- 60 s detached END: `ear_obs_manager.c` detached watchdog,
  `DBMAP_EAR_OBS_DETACHED_END_TIMEOUT_MS`
- 60 s siren hold: `ear_obs_manager_on_as002_siren_window`
- Activity END hint uses the detector interval, and AS-002 ignores ambient
  END: `ear_observation.c` around the `DBMAP_ACTIVITY_EMIT_END` branch

## Recommended order

1. Fix observation closure and report time before retuning thresholds.
   After the qualifying windows stop, stop emitting that assessment.
   END must start at the last published interval, not replay the
   detached 60 s. Keep AS-002 gap tolerance explicit and shorter than a
   full extra minute of contradictory PERIODICs. This is the #113 contract.
2. Define whether one episode may emit two product observations.
   Today helicopter and alert are allowed together whenever both streaks
   qualify. If the product wants one assessment, block the second profile
   while the first binding is open, or require the gates to be disjoint
   in the 300–450 Hz band. This is #114 and #115, after the lifecycle
   contract.
3. Only then adjust AS-001/AS-002 thresholds, using a loud and a quiet
   BBC pass on a mono EAR that is actually hearing, plus the Faran över
   control already captured here.
4. Repair EAR-001 silence (#105) before using it as a mono control.
5. Keep #101 on PCM rate accounting. Do not treat overwrite counts from
   this capture as the assessment bug.
6. Correct the stale AS-002 profile page so it describes the live matcher.

## Related issues

- #101 PCM and DMA integrity. Not the cause of the split assessments here.
- #105 EAR-001 microphone anomaly. Confirmed still silent.
- #113 Observation lifecycle. Covers the open-after-evidence-stops behavior.
- #114 Multi-candidate verification. Covers the concurrent identities.
- #115 Decision and evidence fusion. Covers which signature becomes the
  published assessment.
