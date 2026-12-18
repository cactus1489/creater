"""Explicit project-local audio configuration, mixing and stream validation."""

from dataclasses import asdict, dataclass
import hashlib
import json
import math
from pathlib import Path
import re

from app.editor.local_reel import PROJECT_ROOT, run_tool


AUDIO_EXTENSIONS = {".wav", ".mp3", ".m4a", ".flac", ".ogg", ".opus", ".aac", ".wma"}
# Disallow concat/HLS/other reference-based demuxers, even under a valid suffix.
AUDIO_FORMATS = "wav,mp3,mov,flac,ogg,aac,asf"


@dataclass(frozen=True)
class AudioSettings:
    voice: str | None = None
    background_music: str | None = None
    voice_volume: float = 1.0
    music_volume: float = 0.15
    music_fade_out_seconds: float = 2.0
    duration_tolerance_seconds: float = 0.1

    def __post_init__(self):
        for name in ("voice", "background_music"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"{name}: 명시적인 로컬 파일 경로가 필요합니다.")
        for name, minimum, maximum in (("voice_volume", 0, 4), ("music_volume", 0, 4),
                                       ("music_fade_out_seconds", 0, 300),
                                       ("duration_tolerance_seconds", 0.001, 0.1)):
            value = getattr(self, name)
            if (type(value) not in (int, float) or not math.isfinite(value)
                    or not minimum <= value <= maximum):
                raise ValueError(f"{name}: {minimum}~{maximum} 범위의 유한한 수가 필요합니다.")

    def mix_settings(self):
        return {key: value for key, value in asdict(self).items() if key not in ("voice", "background_music")}


def _local_path(declared: str, base: Path) -> Path:
    # Reject URLs, protocols and UNC paths before touching the filesystem.
    if ("://" in declared or declared.startswith(("//", "\\\\"))
            or (re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", declared)
                and not re.match(r"^[A-Za-z]:[\\/]", declared))):
        raise ValueError("오디오는 URL/프로토콜/네트워크 경로를 사용할 수 없습니다.")
    path = Path(declared)
    path = (path if path.is_absolute() else base / path).resolve()
    if not path.is_relative_to(PROJECT_ROOT.resolve()) or any(":" in part for part in path.parts[1:]):
        raise ValueError("오디오 입력과 설정은 프로젝트 내부의 로컬 파일이어야 합니다.")
    return path


def load_audio_settings(script: Path, config: Path | None = None, *,
                        voice: str | None = None, background_music: str | None = None):
    base = script.resolve().parent
    values = {}
    if config is not None:
        path = _local_path(str(config), Path.cwd())
        if path.suffix.lower() != ".json":
            raise ValueError("오디오 설정은 JSON 파일이어야 합니다.")
        values = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(values, dict) or set(values) - set(AudioSettings.__dataclass_fields__):
            raise ValueError("지원하지 않는 오디오 설정 구조입니다.")
        base = path.parent
    values = dict(values)
    if voice is not None:
        values["voice"] = voice
    if background_music is not None:
        values["background_music"] = background_music
    return AudioSettings(**values), base


def _finite(value, description):
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{description}을 확인할 수 없습니다.") from None
    if not math.isfinite(result):
        raise ValueError(f"{description}이 유한하지 않습니다.")
    return result


def resolve_audio_inputs(settings: AudioSettings, base: Path, ffprobe: Path) -> list[dict]:
    records = []
    for role in ("voice", "background_music"):
        declared = getattr(settings, role)
        if declared is None:
            continue
        path = _local_path(declared, base)
        if path.suffix.lower() not in AUDIO_EXTENSIONS:
            raise ValueError(f"{role}: 지원하지 않는 오디오 확장자입니다.")
        if not path.is_file():
            raise FileNotFoundError(f"{role}: 지정한 로컬 오디오 파일이 없습니다: {path.name}")
        data = json.loads(run_tool([str(ffprobe), "-v", "error", "-protocol_whitelist", "file,pipe",
                                    "-format_whitelist", AUDIO_FORMATS,
                                    "-show_streams", "-show_format", "-of", "json", str(path)]))
        streams = [s for s in data.get("streams", []) if s.get("codec_type") == "audio"]
        if not streams:
            raise ValueError(f"{role}: 오디오 스트림이 없습니다.")
        duration = _finite(streams[0].get("duration", data.get("format", {}).get("duration")), "입력 오디오 길이")
        if duration <= 0:
            raise ValueError(f"{role}: 오디오 길이는 양수여야 합니다.")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        records.append({"role": role, "path": str(path), "sha256": digest, "duration_seconds": duration})
    return records


