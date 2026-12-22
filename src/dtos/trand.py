from pydantic import BaseModel, Field


class TrandSearch(BaseModel):
    web_search: str = Field(description="search query for website")
    google_trends: str = Field(description="search query for Google Trends")


class TrandResult(BaseModel):
    youtube_content: str = Field(description="Content for the youtube platform")


class SearchResult(BaseModel):
    source: str = Field(description="Source of the results")


class WebSearhResult(SearchResult):
    title: str = Field(description="Title of the result")
    snippet: str = Field(description="snippet of the result")
    url: str = Field(description="URL of the result")


class GoogleTrandsResult(SearchResult):
    keyword: str = Field(description="Keyword of the result")
    top_queries: list[dict] = Field(
        default_factory=list, description="Top queries of the result"
    )
    error: str | None = Field(
        default=None, description="Error message when trends data is unavailable"
    )


class TrandsAnalysisResult(BaseModel):
    web_search_result: list[WebSearhResult] = Field(description="web search results")
    google_trands_result: GoogleTrandsResult = Field(description="google search result")
    status: str = Field(default="ok", description="ok or degraded")
    notes: list[str] = Field(
        default_factory=list, description="Warnings about missing trend data"
    )
