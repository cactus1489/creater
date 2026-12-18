# Local audio integration implementation plan

Scope: user-authorized local audio integration only. No personal voice discovery, synthesis, API, packages, or scheduler. Existing scene normalization remains silent; add explicit audio to final subtitle render only.

- [x] Add tests first for configuration/path restrictions, probe contracts, and real FFmpeg synthetic audio integration.
- [x] Add app/editor/audio.py: validated JSON settings, project-local input resolution and probing, bounded trim/pad/loop/mix/fade graph, AAC output.
- [x] Extend script_reel.py with optional audio-config/voice/background-music keyword inputs and CLI; preserve silent defaults and all existing strict video assertions. Decode both selected streams before publication.
- [x] Verify voice/music/both/neither, short/long/invalid audio, settings, paths, stream durations, decode; run existing full suite and compare existing JSON hashes.
- [x] Document usage, results and limits.

Configuration JSON keys: voice, background_music (paths relative to config file, otherwise script directory for CLI paths), voice_volume=1.0, music_volume=0.15, music_fade_out_seconds=2.0, duration_tolerance_seconds=0.1. All paths must resolve inside project. Only explicit paths are opened. CLI paths override config paths. No input audio means original silent behavior. Missing declared input is an error; music alone is supported.

Mix: independently resample to 48kHz/stereo and reset timestamps; trim/pad voice, loop music and trim/fade; mix without automatic normalization, limiter against clipping, AAC 192k. Validate exactly one expected audio stream, finite per-stream duration and start-time alignment within tolerance, full A/V decoding. No report or MP4 published before checks pass.

Review: static code review identified nested local reads via autodetected reference demuxers. Reproduced with a concat manifest disguised as mp3 and synthetic nested AAC. Both ffprobe and FFmpeg now restrict demuxers to wav/mp3/mov/flac/ogg/aac/asf, with two real-process regression tests requiring rejection before nested inputs. HLS disguised as mp3 was already rejected by installed FFmpeg 9.1; concat was the reproduced case. No private media was used. Interrupted the earlier full run to apply this fix; no existing JSON changed and no temporary JSON remained.

Final verification (2026-12-02): audio tests 14/14 passed in 18.766s. Full suite 177/177 (existing 163 + new 14), 292.916s, no skips. socket/socket.create_connection/getaddrinfo/urllib.request.urlopen were blocked during full run; outer network attempt count 0. Existing JSON 53/53 SHA256 unchanged, no new JSON persisted after temporary fixture cleanup. No photos or actual voice inputs used; fixtures are synthetic tones, non-personal test patterns, and existing synthetic test data. scene_media.py/local_reel.py and existing tests unchanged.

Commands: `.venv/Scripts/python.exe -B -m unittest discover -s tests -p test_audio.py -v`; full suite via unittest.defaultTestLoader.discover('tests') inside the above network blockers. SUNNY_TEST_FFMPEG points at the existing WinGet FFmpeg 9.1 executable; no installation. README documents explicit config paths and unsupported voice cloning, service integration, scheduling, normalization and ducking.
