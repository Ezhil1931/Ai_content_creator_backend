import asyncio

from src.tools.web_search import WebSearchTool
from src.tools.google_trands import GoogleTrendsTool
from src.dtos.trand import (
    GoogleTrandsResult,
    TrandSearch,
    TrandsAnalysisResult,
)


class ResearchTool:
    def __init__(self):
        self.web_search = WebSearchTool()
        self.google_trands = GoogleTrendsTool()

    async def search(self, queries: TrandSearch) -> TrandsAnalysisResult:
        notes: list[str] = []

        try:
            web_result = await asyncio.wait_for(
                asyncio.to_thread(self.web_search.search, queries.web_search),
                timeout=60,
            )
        except Exception as error:
            web_result = []
            notes.append(f"Web search unavailable: {error}")

        try:
            google_result = await asyncio.wait_for(
                asyncio.to_thread(self.google_trands.search, queries.google_trends),
                timeout=60,
            )
        except Exception as error:
            google_result = GoogleTrandsResult(
                source="google_trends",
                keyword=queries.google_trends,
                error=str(error),
            )
            notes.append(f"Google Trends unavailable: {error}")

        if google_result.error:
            notes.append(google_result.error)

        if not web_result:
            notes.append("No web search results were found for this query.")

        return TrandsAnalysisResult(
            web_search_result=web_result,
            google_trands_result=google_result,
            status="degraded" if notes else "ok",
            notes=notes,
        )
