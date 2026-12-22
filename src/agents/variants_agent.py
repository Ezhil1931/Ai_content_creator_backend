from langchain_core.output_parsers import PydanticOutputParser
from src.agents.structured import structured_chain
from langchain_core.prompts import ChatPromptTemplate
from langchain_nvidia import ChatNVIDIA

from src.configs.config import settings
from src.dtos.brand import BrandProfile
from pydantic import BaseModel, Field
from src.dtos.content import ContantsResult, VariantsResult, PlatformVariant
from src.dtos.stergy import StergyResult


class Script(BaseModel):
    hook: str = Field(min_length=1)
    content: str = Field(min_length=1)
    cta: str
    hashtags: list[str]


class Scripts(BaseModel):
    instagram_reels: Script
    youtube_video: Script


class VariantsAgent:
    def __init__(self):
        self.llm = ChatNVIDIA(
            model=settings.NVIDIA_CHAT_MODEL,
            nvidia_api_key=settings.NVIDIA_CHAT_MODEL_KEY,
            temperature=0.4,
            max_tokens=8192, timeout=120,
        )
        self.parser = PydanticOutputParser(pydantic_object=Scripts)
        self.system_prompt = (
            "You are a social media repurposing editor. You receive one main "
            "piece of brand content and must create platform-native variants. "
            "For Instagram Reels and standard YouTube videos the hook in "
            "the first line is critical: it must stop the scroll in under 3 "
            "seconds. Keep every variant on-brand and self-contained."
        )
        self.prompt = ChatPromptTemplate.from_messages(
            [
                ("system", self.system_prompt),
                (
                    "human",
                    """
            Brand profile:
            {brand_profile}

            Content strategy:
            {stergy}

            Main content pieces:
            {main_content}

            Create these platform variants from the main content:
            1. Instagram Reels (script, hook-first, 15-30s)
            2. Standard YouTube video (intro, sections and conclusion; not a Short)

            {format_instructions}
            """,
                ),
            ]
        )
        self.chain = structured_chain(self.prompt, self.llm, self.parser, "video formatting")

    async def run(
        self,
        brand_profile: BrandProfile,
        strategies: StergyResult,
        main_content: ContantsResult,
    ) -> VariantsResult:
        result = await self.chain.ainvoke(
            {
                "brand_profile": brand_profile.model_dump_json(indent=2)
                if hasattr(brand_profile, "model_dump_json")
                else str(brand_profile),
                "stergy": strategies.model_dump_json(indent=2)
                if hasattr(strategies, "model_dump_json")
                else str(strategies),
                "main_content": main_content.model_dump_json(indent=2)
                if hasattr(main_content, "model_dump_json")
                else str(main_content),
                "format_instructions": self.parser.get_format_instructions(),
            }
        )
        return VariantsResult(variants=[
            PlatformVariant(platform="Instagram Reels", format="Reel script", **result.instagram_reels.model_dump()),
            PlatformVariant(platform="YouTube Video", format="Video script", **result.youtube_video.model_dump()),
        ])
