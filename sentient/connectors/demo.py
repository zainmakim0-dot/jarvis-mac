"""The demo persona as a source (settings.sources.demo). See sentient/demo/."""
from __future__ import annotations

from typing import Iterator

from .. import store
from ..intel import dates
from . import Connector


class DemoConnector(Connector):
    name = "demo"

    def check(self) -> tuple[bool, str]:
        return True, "synthetic persona (Maya Chen)"

    def fetch(self, cursor: str | None, since: float) -> Iterator[store.Item]:
        """Always yields the whole dataset; upsert_item makes re-ingest a no-op for the same
        day, and later days update the same ext_ids in place."""
        from .. import demo
        for item in demo.items():
            yield item
        self.new_cursor = f"{demo.VERSION}:{dates.today().isoformat()}"
