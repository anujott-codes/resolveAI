import asyncio
import json
from collections.abc import Callable

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import ValidationError

from app.agent import graph
from app.agent.evidence import Draft, Passage, validate
from app.agent.prompts import CHAT_FINALIZE
from app.agent.tools import Investigation
from app.schemas.chat import Change, Edit, Payload
from app.schemas.investigation import Citation
from app.services.changes import changes
from app.services.github_client import GitHubError


class ResponseDraft(Draft):
    edits: list[Edit]
    actions: list[Payload]


def passages(buffer: str):
    """Read only closed JSON values. An incomplete quote must never reach validation."""
    decoder = json.JSONDecoder()
    rest = buffer.lstrip()
    if not rest.startswith("{"):
        return
    rest = rest[1:].lstrip()
    try:
        while rest:
            key, offset = decoder.raw_decode(rest)
            rest = rest[offset:].lstrip()
            if not rest.startswith(":"):
                return
            rest = rest[1:].lstrip()
            if key == "passages" and rest.startswith("["):
                rest = rest[1:].lstrip()
                while rest:
                    value, offset = decoder.raw_decode(rest)
                    yield Passage.model_validate(value)
                    rest = rest[offset:].lstrip()
                    if not rest.startswith(","):
                        return
                    rest = rest[1:].lstrip()
                return
            _, offset = decoder.raw_decode(rest)
            rest = rest[offset:].lstrip()
            if not rest.startswith(","):
                return
            rest = rest[1:].lstrip()
    except json.JSONDecodeError:
        return


class StreamAnswer:
    def __init__(self, run: Investigation, emit: Callable[[str, dict], None]):
        self.run = run
        self.emit = emit
        self.citations: dict[str, Citation] = {}
        self.text = ""
        self.proposals: list[Change] = []
        self.actions: list[Payload] = []
        self.clarification = False

    def check(self, passage: Passage):
        with self.run.snapshot() as row:
            return validate(self.run.settings, row, self.run.evidence, Draft(passages=[passage]),
                            self.run.warnings, citations=self.citations, conversational=True)

    def verify_edits(self, edits: list[Edit]):
        with self.run.snapshot() as row:
            return changes(self.run, row, edits, set(self.citations))

    async def finalize(self, context: list[dict]) -> Draft:
        self.emit("activity", {"message": "Checking supporting source"})
        writer = graph.create_model(self.run.settings).bind(
            response_mime_type="application/json", response_json_schema=ResponseDraft.model_json_schema())
        buffer = ""
        seen = []
        async for chunk in writer.astream([SystemMessage(CHAT_FINALIZE), HumanMessage(json.dumps(context))]):
            buffer += chunk.text
            if len(buffer) > 100000:
                raise GitHubError(502, "The response was too large.")
            if "}" not in chunk.text:
                continue
            for i, passage in enumerate(passages(buffer)):
                if i < len(seen):
                    continue
                if i >= 24:
                    raise GitHubError(502, "Too many answer passages.")
                seen.append(passage)
                count = len(self.citations)
                result = await asyncio.to_thread(self.check, passage)
                if not result.answer:
                    continue
                self.clarification |= passage.kind == "question"
                for citation in result.citations[count:]:
                    self.emit("citation", citation.model_dump())
                delta = ("\n\n" if self.text else "") + result.answer
                self.text += delta
                self.emit("text_delta", {"text": delta})
        data = json.loads(buffer)
        draft = Draft.model_validate(data)
        if draft.passages != seen:
            raise GitHubError(502, "Incomplete answer. Retry the question.")
        edits = []
        for item in data.get("edits", [])[:12]:
            try:
                edits.append(Edit.model_validate(item))
            except ValidationError:
                self.run.warnings.append("An invalid edit was omitted.")
        self.proposals = await asyncio.to_thread(self.verify_edits, edits)
        for item in data.get("actions", [])[:8]:
            try:
                payload = Payload.model_validate(item)
                if payload not in self.actions:
                    self.actions.append(payload)
            except ValidationError:
                self.run.warnings.append("An invalid action was omitted.")
        if not self.text:
            self.text = "I couldn’t verify an answer. Share a traceback or a more specific question."
            self.emit("text_delta", {"text": self.text})
        return draft
