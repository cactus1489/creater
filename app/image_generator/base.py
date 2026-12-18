"""Provider boundary. Future network adapters require separate authorization."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SceneChanges:
    clothing: str | None = None
    background: str | None = None
    location: str | None = None
    pose: str | None = None
    action: str | None = None
    hairstyle: str | None = None


@dataclass(frozen=True)
class ImageRequest:
    scene_id: int
    prompt: str
    negative_prompt: str
    width: int = 540
    height: int = 960
    subject_id: str | None = None
    reference_set_id: str | None = None
    consent_id: str | None = None
    allow_hair_change: bool = False
    reference_image_ids: tuple[str, ...] = ()
    model: str | None = None
    output_resolution: str | None = None
    reference_roles: tuple[tuple[str, str], ...] = ()
    preserve_features: tuple[str, ...] = ()
    scene_changes: SceneChanges | None = None
    aspect_ratio: str = "9:16"


class BaseImageProvider(ABC):
    name: str
    mode = "mock"
    uses_network = False

    @abstractmethod
    def generate(self, request: ImageRequest, output: Path) -> None:
        """Write one new PNG or raise; never log credentials or change sources.

        output is a temporary file. The pipeline validates and publishes it.
        Future adapters obtain credentials from environment variables internally
        and expose safe error codes, never response bodies or secret values.
        """
        raise NotImplementedError
