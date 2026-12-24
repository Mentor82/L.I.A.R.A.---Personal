"""Parse streamed response blocks for both LiNeP and Ollama."""

import json
from dataclasses import dataclass
from typing import Callable, Optional

from services.chat_stream.generator_helpers import (
    _handle_workspace_artifact_blocks,
)
from services.factcheck_splitter import FactCheckBlockExtractor, parse_factcheck_items
from services.task_splitter import TaskBlockExtractor, parse_task_items
from services.thinking_splitter import ThinkingSplitter
from services.toolcall_splitter import ToolCallBlockExtractor
from services.workspace_artifact_splitter import WorkspaceArtifactBlockExtractor


@dataclass
class ResponseState:
    """Values retained for persistence across all tool iterations of a reply."""

    thinking: str = ""
    tasks: Optional[list[dict]] = None

    def record_thinking(self, text: str) -> str:
        self.thinking += text
        return f"data: {json.dumps({'type': 'thinking', 'text': text})}\n\n"

    def update_tasks(self, items: list[dict]) -> Optional[str]:
        if self.tasks == items:
            return None
        self.tasks = items
        return f"data: {json.dumps({'type': 'tasks', 'items': items})}\n\n"


class ResponseBlocks:
    """One set of splitters per model iteration, in wire processing order."""

    def __init__(
        self, state: ResponseState, record_content: Callable[[str], Optional[str]],
        user_id: Optional[int], session_id: Optional[int], *,
        linep_calls: Optional[list[dict]] = None,
    ):
        self.state = state
        self.record_content = record_content
        self.user_id = user_id
        self.session_id = session_id
        self.tool_block = ToolCallBlockExtractor(linep_calls) if linep_calls is not None else None
        self.thinking = ThinkingSplitter()
        self.extractors = [
            TaskBlockExtractor(), FactCheckBlockExtractor(), WorkspaceArtifactBlockExtractor(),
        ]

    async def feed(self, text: str):
        thinking, content = self.thinking.feed(text)
        if thinking:
            yield self.state.record_thinking(thinking)
        if self.tool_block:
            content = self.tool_block.feed(content)
        async for event in self._process(content):
            yield event

    async def flush(self, *, interrupted=False):
        if interrupted:
            # Release plain text without committing an artifact on an incomplete turn.
            self.session_id = None
        thinking, content = self.thinking.flush()
        if thinking:
            yield self.state.record_thinking(thinking)
        if self.tool_block:
            content = self.tool_block.feed(content)
            if not interrupted:
                content += self.tool_block.flush()
        async for event in self._process(content):
            yield event

        # A buffered suffix can complete a tag in a later extractor. Pass it
        # through all remaining stages before flushing the next buffer.
        for index, extractor in enumerate(self.extractors):
            async for event in self._process(extractor.flush(), start=index + 1):
                yield event

    async def _process(self, text: str, start: int = 0):
        for extractor in self.extractors[start:]:
            if not text:
                return
            text, blocks = extractor.feed(text)
            if not blocks:
                continue
            if isinstance(extractor, TaskBlockExtractor):
                for block in blocks:
                    if event := self.state.update_tasks(parse_task_items(block)):
                        yield event
            elif isinstance(extractor, FactCheckBlockExtractor):
                for block in blocks:
                    yield f"data: {json.dumps({'type': 'factcheck', 'items': parse_factcheck_items(block)})}\n\n"
            elif isinstance(extractor, WorkspaceArtifactBlockExtractor):
                async for event in _handle_workspace_artifact_blocks(blocks, self.user_id, self.session_id):
                    yield event

        if text and (event := self.record_content(text)):
            yield event
