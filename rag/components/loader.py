import json
from pathlib import Path

from rag.types import Post


class TelegramExportLoader:
    """Reads the JSON file that Blue's /export command produces."""

    def __init__(self, path: Path):
        self.path = path

    def load(self) -> list[Post]:
        messages = json.loads(self.path.read_text(encoding="utf-8"))["messages"]
        posts = [
            Post(id=m["id"], date=m["date"], text=m["text"].strip(), link=m.get("link"))
            for m in messages
            if m["text"].strip()
        ]
        return sorted(posts, key=lambda post: post.id)
