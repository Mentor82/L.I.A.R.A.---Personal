"""
🔍 Tool-Call Parser
Extrahiert Tool-Aufrufe aus Ollama-Antworten
"""
import re
import json
from typing import Optional, Dict, Any, List
from dataclasses import dataclass


@dataclass
class ToolCall:
    """Geparster Tool-Aufruf"""
    tool_name: str
    parameters: Dict[str, Any]
    raw_text: str
    confidence: float = 1.0


class ToolCallParser:
    """Text protocol: only one complete, explicitly tagged request is executable."""

    def extract_tool_call(self, text: str) -> Optional[ToolCall]:
        match = re.fullmatch(r"\s*<tool_call>(.*?)</tool_call>\s*", text, re.S)
        if not match:
            return None
        try:
            data = json.loads(match[1])
        except (ValueError, RecursionError):
            return None
        if not isinstance(data, dict) or data.keys() - {"tool", "parameters"}:
            return None
        name, params = data.get("tool"), data.get("parameters", {})
        if not isinstance(name, str) or not name.strip() or not isinstance(params, dict):
            return None
        return ToolCall(name, params, text)

    def contains_tool_call(self, text: str) -> bool:
        return self.extract_tool_call(text) is not None

    def extract_all_tool_calls(self, text: str) -> List[ToolCall]:
        call = self.extract_tool_call(text)
        return [call] if call else []

    def remove_tool_calls(self, text: str) -> str:
        return "" if self.contains_tool_call(text) else text

    def validate_tool_call(self, tool_call: ToolCall, required_params: List[str]) -> bool:
        """
        Validiere ob alle erforderlichen Parameter vorhanden sind
        
        Args:
            tool_call: Der Tool-Call
            required_params: Liste erforderlicher Parameter-Namen
            
        Returns:
            True wenn valide
        """
        return all(
            param in tool_call.parameters
            for param in required_params
        )


# Singleton instance
_parser = None

def get_tool_parser() -> ToolCallParser:
    """Get or create ToolCallParser singleton"""
    global _parser
    if _parser is None:
        _parser = ToolCallParser()
    return _parser
