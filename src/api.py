import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from langgraph.types import Command
from pydantic import BaseModel, Field

from src import db
from src.dtos.brand import BrandInput
from src.dtos.evaluvation import HumanDecision
from src.workflows.supervisor_workflow import build_supervisor_workflow
from src.workflows.state.content_workflow_state import ContentWorkflowState

app = FastAPI(title="Content Creator Agents API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5174",
        "http://127.0.0.1:5174",
        "https://owl-ai-studio.netlify.app",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

_workflows: dict[str, Any] = {}


@app.get("/health", tags=["Health"])
async def health() -> dict[str, str]:
    """Report that the API process is responding."""
    return {"status": "ok"}


# --------------------------------------------------
# Error handling
# --------------------------------------------------


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    detail = str(exc) or exc.__class__.__name__
    return JSONResponse(status_code=500, content={"detail": detail})


# --------------------------------------------------
# Auth
# --------------------------------------------------


class RegisterInput(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=6, max_length=200)


class LoginInput(BaseModel):
    email: str
    password: str


def get_current_user(
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Sign in required")

    token = authorization.split(" ", 1)[1].strip()
    user = db.get_user_by_token(token)

    if user is None:
        raise HTTPException(status_code=401, detail="Session expired. Sign in again.")

    user["token"] = token
    return user


@app.post("/api/auth/register")
def register(payload: RegisterInput) -> dict[str, Any]:
    if "@" not in payload.email or "." not in payload.email.split("@")[-1]:
        raise HTTPException(status_code=400, detail="Enter a valid email address")

    user = db.create_user(payload.name, payload.email, payload.password)
    if user is None:
        raise HTTPException(
            status_code=400, detail="An account with this email already exists"
        )

    token = db.create_session(user["id"])
    return {"token": token, "user": user}


@app.post("/api/auth/login")
def login(payload: LoginInput) -> dict[str, Any]:
    user = db.verify_user(payload.email, payload.password)
    if user is None:
        raise HTTPException(status_code=401, detail="Incorrect email or password")

    token = db.create_session(user["id"])
    return {"token": token, "user": user}


@app.get("/api/auth/me")
def me(user: dict = Depends(get_current_user)) -> dict[str, Any]:
    return {"id": user["id"], "name": user["name"], "email": user["email"]}


@app.post("/api/auth/logout")
def logout(user: dict = Depends(get_current_user)) -> dict[str, Any]:
    db.delete_session(user["token"])
    return {"ok": True}


# --------------------------------------------------
# Businesses
# --------------------------------------------------


class BusinessInput(BaseModel):
    name: str | None = None
    business: BrandInput


@app.get("/api/businesses")
def list_businesses(user: dict = Depends(get_current_user)) -> list[dict[str, Any]]:
    return db.list_businesses(user["id"])


@app.post("/api/businesses")
def create_business(
    payload: BusinessInput, user: dict = Depends(get_current_user)
) -> dict[str, Any]:
    label = (payload.name or payload.business.business_name).strip()
    if not label:
        raise HTTPException(status_code=400, detail="Business name is required")
    return db.create_business(
        user["id"], label, payload.business.model_dump(mode="json")
    )


@app.put("/api/businesses/{business_id}")
def update_business(
    business_id: int,
    payload: BusinessInput,
    user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    label = (payload.name or payload.business.business_name).strip()
    if not label:
        raise HTTPException(status_code=400, detail="Business name is required")
    updated = db.update_business(
        user["id"], business_id, label, payload.business.model_dump(mode="json")
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="Business not found")
    return updated


@app.delete("/api/businesses/{business_id}")
def delete_business(
    business_id: int, user: dict = Depends(get_current_user)
) -> dict[str, Any]:
    if not db.delete_business(user["id"], business_id):
        raise HTTPException(status_code=404, detail="Business not found")
    return {"ok": True}


# --------------------------------------------------
# Workflow status helpers
# --------------------------------------------------


def _config(run_id: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": run_id}, "recursion_limit": 80}


def _dump(value: Any) -> Any:
    if value is None:
        return None

    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")

    if isinstance(value, dict):
        return value

    return str(value)


def _content_items(value: Any) -> list[dict[str, Any]]:
    if not value:
        return []

    if isinstance(value, list):
        items = value
    elif isinstance(value, BaseModel) and hasattr(value, "contents"):
        items = value.contents
    elif isinstance(value, BaseModel):
        items = [value]
    else:
        items = [value]

    return [
        item.model_dump(mode="json") if isinstance(item, BaseModel) else item
        for item in items
    ]


def _build_steps(values: dict[str, Any], interrupt: Any) -> list[dict[str, Any]]:
    current = values.get("current_agent") or "supervisor"
    human_done = values.get("human_decision") in ("approve", "reject")

    steps = [
        {
            "key": "brand",
            "label": "Brand profile",
            "done": bool(values.get("brand_profile")),
        },
        {
            "key": "trend",
            "label": "Trend research",
            "done": bool(values.get("trend_report")),
        },
        {
            "key": "strategy",
            "label": "Content strategy",
            "done": bool(values.get("content_strategy")),
        },
        {
            "key": "content",
            "label": "Content writing",
            "done": bool(values.get("generated_content")),
        },
        {
            "key": "variants",
            "label": "Platform variants",
            "done": bool(values.get("platform_variants")),
        },
        {
            "key": "evaluation",
            "label": "Evaluation",
            "done": bool(values.get("evaluation")),
        },
        {"key": "human_review", "label": "Human review", "done": human_done},
        {
            "key": "output",
            "label": "Approved output",
            "done": bool(values.get("output_file")),
        },
    ]

    ongoing_assigned = False
    for step in steps:
        if step["done"]:
            step["status"] = "done"
            continue

        is_current = current == step["key"]
        is_review_waiting = step["key"] == "human_review" and bool(interrupt)
        is_writing = step["key"] == "output" and bool(values.get("is_approved"))
        is_next = not ongoing_assigned and current in ("supervisor", "markdown_writer")

        if is_current or is_review_waiting or is_writing or is_next:
            step["status"] = "ongoing"
            ongoing_assigned = True
        else:
            step["status"] = "pending"

    return steps


def _build_warnings(values: dict[str, Any]) -> list[str]:
    warnings: list[str] = []

    trend = values.get("trend_report")
    if isinstance(trend, BaseModel):
        trend = trend.model_dump(mode="json")

    if isinstance(trend, dict):
        for note in trend.get("notes") or []:
            if note and note not in warnings:
                warnings.append(note)
        google = trend.get("google_trands_result") or {}
        if isinstance(google, BaseModel):
            google = google.model_dump(mode="json")
        google_error = google.get("error") if isinstance(google, dict) else None
        if google_error and not any(google_error in item for item in warnings):
            warnings.append(f"Trend data limited: {google_error}")

    last_error = values.get("last_error")
    if last_error and str(last_error) not in warnings:
        warnings.append(str(last_error))

    return warnings


def _status_from_values(
    run_id: str, values: dict[str, Any], interrupt: Any
) -> dict[str, Any]:
    supervisor_decision = _dump(values.get("supervisor_decision")) or {}

    return {
        "run_id": run_id,
        "workflow_status": values.get("workflow_status") or "running",
        "current_agent": values.get("current_agent") or "supervisor",
        "next_agent": values.get("next_agent")
        or supervisor_decision.get("next_agent")
        or "supervisor",
        "task": values.get("task") or supervisor_decision.get("task") or "",
        "generation_attempts": values.get("generation_attempts") or 0,
        "max_retries": values.get("max_retries") or 3,
        "is_approved": bool(values.get("is_approved")),
        "is_rejected": bool(values.get("is_rejected")),
        "human_decision": values.get("human_decision"),
        "human_feedback": values.get("human_feedback"),
        "feedback_scope": values.get("feedback_scope"),
        "brand_profile": _dump(values.get("brand_profile")),
        "trend_report": _dump(values.get("trend_report")),
        "content_strategy": _dump(values.get("content_strategy")),
        "generated_content": _content_items(values.get("generated_content")),
        "platform_variants": _dump(values.get("platform_variants")),
        "evaluation": _dump(values.get("evaluation")),
        "output_file": values.get("output_file"),
        "error": values.get("last_error"),
        "interrupt": interrupt,
        "progress_log": values.get("progress_log") or [],
        "steps": _build_steps(values, interrupt),
        "warnings": _build_warnings(values),
    }


async def _status(
    run_id: str, workflow: Any = None, run_row=None, persist=False
) -> dict[str, Any]:
    if run_row is None:
        run_row = await asyncio.to_thread(db.get_run, run_id)
    if run_row and run_row["status"] == "failed" and run_row.get("snapshot"):
        return run_row["snapshot"]
    if workflow is None and run_row and run_row["status"] == "running":
        status = _failed_status(
            run_id, "The server restarted before this run finished. Start a new run."
        )
        await asyncio.to_thread(db.save_run_snapshot, run_id, "failed", status)
        return status

    if workflow is not None:
        snapshot = await workflow.aget_state(_config(run_id))
        values = snapshot.values if isinstance(snapshot.values, dict) else {}
        interrupt = snapshot.interrupts[0].value if snapshot.interrupts else None
        status = _status_from_values(run_id, values, interrupt)
    else:
        if run_row is None:
            raise HTTPException(status_code=404, detail="Run not found")
        status = run_row.get("snapshot") or {
            "run_id": run_id,
            "workflow_status": run_row["status"],
            "progress_log": [],
            "steps": [],
            "warnings": [],
        }

    if run_row:
        status["business_name"] = run_row.get("business_name")
        status["created_at"] = run_row.get("created_at")
    if persist:
        await asyncio.to_thread(
            db.save_run_snapshot,
            run_id,
            status.get("workflow_status", "running"),
            status,
        )

    return status


# --------------------------------------------------
# Runs
# --------------------------------------------------


class RunInput(BaseModel):
    business_id: int


class ResumeInput(BaseModel):
    decision: str = Field(pattern="^(approve|reject)$")
    feedback: str = ""
    feedback_scope: str = "content"


def _failed_status(run_id: str, message: str) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "workflow_status": "failed",
        "current_agent": "error",
        "error": message,
        "interrupt": None,
        "progress_log": [
            {
                "step": "error",
                "message": f"Run failed: {message}",
            }
        ],
        "steps": [],
        "warnings": [message],
        "generation_attempts": 0,
        "generated_content": [],
        "evaluation": None,
    }


async def _run_workflow(
    run_id: str, workflow: Any, initial_state: dict[str, Any]
) -> None:
    try:
        await workflow.ainvoke(initial_state, config=_config(run_id))
        await _status(run_id, workflow, persist=True)
    except Exception as error:
        status = _failed_status(run_id, str(error))
        await asyncio.to_thread(db.save_run_snapshot, run_id, "failed", status)


@app.post("/api/runs")
async def create_run(
    payload: RunInput,
    background_tasks: BackgroundTasks,
    user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    business = await asyncio.to_thread(db.get_business, user["id"], payload.business_id)
    if business is None:
        raise HTTPException(
            status_code=404, detail="Business not found. Create one first."
        )

    run_id = f"run-{uuid.uuid4()}"
    await asyncio.to_thread(
        db.create_run, run_id, user["id"], business["id"], business["name"]
    )

    workflow = build_supervisor_workflow()
    _workflows[run_id] = workflow

    brand_input = BrandInput.model_validate(business["payload"])

    initial_state: ContentWorkflowState = {
        "business_input": brand_input,
        "generation_attempts": 0,
        "max_retries": 3,
        "workflow_status": "running",
        "is_approved": False,
        "is_rejected": False,
        "brand_profile_history": [],
        "user_id": user["id"],
        "business_id": business["id"],
        "output_run_id": run_id,
        "progress_log": [
            {
                "step": "start",
                "message": f"Content run started for {business['name']}",
            }
        ],
    }

    background_tasks.add_task(_run_workflow, run_id, workflow, initial_state)

    return await _status(run_id, workflow)


@app.get("/api/runs")
async def list_runs(user: dict = Depends(get_current_user)) -> list[dict[str, Any]]:
    return db.list_runs(user["id"])


@app.get("/api/runs/{run_id}")
async def get_run(
    run_id: str, user: dict = Depends(get_current_user)
) -> dict[str, Any]:
    run = await asyncio.to_thread(db.get_run, run_id)
    if run is None or run["user_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Run not found")

    return await _status(run_id, _workflows.get(run_id), run)


@app.post("/api/runs/{run_id}/resume")
async def resume_run(
    run_id: str, payload: ResumeInput, user: dict = Depends(get_current_user)
) -> dict[str, Any]:
    run = await asyncio.to_thread(db.get_run, run_id)
    if run is None or run["user_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Run not found")

    workflow = _workflows.get(run_id)
    if workflow is None:
        raise HTTPException(
            status_code=404,
            detail="This run is no longer active on the server. Start a new one.",
        )

    decision = HumanDecision(
        decision=payload.decision,
        feedback=payload.feedback,
        feedback_scope=payload.feedback_scope,
    )

    try:
        await workflow.ainvoke(
            Command(resume=decision.model_dump()),
            config=_config(run_id),
        )
    except Exception as error:
        status = _failed_status(run_id, str(error))
        await asyncio.to_thread(db.save_run_snapshot, run_id, "failed", status)
        return status

    return await _status(run_id, workflow, persist=True)


@app.get("/api/runs/{run_id}/output")
async def get_output(
    run_id: str, user: dict = Depends(get_current_user)
) -> FileResponse:
    run = await asyncio.to_thread(db.get_run, run_id)
    if run is None or run["user_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Run not found")

    status = await _status(run_id, _workflows.get(run_id))
    output_file = status.get("output_file")
    path = Path(output_file) if output_file else None

    if path is None or not path.exists():
        raise HTTPException(status_code=404, detail="Approved content is not ready")

    return FileResponse(
        path=path,
        media_type="text/markdown",
        filename=path.name,
    )


# --------------------------------------------------
# Content (dashboard)
# --------------------------------------------------


@app.get("/api/content")
def list_content(user: dict = Depends(get_current_user)) -> list[dict[str, Any]]:
    return db.list_content(user["id"])


@app.get("/api/content/{run_id}")
def get_content(run_id: str, user: dict = Depends(get_current_user)) -> dict[str, Any]:
    run = db.get_run(run_id)
    if run is None or run["user_id"] != user["id"]:
        raise HTTPException(status_code=404, detail="Content not found")

    posts = db.get_run_posts(run_id)
    if not posts:
        raise HTTPException(status_code=404, detail="No approved content for this run")

    snapshot = run.get("snapshot") or {}
    return {
        "run_id": run_id,
        "business_name": run.get("business_name"),
        "created_at": run.get("created_at"),
        "score": (snapshot.get("evaluation") or {}).get("overall_score"),
        "output_file": snapshot.get("output_file"),
        "main_posts": [p for p in posts if p["variant_type"] == "main"],
        "variants": [p for p in posts if p["variant_type"] == "variant"],
    }


class PostUpdateInput(BaseModel):
    hook: str | None = None
    content: str | None = None
    cta: str | None = None
    hashtags: list[str] | None = None


@app.patch("/api/posts/{post_id}")
def update_post(
    post_id: int,
    payload: PostUpdateInput,
    user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    updated = db.update_post(user["id"], post_id, payload.model_dump(exclude_unset=True))
    if updated is None:
        raise HTTPException(status_code=404, detail="Post not found")
    return updated


# --------------------------------------------------
# Schedule (content calendar)
# --------------------------------------------------


class ScheduleCreateInput(BaseModel):
    post_id: int | None = None
    run_id: str | None = None
    title: str = Field(min_length=1, max_length=160)
    platform: str = Field(min_length=1, max_length=60)
    content: str = ""
    scheduled_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    scheduled_time: str = Field(default="09:00", pattern=r"^\d{2}:\d{2}$")
    status: str = Field(default="scheduled", pattern="^(draft|scheduled|posted)$")
    notes: str = Field(default="", max_length=1000)
    media_url: str = Field(default="", max_length=500)
    views: int = Field(default=0, ge=0)
    likes: int = Field(default=0, ge=0)
    saves: int = Field(default=0, ge=0)
    perf_notes: str = Field(default="", max_length=1000)


class ScheduleUpdateInput(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=160)
    platform: str | None = Field(default=None, min_length=1, max_length=60)
    content: str | None = None
    scheduled_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    scheduled_time: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    status: str | None = Field(default=None, pattern="^(draft|scheduled|posted)$")
    notes: str | None = Field(default=None, max_length=1000)
    media_url: str | None = Field(default=None, max_length=500)
    views: int | None = Field(default=None, ge=0)
    likes: int | None = Field(default=None, ge=0)
    saves: int | None = Field(default=None, ge=0)
    perf_notes: str | None = Field(default=None, max_length=1000)


class ScheduleBatchInput(BaseModel):
    items: list[ScheduleCreateInput] = Field(min_length=1, max_length=14)


@app.post("/api/schedule/batch")
def create_schedule_batch(
    payload: ScheduleBatchInput,
    user: dict = Depends(get_current_user),
) -> list[dict[str, Any]]:
    return [db.create_scheduled_post(user["id"], item.model_dump()) for item in payload.items]


@app.get("/api/schedule")
def list_schedule(
    month: str | None = None,
    user: dict = Depends(get_current_user),
) -> list[dict[str, Any]]:
    if month is not None and not (
        len(month) == 7
        and month[4] == "-"
        and month[:4].isdigit()
        and month[5:].isdigit()
    ):
        raise HTTPException(status_code=400, detail="month must use YYYY-MM format")
    return db.list_scheduled_posts(user["id"], month)


@app.post("/api/schedule")
def create_schedule_item(
    payload: ScheduleCreateInput,
    user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    return db.create_scheduled_post(user["id"], payload.model_dump())


@app.patch("/api/schedule/{item_id}")
def update_schedule_item(
    item_id: int,
    payload: ScheduleUpdateInput,
    user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    updated = db.update_scheduled_post(
        user["id"], item_id, payload.model_dump(exclude_unset=True)
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="Scheduled post not found")
    return updated


@app.delete("/api/schedule/{item_id}")
def delete_schedule_item(
    item_id: int,
    user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    if not db.delete_scheduled_post(user["id"], item_id):
        raise HTTPException(status_code=404, detail="Scheduled post not found")
    return {"ok": True}


# --------------------------------------------------
# Ideas backlog
# --------------------------------------------------


class IdeaCreateInput(BaseModel):
    business_id: int | None = None
    title: str = Field(min_length=1, max_length=200)
    platform: str = Field(default="Instagram", min_length=1, max_length=60)
    notes: str = Field(default="", max_length=1500)
    status: str = Field(default="idea", pattern="^(idea|scripting|scheduled|posted)$")


class IdeaUpdateInput(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    platform: str | None = Field(default=None, min_length=1, max_length=60)
    notes: str | None = Field(default=None, max_length=1500)
    status: str | None = Field(default=None, pattern="^(idea|scripting|scheduled|posted)$")


@app.get("/api/ideas")
def list_ideas(user: dict = Depends(get_current_user)) -> list[dict[str, Any]]:
    return db.list_ideas(user["id"])


@app.post("/api/ideas")
def create_idea(
    payload: IdeaCreateInput, user: dict = Depends(get_current_user)
) -> dict[str, Any]:
    return db.create_idea(user["id"], payload.model_dump())


@app.patch("/api/ideas/{idea_id}")
def update_idea(
    idea_id: int, payload: IdeaUpdateInput, user: dict = Depends(get_current_user)
) -> dict[str, Any]:
    updated = db.update_idea(user["id"], idea_id, payload.model_dump(exclude_unset=True))
    if updated is None:
        raise HTTPException(status_code=404, detail="Idea not found")
    return updated


@app.delete("/api/ideas/{idea_id}")
def delete_idea(idea_id: int, user: dict = Depends(get_current_user)) -> dict[str, Any]:
    if not db.delete_idea(user["id"], idea_id):
        raise HTTPException(status_code=404, detail="Idea not found")
    return {"ok": True}


# --------------------------------------------------
# Script templates & hashtag collections
# --------------------------------------------------


class TemplateCreateInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: str = Field(default="hook", pattern="^(hook|cta|hashtags|script)$")
    platform: str = Field(default="All", min_length=1, max_length=60)
    content: str = Field(min_length=1, max_length=4000)


@app.get("/api/templates")
def list_templates(user: dict = Depends(get_current_user)) -> list[dict[str, Any]]:
    return db.list_templates(user["id"])


@app.post("/api/templates")
def create_template(
    payload: TemplateCreateInput, user: dict = Depends(get_current_user)
) -> dict[str, Any]:
    return db.create_template(user["id"], payload.model_dump())


@app.delete("/api/templates/{template_id}")
def delete_template(
    template_id: int, user: dict = Depends(get_current_user)
) -> dict[str, Any]:
    if not db.delete_template(user["id"], template_id):
        raise HTTPException(status_code=404, detail="Template not found")
    return {"ok": True}


# --------------------------------------------------
# Shareable read-only links
# --------------------------------------------------


class ShareCreateInput(BaseModel):
    kind: str = Field(pattern="^(content|calendar)$")
    target_id: str = ""


@app.post("/api/share")
def create_share_link(
    payload: ShareCreateInput, user: dict = Depends(get_current_user)
) -> dict[str, Any]:
    link = db.create_or_get_share_link(user["id"], payload.kind, payload.target_id)
    if link is None:
        raise HTTPException(status_code=404, detail="Resource not found")
    return link


@app.get("/api/share/{token}")
def read_share_link(token: str) -> dict[str, Any]:
    payload = db.get_share_payload(token)
    if payload is None:
        raise HTTPException(status_code=404, detail="Share link not found or expired")
    return payload


# --------------------------------------------------
# AI section rewrite (reuses existing LLM config)
# --------------------------------------------------


class RewriteInput(BaseModel):
    text: str = Field(min_length=1, max_length=8000)
    instruction: str = Field(min_length=1, max_length=300)
    platform: str = ""


@app.post("/api/ai/rewrite")
async def rewrite_text(
    payload: RewriteInput, user: dict = Depends(get_current_user)
) -> dict[str, str]:
    from langchain_core.messages import HumanMessage, SystemMessage
    from langchain_nvidia import ChatNVIDIA

    from src.configs.config import settings

    if not settings.NVIDIA_CHAT_MODEL or not settings.NVIDIA_CHAT_MODEL_KEY:
        raise HTTPException(status_code=503, detail="AI model is not configured on the server.")

    llm = ChatNVIDIA(
        model=settings.NVIDIA_CHAT_MODEL,
        nvidia_api_key=settings.NVIDIA_CHAT_MODEL_KEY,
        temperature=0.4,
        max_tokens=2048,
        timeout=60,
    )
    platform_hint = f" for {payload.platform}" if payload.platform else ""
    response = await llm.ainvoke(
        [
            SystemMessage(
                content=(
                    f"You rewrite social media copy{platform_hint}. "
                    "Return only the rewritten text—no quotes, no explanation, no preamble."
                )
            ),
            HumanMessage(
                content=f"Instruction: {payload.instruction}\n\nOriginal text:\n{payload.text}"
            ),
        ]
    )
    rewritten = response.content if isinstance(response.content, str) else str(response.content)
    return {"rewritten": rewritten.strip()}


# --------------------------------------------------
# Static frontend
# --------------------------------------------------
