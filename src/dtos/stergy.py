from pydantic import BaseModel, Field


class StergyResult(BaseModel):
    topic: str = Field(description="Topic for the content stergy")
    objective: str = Field(description="Objective of the content")
    recommed_platform: str = Field(description="Instagram Reels and standard YouTube Video only")
    cta: str = Field(description="To gain the user attention")
