"""Provider contract: authoring is separate from timing, storage and rendering."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class ScriptDraft:
    template_key: str
    title: str
    lines: tuple[str, ...]
    visuals: tuple[str, ...]
    caption: str
    hashtags: tuple[str, ...]


class ScriptProvider(Protocol):
    name: str
    mode: str

    def generate(self, topic: str) -> ScriptDraft:
        """Return five ordered lines and visual descriptions for a topic."""
        ...
