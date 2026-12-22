import time

from ddgs import DDGS
from src.dtos.trand import WebSearhResult


class WebSearchTool:
    def search(self, search_query: str) -> list[WebSearhResult]:
        last_error = None

        for attempt in range(2):
            try:
                results = DDGS(timeout=20).text(search_query, max_results=10)
                return [
                    WebSearhResult(
                        source="web",
                        title=item.get("title"),
                        url=item.get("href"),
                        snippet=item.get("body"),
                    )
                    for item in results
                ]
            except Exception as error:
                last_error = error
                if attempt == 0:
                    time.sleep(2)

        print(f"Web search failed: {last_error}")
        return []
