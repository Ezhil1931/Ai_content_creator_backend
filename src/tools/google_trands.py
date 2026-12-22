import time

from pytrends.request import TrendReq
from src.dtos.trand import GoogleTrandsResult

_last_failure_at: float | None = None
_COOLDOWN_SECONDS = 60


class GoogleTrendsTool:
    def __init__(self):
        self.client = TrendReq(hl="en-IN", tz=330, timeout=(10, 30))

    def search(
        self, keyword: str, timeframe: str = "today 3-m", region: str = "IN"
    ) -> GoogleTrandsResult:
        global _last_failure_at

        if (
            _last_failure_at is not None
            and time.time() - _last_failure_at < _COOLDOWN_SECONDS
        ):
            return GoogleTrandsResult(
                source="google_trends",
                keyword=keyword,
                error="Google Trends is rate-limited; skipped this run (60s cooldown).",
            )

        try:
            self.client.build_payload(
                kw_list=[keyword], timeframe=timeframe, geo=region
            )

            self.client.interest_over_time()
            self.client.interest_by_region(resolution="REGION")

            related = self.client.related_queries()
            query_data = related.get(keyword, {})

            _last_failure_at = None

            return GoogleTrandsResult(
                source="google_trends",
                keyword=keyword,
                top_queries=(
                    query_data["top"].to_dict("records")
                    if query_data.get("top") is not None
                    else []
                ),
            )

        except Exception as error:
            _last_failure_at = time.time()
            message = str(error)
            if "429" in message:
                message = (
                    "Google Trends rate limited the request (HTTP 429). "
                    "Trend data will be skipped for the next 60 seconds."
                )
            print(f"Google Trends error: {error}")

            return GoogleTrandsResult(
                source="google_trends",
                keyword=keyword,
                error=message,
            )
