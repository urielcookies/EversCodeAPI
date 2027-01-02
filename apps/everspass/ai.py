"""
AI for photos. The app asks the AI company through here, so the key of an account never gets to a browser.

Keys, photos, texts and the company's own error messages are never logged, saved or sent back.
"""

import asyncio
import logging
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError
from starlette.requests import ClientDisconnect

from apps.everspass import ai_keys
from apps.everspass.ai_keys import SavedKey
from apps.everspass.auth import Caller, get_caller
from core.database import AsyncSessionLocal

logger = logging.getLogger("everspass.ai")

router = APIRouter()

MB = 1024 * 1024
# A long talk sends up to 25 pictures again with every step, mostly 0.1 to 0.4 MB each
MAX_QUESTION_BYTES = 24 * MB
MAX_KEY_BYTES = 2048
MAX_UPLOAD_SECONDS = 60
# For the whole answer. The app gives up a little later, so it still hears why
MAX_ANSWER_SECONDS = 120
RETRY_AFTER_SECONDS = 2

# The app asks one thing at a time. The others are for a second device, and for one that was just cancelled
MAX_AT_ONCE = 3
MAX_PER_MINUTE = 30
# Of all accounts together, so large questions can't fill the memory that the other apps need too
MAX_AT_ONCE_TOGETHER = 20

NO_STORE = {"Cache-Control": "no-store"}


@dataclass(frozen=True)
class Company:
    address: str
    # The first one is for new keys
    models: tuple[str, ...]
    settings: dict[str, Any]


COMPANIES = {
    "deepseek": Company(
        address="https://api.deepseek.com/chat/completions",
        models=("deepseek-flash",),
        settings={"thinking": {"type": "enabled"}, "reasoning_effort": "high", "max_tokens": 12000},
    ),
}
DEFAULT_COMPANY = "deepseek"

# The app has words for each of these
STATUS = {
    "bad-key": 400,
    "bad-question": 400,
    "no-money": 402,
    "no-key": 404,
    "too-big": 413,
    "too-many": 429,
    "wrong-key": 502,
    "company-down": 502,
    "failed": 502,
    "not-available": 503,
    "too-slow": 504,
}
COMPANY_PROBLEMS = {401: "wrong-key", 403: "wrong-key", 402: "no-money", 429: "too-many"}


class AiProblem(Exception):
    """Carries only a code from STATUS."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Text(BaseModel):
    type: Literal["text"]
    text: str


class PictureAddress(BaseModel):
    # Only pictures that are sent along, never one that the company would fetch from somewhere
    url: Annotated[str, Field(pattern=r"^data:image/(jpeg|png|webp);base64,")]


class Picture(BaseModel):
    type: Literal["image_url"]
    image_url: PictureAddress


Parts = list[Annotated[Text | Picture, Field(discriminator="type")]]


class Call(BaseModel):
    name: str
    arguments: str


class ToolCall(BaseModel):
    id: str
    type: Literal["function"]
    function: Call


class SystemMessage(BaseModel):
    role: Literal["system"]
    content: str


class UserMessage(BaseModel):
    role: Literal["user"]
    content: str | Parts


class AssistantMessage(BaseModel):
    role: Literal["assistant"]
    content: str | None = None
    # Has to go back too, or the company refuses the next step
    reasoning_content: str | None = None
    tool_calls: list[ToolCall] | None = None


class ToolMessage(BaseModel):
    role: Literal["tool"]
    tool_call_id: str
    content: str | Parts


class ToolDetails(BaseModel):
    name: str
    description: str
    parameters: dict[str, Any]


class Tool(BaseModel):
    type: Literal["function"]
    function: ToolDetails


class Question(BaseModel):
    """Everything that gets through to the company. Other fields are dropped, and the model and its settings are ours."""

    messages: Annotated[
        list[Annotated[SystemMessage | UserMessage | AssistantMessage | ToolMessage, Field(discriminator="role")]],
        Field(min_length=1, max_length=200),
    ]
    tools: Annotated[list[Tool], Field(max_length=100)] = []
    tool_choice: Literal["none"] | None = None


class KeyIn(BaseModel):
    key: str


def _write_message(message: BaseModel) -> dict:
    written = message.model_dump(exclude_none=True)
    # The company wants it even when there are only tool calls
    written.setdefault("content", None)
    return written


def _write_question(question: Question, saved: SavedKey) -> dict:
    company = COMPANIES[saved.company]
    written = {
        "model": saved.model if saved.model in company.models else company.models[0],
        **company.settings,
        "messages": [_write_message(message) for message in question.messages],
    }
    if question.tools:
        written["tools"] = [tool.model_dump() for tool in question.tools]
        if question.tool_choice:
            written["tool_choice"] = question.tool_choice
    return written


_running: dict[str, int] = {}
_started: dict[str, deque[float]] = {}


@contextmanager
def _take_turn(account_id: str) -> Iterator[None]:
    """Counted in memory, which is right as long as one server answers all requests."""
    now = time.monotonic()
    for account, times in list(_started.items()):
        while times and now - times[0] >= 60:
            times.popleft()
        if not times:
            del _started[account]

    is_full = sum(_running.values()) >= MAX_AT_ONCE_TOGETHER
    if is_full or _running.get(account_id, 0) >= MAX_AT_ONCE or len(_started.get(account_id, ())) >= MAX_PER_MINUTE:
        raise AiProblem("too-many")
    _started.setdefault(account_id, deque()).append(now)
    _running[account_id] = _running.get(account_id, 0) + 1
    try:
        yield
    finally:
        _running[account_id] -= 1
        if not _running[account_id]:
            del _running[account_id]


async def _read_body(request: Request, max_bytes: int) -> bytes:
    body = bytearray()
    try:
        async with asyncio.timeout(MAX_UPLOAD_SECONDS):
            async for chunk in request.stream():
                body += chunk
                if len(body) > max_bytes:
                    raise AiProblem("too-big")
    except TimeoutError:
        raise AiProblem("too-slow")
    return bytes(body)


async def _ask_company(saved: SavedKey, question: dict) -> dict:
    headers = {"Authorization": f"Bearer {saved.key}"}
    try:
        async with asyncio.timeout(MAX_ANSWER_SECONDS), httpx.AsyncClient(timeout=httpx.Timeout(None, connect=10)) as client:
            address = COMPANIES[saved.company].address
            answer = await client.post(address, json=question, headers=headers)
            if answer.status_code >= 500:
                # Their servers are sometimes busy for a moment
                await asyncio.sleep(RETRY_AFTER_SECONDS)
                answer = await client.post(address, json=question, headers=headers)
    except TimeoutError:
        raise AiProblem("too-slow")
    except httpx.HTTPError as error:
        logger.warning("%s can't be reached: %s", saved.company, type(error).__name__)
        raise AiProblem("company-down")

    if answer.status_code != 200:
        logger.warning("%s answered with %s", saved.company, answer.status_code)
        raise AiProblem(COMPANY_PROBLEMS.get(answer.status_code, "company-down" if answer.status_code >= 500 else "failed"))
    try:
        choice = answer.json()["choices"][0]
        message = AssistantMessage.model_validate(choice["message"])
    except (ValueError, LookupError, TypeError):
        # Without the reason, because that would quote the answer
        logger.warning("%s sent an answer that can't be read", saved.company)
        raise AiProblem("failed") from None
    return {"message": _write_message(message), "is_cut_off": choice.get("finish_reason") == "length"}


async def _wait_until_gone(request: Request) -> None:
    while (await request.receive())["type"] != "http.disconnect":
        pass


async def _ask_while_there(request: Request, saved: SavedKey, question: dict) -> dict | None:
    """Stops asking as soon as the person cancels or closes the page. None then."""
    asking = asyncio.create_task(_ask_company(saved, question))
    leaving = asyncio.create_task(_wait_until_gone(request))
    try:
        await asyncio.wait({asking, leaving}, return_when=asyncio.FIRST_COMPLETED)
        return await asking if asking.done() else None
    finally:
        asking.cancel()
        leaving.cancel()
        await asyncio.gather(asking, leaving, return_exceptions=True)


def _problem(code: str) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=STATUS[code], headers=NO_STORE)


def _nobody() -> Response:
    """For someone who already left. Only shows up in the server's own list of requests."""
    return Response(status_code=499)


