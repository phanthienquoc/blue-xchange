from rag.types import Chunk, Post


class PostChunker:
    """One chunk per post, because a post is one thought.

    Very short posts ("Data", "Is it?") say nothing on their own, so they join the post before
    them. Long posts are split at line breaks.
    """

    def __init__(self, min_chars: int = 60, max_chars: int = 1200):
        self.min_chars = min_chars
        self.max_chars = max_chars

    def split(self, posts: list[Post]) -> list[Chunk]:
        chunks: list[Chunk] = []
        for post in posts:
            previous = chunks[-1] if chunks else None
            if (
                previous
                and len(post.text) < self.min_chars
                and len(previous.text) + len(post.text) < self.max_chars
            ):
                chunks[-1] = Chunk(previous.first_id, post.id, f"{previous.text}\n{post.text}")
            else:
                chunks.extend(Chunk(post.id, post.id, part) for part in self._parts(post.text))
        return chunks

    def _parts(self, text: str) -> list[str]:
        parts = [""]
        for line in text.splitlines():
            while len(line) > self.max_chars:
                cut = line.rfind(" ", 0, self.max_chars)
                cut = cut if cut > 0 else self.max_chars
                parts.append(line[:cut])
                line = line[cut:].strip()
            if len(parts[-1]) + len(line) + 1 > self.max_chars:
                parts.append("")
            parts[-1] += f"\n{line}"
        return [part.strip() for part in parts if part.strip()]
