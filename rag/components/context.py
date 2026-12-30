from rag.components.store import SqliteStore
from rag.types import Hit, Passage


class NeighbourContext:
    """Adds the posts around each hit, since a thought often continues in the next post.

    Overlapping ranges become one passage. Best passages come first.
    """

    def __init__(self, store: SqliteStore, before: int = 1, after: int = 2):
        self.store = store
        self.before = before
        self.after = after

    def build(self, hits: list[Hit]) -> list[Passage]:
        ranges: list[list] = []
        for rank, hit in enumerate(hits):
            posts = self.store.posts_around(hit.chunk.first_id, hit.chunk.last_id, self.before, self.after)
            ranges.append([rank, {post.id: post for post in posts}])
        ranges.sort(key=lambda item: min(item[1]))
        merged: list[list] = []
        for rank, posts in ranges:
            if merged and min(posts) <= max(merged[-1][1]):
                merged[-1][0] = min(merged[-1][0], rank)
                merged[-1][1].update(posts)
            else:
                merged.append([rank, posts])
        merged.sort(key=lambda item: item[0])
        return [Passage(tuple(by_id[key] for key in sorted(by_id))) for _, by_id in merged]
