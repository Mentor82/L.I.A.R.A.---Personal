"""Parse streamed response blocks for both LiNeP and Ollama."""

import json
from dataclasses import dataclass
from typing import Callable, Optional

from services.chat_stream.generator_helpers import (
    _append_linep_tool_call,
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
        self.linep_calls = linep_calls
        self.thinking = ThinkingSplitter()
        self.extractors = [
            TaskBlockExtractor(), FactCheckBlockExtractor(), WorkspaceArtifactBlockExtractor(),
        ]
        if linep_calls is not None:
            self.extractors.append(ToolCallBlockExtractor())

    async def feed(self, text: str):
        thinking, content = self.thinking.feed(text)
        if thinking:
            yield self.state.record_thinking(thinking)
        async for event in self._process(content):
            yield event

    async def flush(self):
        thinking, content = self.thinking.flush()
        if thinking:
            yield self.state.record_thinking(thinking)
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
                    self.state.tasks = parse_task_items(block)
                    yield f"data: {json.dumps({'type': 'tasks', 'items': self.state.tasks})}\n\n"
            elif isinstance(extractor, FactCheckBlockExtractor):
                for block in blocks:
                    yield f"data: {json.dumps({'type': 'factcheck', 'items': parse_factcheck_items(block)})}\n\n"
            elif isinstance(extractor, WorkspaceArtifactBlockExtractor):
                async for event in _handle_workspace_artifact_blocks(blocks, self.user_id, self.session_id):
                    yield event
            elif isinstance(extractor, ToolCallBlockExtractor):
                for block in blocks:
                    _append_linep_tool_call(self.linep_calls, block)

        if text and (event := self.record_content(text)):
            yield event