def audio_arguments(records: list[dict], settings: AudioSettings, duration: float, *, sound_effects=None):
    """Return input and output options; video is always FFmpeg input zero."""
    if not records and not sound_effects:
        return [], ["-an"]
    inputs, filters, labels = [], [], []
    for index, record in enumerate(records, start=1):
        music = record["role"] == "background_music"
        if music:
            inputs += ["-stream_loop", "-1"]
        inputs += ["-protocol_whitelist", "file,pipe", "-format_whitelist", AUDIO_FORMATS,
                   "-i", record["path"]]
        volume = settings.music_volume if music else settings.voice_volume
        chain = (f"[{index}:a:0]asetpts=PTS-STARTPTS,aresample=48000,"
                 f"aformat=sample_fmts=fltp:channel_layouts=stereo,volume={volume},"
                 f"atrim=duration={duration},apad=whole_dur={duration},atrim=duration={duration}")
        fade = min(settings.music_fade_out_seconds, duration)
        if music and fade > 0:
            chain += f",afade=t=out:st={duration-fade}:d={fade}"
        label = f"audio{index}"
        filters.append(chain + f"[{label}]")
        labels.append(f"[{label}]")
    if sound_effects:
        from app.editor.scene_effects import append_sound_effects
        append_sound_effects(inputs, filters, labels, records, sound_effects, duration)
    filters.append("".join(labels) + f"amix=inputs={len(labels)}:duration=longest:normalize=0:dropout_transition=0,"
                   "alimiter=limit=0.95:level=0:latency=1[mixed_audio]")
    return inputs, ["-filter_complex", ";".join(filters), "-map", "[mixed_audio]",
                    "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]


def validate_audio_probe(data: dict, expected_duration: float, tolerance: float) -> dict:
    videos = [s for s in data.get("streams", []) if s.get("codec_type") == "video"]
    audios = [s for s in data.get("streams", []) if s.get("codec_type") == "audio"]
    if len(videos) != 1 or len(audios) != 1:
        raise ValueError("영상과 오디오 스트림이 각각 정확히 하나 있어야 합니다.")
    video, audio = videos[0], audios[0]
    vd = _finite(video.get("duration"), "영상 스트림 길이")
    ad = _finite(audio.get("duration"), "오디오 스트림 길이")
    vs = _finite(video.get("start_time"), "영상 시작 시각")
    ats = _finite(audio.get("start_time"), "오디오 시작 시각")
    if (vd <= 0 or ad <= 0 or abs(vd-expected_duration) > tolerance
            or abs(ad-expected_duration) > tolerance or abs(vd-ad) > tolerance
            or abs(vs) > tolerance or abs(ats) > tolerance or abs(vs-ats) > tolerance):
        raise ValueError("영상·오디오 길이 또는 시작 시각이 허용 오차를 벗어났습니다.")
    if audio.get("codec_name") != "aac" or str(audio.get("sample_rate")) != "48000" or audio.get("channels") != 2:
        raise ValueError("오디오 출력 규격은 AAC/48kHz/stereo여야 합니다.")
    return {"audio_codec": "aac", "audio_duration_seconds": ad, "video_duration_seconds": vd,
            "audio_video_duration_difference_seconds": abs(vd-ad), "audio_sample_rate": 48000,
            "audio_channels": 2}