def _show(saved: SavedKey | None) -> JSONResponse:
    key = {"end": saved.end, "company": saved.company, "model": saved.model} if saved else None
    return JSONResponse({"key": key}, headers=NO_STORE)


def get_account_id(caller: Caller = Depends(get_caller)) -> str:
    if caller.account_id is None:
        raise HTTPException(401, "Unauthorized")
    return caller.account_id


# These open the database only for a moment, instead of with get_db: an answer can take two minutes, and the
# other apps would run out of connections.


@router.get("/ai-key")
async def show_key(account_id: str = Depends(get_account_id)):
    if not ai_keys.is_available():
        return _problem("not-available")
    async with AsyncSessionLocal() as db:
        return _show(await ai_keys.load(db, account_id))


@router.put("/ai-key")
async def save_key(request: Request, account_id: str = Depends(get_account_id)):
    if not ai_keys.is_available():
        return _problem("not-available")
    try:
        # By hand, because FastAPI's own message about a wrong body repeats what was sent
        key = KeyIn.model_validate_json(await _read_body(request, MAX_KEY_BYTES)).key.strip()
    except (ValidationError, AiProblem):
        return _problem("bad-key")
    except ClientDisconnect:
        return _nobody()
    if not ai_keys.LOOKS_RIGHT.fullmatch(key):
        return _problem("bad-key")
    async with AsyncSessionLocal() as db:
        return _show(await ai_keys.save(db, account_id, key, DEFAULT_COMPANY, COMPANIES[DEFAULT_COMPANY].models[0]))


@router.delete("/ai-key")
async def remove_key(account_id: str = Depends(get_account_id)):
    """Works without the secret too, so a key can always be deleted."""
    async with AsyncSessionLocal() as db:
        await ai_keys.remove(db, account_id)
    return _show(None)


@router.post("/ai-chat")
async def ask(request: Request, account_id: str = Depends(get_account_id)):
    if not ai_keys.is_available():
        return _problem("not-available")
    try:
        with _take_turn(account_id):
            async with AsyncSessionLocal() as db:
                saved = await ai_keys.load(db, account_id)
            if saved is None or saved.company not in COMPANIES:
                return _problem("no-key")
            try:
                question = Question.model_validate_json(await _read_body(request, MAX_QUESTION_BYTES))
            except ValidationError:
                return _problem("bad-question")
            answer = await _ask_while_there(request, saved, _write_question(question, saved))
    except AiProblem as problem:
        return _problem(problem.code)
    except ClientDisconnect:
        return _nobody()
    return JSONResponse(answer, headers=NO_STORE) if answer else _nobody()
