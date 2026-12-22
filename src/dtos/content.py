from pydantic import BaseModel, Field


class ContentResult(BaseModel):
    platform: str
    content: str


class ContantsResult(BaseModel):
    contents: list[ContentResult]


class PlatformVariant(BaseModel):
    platform: str = Field(description="Target social platform")
    format: str = Field(description="Format e.g. Reels script, carousel, thread")
    hook: str = Field(
        default="",
        description="Opening hook line. Required for video formats like Reels/Shorts",
    )
    content: str = Field(description="Full variant body content")
    cta: str = Field(default="", description="Call to action line")
    hashtags: list[str] = Field(default_factory=list)


class VariantsResult(BaseModel):
    variants: list[PlatformVariant]


class VideoDrafts(BaseModel):
    instagram_reels: str = Field(min_length=1, description="15–30 second Reel with a hook, script and CTA")
    youtube_video: str = Field(min_length=1, description="Standard YouTube video with an intro, sections and conclusion")
