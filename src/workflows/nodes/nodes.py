from datetime import datetime

from src.agents.brand_agent import BrandAgent
from src.agents.content_agent import ContentAgent
from src.agents.evaluation_agent import EvaluationAgent
from src.agents.strategy_agent import StergyAgent
from src.agents.trand_agent import TrandAgent
from src.agents.variants_agent import VariantsAgent
from src.workflows.state.content_workflow_state import ContentWorkflowState

brand_agent = BrandAgent()
trend_agent = TrandAgent()
strategy_agent = StergyAgent()
content_agent = ContentAgent()
evaluation_agent = EvaluationAgent()
variants_agent = VariantsAgent()


def _with_log(state: ContentWorkflowState, step: str, message: str, **extra) -> dict:
    entry = {
        "time": datetime.now().isoformat(timespec="seconds"),
        "step": step,
        "message": message,
    }
    return {
        "progress_log": (state.get("progress_log") or []) + [entry],
        **extra,
    }


async def supervisor_node(state: ContentWorkflowState):

    # Use the same prerequisite-aware routing the graph will use,
    # so the notified step always matches what actually runs next.
    from langgraph.graph import END
    from src.workflows.routing.routing import route_from_supervisor

    route = route_from_supervisor(state)
    if route == END or route == "<END>":
        message = "AI supervisor: run finished"
    else:
        messages = {
            "brand": "AI supervisor: building brand profile next",
            "trend": "AI supervisor: researching trends next",
            "strategy": "AI supervisor: crafting content strategy next",
            "content": "AI supervisor: writing posts next",
            "variants": "AI supervisor: creating platform variants next",
            "evaluation": "AI supervisor: scoring content next",
            "human_review": "AI supervisor: content ready, waiting for your approval",
            "markdown_writer": "AI supervisor: saving approved content next",
        }
        message = messages.get(
            route,
            f"AI supervisor: next step -> {route}",
        )

    return _with_log(
        state,
        "supervisor",
        message,
        supervisor_decision={"next_agent": route, "task": message},
        next_agent=route,
        task=message,
        current_agent="supervisor",
    )


async def brand_node(state: ContentWorkflowState):
    result = await brand_agent.run(state["business_input"])
    return _with_log(
        state,
        "brand",
        "Brand profile analysis complete",
        brand_profile=result,
        current_agent="brand",
    )


async def trend_node(state: ContentWorkflowState):
    start_log = _with_log(
        state, "trend", "Searching the web and Google Trends for fresh ideas..."
    )

    try:
        result = await trend_agent.run(state["brand_profile"])
    except Exception as error:
        from src.dtos.trand import GoogleTrandsResult, TrandsAnalysisResult

        result = TrandsAnalysisResult(
            web_search_result=[],
            google_trands_result=GoogleTrandsResult(
                source="google_trends",
                keyword="",
                error=str(error),
            ),
            status="degraded",
            notes=[f"Trend research failed: {error}"],
        )

    web_count = len(getattr(result, "web_search_result", []) or [])
    google = getattr(result, "google_trands_result", None)
    google_error = getattr(google, "error", None)

    if google_error:
        detail = f"Trend research done ({web_count} web results, trends limited)"
    else:
        detail = f"Trend research complete ({web_count} web results)"

    start_log["progress_log"] = start_log["progress_log"] + [
        {"time": datetime.now().isoformat(timespec="seconds"), "step": "trend", "message": detail}
    ]
    start_log.update({"trend_report": result, "current_agent": "trend"})
    return start_log


async def strategy_node(state: ContentWorkflowState):
    start_log = _with_log(state, "strategy", "AI is turning brand + trends into a content strategy...")

    result = await strategy_agent.run(
        brand_information=state["brand_profile"], trends=state["trend_report"]
    )

    start_log["progress_log"] = start_log["progress_log"] + [
        {"time": datetime.now().isoformat(timespec="seconds"), "step": "strategy", "message": "Content strategy ready"}
    ]
    start_log.update({"content_strategy": result, "current_agent": "strategy"})
    return start_log


async def content_node(state: ContentWorkflowState):
    start_log = _with_log(state, "content", "AI is writing your posts...")

    result = await content_agent.run(
        state["brand_profile"],
        state["content_strategy"],
    )
    contents = result.contents if hasattr(result, "contents") else result
    platforms = ", ".join(
        getattr(item, "platform", "?") if hasattr(item, "platform") else str(item.get("platform", "?"))
        for item in contents
    )

    start_log["progress_log"] = start_log["progress_log"] + [
        {"time": datetime.now().isoformat(timespec="seconds"), "step": "content", "message": f"Posts generated for: {platforms}"}
    ]
    start_log.update(
        {
            "generated_content": contents,
            "current_agent": "content",
            "generation_attempts": (state.get("generation_attempts", 0) + 1),
            # clear stale results so they regenerate after revisions
            "platform_variants": None,
            "evaluation": None,
        }
    )
    return start_log


async def variants_node(state: ContentWorkflowState):
    start_log = _with_log(
        state,
        "variants",
        "Preparing Instagram Reels and YouTube video scripts..."
    )

    from src.dtos.content import ContantsResult, ContentResult

    raw = state.get("generated_content") or []
    if hasattr(raw, "contents"):
        main_content = raw
    else:
        items = []
        for item in raw:
            if hasattr(item, "content"):
                items.append(item)
            else:
                items.append(
                    ContentResult(
                        platform=item.get("platform", "Unknown"),
                        content=item.get("content", ""),
                    )
                )
        main_content = ContantsResult(contents=items)

    result = await variants_agent.run(
        brand_profile=state["brand_profile"],
        strategies=state["content_strategy"],
        main_content=main_content,
    )

    count = len(result.variants)
    start_log["progress_log"] = start_log["progress_log"] + [
        {"time": datetime.now().isoformat(timespec="seconds"), "step": "variants", "message": f"{count} platform variants created"}
    ]
    start_log.update(
        {
            "platform_variants": result,
            "current_agent": "variants",
        }
    )
    return start_log


async def evaluation_node(state: ContentWorkflowState):
    start_log = _with_log(
        state, "evaluation", "AI is scoring your content against brand rules..."
    )

    result = await evaluation_agent.evaluate(
        content=state["generated_content"],
        brand_profile=state["brand_profile"],
        trend_report=state["trend_report"],
        content_strategy=state["content_strategy"],
    )

    score = getattr(result, "overall_score", "?")
    passed = getattr(result, "passed", False)
    verdict = "passed" if passed else "needs revision"
    start_log["progress_log"] = start_log["progress_log"] + [
        {
            "time": datetime.now().isoformat(timespec="seconds"),
            "step": "evaluation",
            "message": f"Evaluation complete: {score}/100 ({verdict})",
        }
    ]
    start_log.update(
        {
            "evaluation": result,
            "current_agent": "evaluation",
        }
    )
    return start_log
