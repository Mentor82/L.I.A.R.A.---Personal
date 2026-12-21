"""Hold only a possible standalone XML request until the model finishes."""
from services.tool_parser import get_tool_parser


class ToolCallBlockExtractor:
    def __init__(self, calls: list[dict]):
        self.calls = calls
        self.pending = ""
        self.possible = True

    def feed(self, text: str) -> str:
        if not self.possible:
            return text
        self.pending += text
        prefix = self.pending.lstrip()
        if "<tool_call>".startswith(prefix) or prefix.startswith("<tool_call>"):
            return ""
        self.possible = False
        return self.flush()

    def flush(self) -> str:
        text, self.pending = self.pending, ""
        call = get_tool_parser().extract_tool_call(text)
        if not call:
            return text
        # A native batch is authoritative, regardless of chunk arrival order.
        if not self.calls:
            self.calls.append({"function": {"name": call.tool_name, "arguments": call.parameters}})
        return ""
