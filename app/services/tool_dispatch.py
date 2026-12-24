"""Validate a complete round before running any tool. State lives for one request."""
import json


class InvalidToolCall(ValueError):
    pass


class ToolDispatch:
    def __init__(self):
        self._seen = {}

    def prepare(self, calls, tools):
        if not calls:
            return []
        allowed = {schema["function"]["name"] for schema in tools or ()}
        pending = {}
        batch = []
        named = set()
        anonymous = set()
        for call in calls:
            fn = call.get("function") if isinstance(call, dict) else None
            if not isinstance(fn, dict) or not isinstance(fn.get("name"), str) or fn["name"] not in allowed:
                raise InvalidToolCall("Werkzeug für diese Anfrage nicht angeboten.")
            args = fn.get("arguments", {})
            call_id = call.get("id")
            valid_id = call_id is None or (isinstance(call_id, str) and call_id.strip())
            if not isinstance(args, dict) or not valid_id:
                raise InvalidToolCall("Ungültige Werkzeugparameter oder Aufruf-ID.")
            signature = (fn["name"], json.dumps(args, sort_keys=True, ensure_ascii=False))
            if call_id is None:
                # ID-less transports can repeat a frame. A later round may
                # intentionally request a fresh observation with the same arguments.
                if signature in anonymous:
                    continue
                anonymous.add(signature)
            else:
                named.add(signature)
                previous = pending.get(call_id, self._seen.get(call_id))
                if previous is not None:
                    if previous != signature:
                        raise InvalidToolCall("Widersprüchliche Werkzeugaufrufe mit derselben ID.")
                    continue
                pending[call_id] = signature
            batch.append((call, signature))
        # Prefer the correlated copy if a provider also emitted an unnumbered frame.
        selected = [call for call, sig in batch if call.get("id") or sig not in named]
        if not selected:
            raise InvalidToolCall("Bereits verarbeitete Werkzeugaufrufe wurden erneut gesendet.")
        self._seen.update(pending)
        return selected
