"""
Base Agent Engine für L.I.A.R.A.
Implementiert den autonomen ReAct-Loop (Thought -> Action -> Observation).
"""
import os
import json
import re
import logging
import asyncio
import inspect
import requests
from datetime import datetime, timezone
from typing import Dict, List, Any, Optional, Callable, Awaitable

from services.ollama_capabilities import model_supports_tools
from services.workspace_artifacts import save_artifact
from services.cluster_info import cluster_configured
from services.linep_provider import LinepEmptyResponseError, get_linep_provider
from services.tool_dispatch import ToolDispatch
from services.tool_run import PLAN, ToolRun

logger = logging.getLogger(__name__)

OLLAMA_BASE_URL = os.getenv("OLLAMA_HOST", "http://localhost:11434")


class BaseAgent:
    """
    Abstrakte Basisklasse für alle spezialisierten Liara-Agenten.
    """

    def __init__(
        self,
        name: str,
        role_description: str,
        system_prompt: str,
        model: str = "qwen2.5:7b",
        max_steps: int = 12,
        ollama_url: str = OLLAMA_BASE_URL
    ):
        self.name = name
        self.role_description = role_description
        self.system_prompt = system_prompt
        self.model = model
        self.max_steps = max_steps
        self.ollama_url = ollama_url
        self.tools: Dict[str, Dict[str, Any]] = {}

        # Every agent (except the Research Agent itself, to avoid a
        # pointless self-delegation loop) can hand a research question off
        # to the specialized Research Agent instead of guessing/hallucinating
        # facts it has no real way to know.
        if name != "ResearchAgent":
            self._register_research_delegation_tool()

    def _register_research_delegation_tool(self):
        self.register_tool(
            name="delegate_research",
            description=(
                "Delegiert eine Recherche-Teilaufgabe an den spezialisierten Research Agent "
                "(echte Websuche via SearXNG + Wikipedia, mit Quellenangaben und Faktencheck). "
                "Nutze dies für aktuelle Fakten, Dokumentation oder Web-Informationen, die du "
                "nicht sicher weißt - statt zu raten oder zu halluzinieren."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "task": {
                        "type": "string",
                        "description": "Die konkrete Recherche-Frage/Aufgabe für den Research Agent"
                    }
                },
                "required": ["task"]
            },
            handler=self._tool_delegate_research
        )

    async def _tool_delegate_research(self, task: str) -> Dict[str, Any]:
        # Deferred import - avoids a circular import at module load time
        # (research_agent.py imports BaseAgent from this same module).
        from services.agents.research_agent import run_delegated_research
        return await run_delegated_research(task)

    def register_tool(
        self,
        name: str,
        description: str,
        parameters: Dict[str, Any],
        handler: Callable[..., Any]
    ):
        """Registriert ein Werkzeug mit Schema und Handler-Funktion."""
        self.tools[name] = {
            "name": name,
            "description": description,
            "parameters": parameters,
            "handler": handler
        }

    def _build_tools_prompt(self) -> str:
        """Erzeugt die Tool-Definitionen für den System-Prompt."""
        if not self.tools:
            return "Du hast keine externen Tools registriert."

        lines = ["Du hast Zugriff auf folgende Werkzeuge:\n"]
        for t in self.tools.values():
            params_json = json.dumps(t["parameters"], ensure_ascii=False, indent=2)
            lines.append(
                f"### Tool: `{t['name']}`\n"
                f"{t['description']}\n"
                f"Parameter Schema:\n```json\n{params_json}\n```\n"
            )

        lines.append(
            "\n### Formatierungs-Regeln:\n"
            "Wenn du ein Tool aufrufen möchtest, antworte GENAU in diesem Format:\n"
            "Gedanke: <Deine Analyse und der nächste logische Schritt>\n"
            "<tool_call>\n"
            "{\n"
            '  "name": "tool_name",\n'
            '  "arguments": { ... }\n'
            "}\n"
            "</tool_call>\n\n"
            "Wenn du die Aufgabe vollständig erledigt hast oder keine weiteren Tools benötigst:\n"
            "Gedanke: <Zusammenfassung>\n"
            "<final_answer>\n"
            "Deine ausführliche finale Antwort an den Benutzer.\n"
            "</final_answer>\n"
        )
        return "\n".join(lines)

    def _build_native_tools_schema(self) -> List[Dict[str, Any]]:
        """Same tool definitions as _build_tools_prompt(), but as Ollama's
        native tool-calling schema instead of prompt text - register_tool()'s
        `parameters` are already plain JSON Schema, so no conversion needed."""
        return [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t["description"],
                    "parameters": t["parameters"],
                },
            }
            for t in self.tools.values()
        ]

    def _parse_llm_response(self, text: str) -> Dict[str, Any]:
        """Extrahiert Gedanke, Tool-Aufruf oder finale Antwort aus der Modell-Ausgabe."""
        thought_match = re.search(r"Gedanke:\s*(.*?)(?=<tool_call>|<final_answer>|$)", text, re.DOTALL | re.IGNORECASE)
        thought = thought_match.group(1).strip() if thought_match else ""

        # Tool Call suchen
        tool_match = re.fullmatch(
            r"\s*(?:Gedanke:[^\n<]*\n\s*)?<tool_call>\s*({.*?})\s*</tool_call>\s*", text, re.DOTALL
        )
        if tool_match:
            try:
                call_json = json.loads(tool_match.group(1))
                if (not isinstance(call_json.get("name"), str)
                        or not isinstance(call_json.get("arguments", {}), dict)
                        or call_json.keys() - {"name", "arguments"}):
                    raise ValueError("Ungültiges Aufrufformat")
                return {
                    "type": "tool_call",
                    "thought": thought,
                    "tool_name": call_json.get("name"),
                    "arguments": call_json.get("arguments", {})
                }
            except (ValueError, RecursionError) as e:
                return {
                    "type": "parse_error",
                    "thought": thought,
                    "error": f"Tool-Call JSON ungültig: {str(e)}",
                    "raw": tool_match.group(1)
                }

        # Final Answer suchen
        final_match = re.search(r"<final_answer>\s*(.*?)\s*</final_answer>", text, re.DOTALL)
        if final_match:
            return {
                "type": "final_answer",
                "thought": thought,
                "answer": final_match.group(1).strip()
            }

        # Fallback wenn keine Tags verwendet wurden
        return {
            "type": "final_answer",
            "thought": thought,
            "answer": text.strip()
        }

    async def execute_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Any:
        """Führt das angeforderte Tool synchron oder asynchron aus."""
        if tool_name not in self.tools:
            return {"error": f"Tool '{tool_name}' existiert nicht. Verfügbare Tools: {list(self.tools.keys())}"}

        handler = self.tools[tool_name]["handler"]
        try:
            if inspect.iscoroutinefunction(handler):
                return await handler(**arguments)
            else:
                return await asyncio.to_thread(handler, **arguments)
        except TypeError as e:
            return {"error": f"Falsche Parameter für {tool_name}: {str(e)}"}
        except Exception as e:
            logger.exception(f"Fehler bei Ausführung von {tool_name}")
            return {"error": f"Fehler bei Tool-Ausführung ({tool_name}): {str(e)}"}

    async def call_llm(self, messages: List[Dict[str, str]], tools: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """
        Liefert die vollständige Assistant-Nachricht über den Cluster-Adapter
        oder, ohne Cluster-Konfiguration, den lokalen HTTP-Client.
        Der blockierende Cluster-Aufruf läuft in einem Worker-Thread.
        """
        if cluster_configured():
            # Preserve roles/tool results and return the full assistant message.
            # A cluster failure must not silently reroute the agent to local Ollama.
            return await asyncio.to_thread(
                get_linep_provider().chat_message_sync,
                model=self.model, messages=messages, temperature=0.2, tools=tools,
            )

        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": {
                "temperature": 0.2,  # Niedrige Temperatur für präzise Tool-Nutzung
                "repeat_penalty": 1.1  # unset before - a smaller model can loop/repeat over a multi-step ReAct run without this
            }
        }
        if tools:
            payload["tools"] = tools

        try:
            import httpx
            async with httpx.AsyncClient(timeout=90.0) as client:
                res = await client.post(f"{self.ollama_url}/api/chat", json=payload)
                res.raise_for_status()
                data = res.json()
                return data.get("message", {})
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"Ollama API Fehler: {e}")
            raise RuntimeError(f"Ollama Verbindung fehlgeschlagen ({self.model}): {str(e)}")

    async def _save_answer_artifact(
        self, task: str, answer: str, user_id: Optional[int], session_id: Optional[int]
    ) -> Optional[str]:
        """
        Saves a finished task's answer as a file in the session's Workspace ONLY if
        the user explicitly asked for a file to be saved/created. Otherwise keeps the
        answer in the chat/trace without polluting the workspace with .md files.
        """
        if user_id is None or session_id is None:
            return None
        task_lower = task.lower()
        should_save = any(k in task_lower for k in [
            "speichere als datei", "als datei anlegen", "erstelle datei",
            "save as file", "create file", "in datei speichern"
        ])
        if not should_save:
            return None
        return await asyncio.to_thread(save_artifact, user_id, session_id, task, answer, "Ergebnis")

    async def run(
        self,
        task: str,
        user_id: Optional[int] = None,
        session_id: Optional[int] = None,
        callback: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
        is_cancelled: Optional[Callable[[], Awaitable[bool]]] = None,
        resume: bool = False,
        resume_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Haupt-Ausführungsschleife (ReAct Loop).
        """
        async def emit(event_type: str, data: Any):
            if callback:
                try:
                    await callback({"event": event_type, "agent": self.name, "data": data})
                except Exception as e:
                    logger.warning(f"Callback Fehler: {e}")

        original_task = task
        saved_ctx = {}
        if resume:
            if user_id is not None and session_id is not None:
                from services.session_workspace import load_agent_context
                saved_ctx = await asyncio.to_thread(load_agent_context, user_id, session_id, self.name)
            if not saved_ctx.get("continuation_summary") or (resume_id and saved_ctx.get("id") != resume_id):
                error = "Kein passender Zwischenstand vorhanden. Bitte die Aufgabe prüfen."
                await emit("error", {"error": error})
                return {"success": False, "error": error, "steps": 0, "history": []}
            original_task = saved_ctx.get("pending_task", task)
            extra = task if task.strip() and task != original_task else ""
            task = (
                f"Fortsetzung einer pausierten Aufgabe.\nUrsprüngliche Aufgabe: {original_task}\n"
                f"Bisheriger Stand: {saved_ctx['continuation_summary']}\n"
                "Prüfe offene Punkte. Wiederhole keine bereits ausgeführten Aktionen. "
                "Bei unklarem Ausgang erst lesend prüfen oder nachfragen."
            )
            if extra:
                task += f"\nZusätzlicher Hinweis vom Nutzer: {extra}"
                original_task += "\n" + extra

        run = ToolRun(saved_ctx.get("writes", []), original_task)
        stalled = False
        run.receipts.extend(saved_ctx.get("receipts", []))

        async def checkpoint(summary):
            if user_id is None or session_id is None or not summary:
                return None
            from services.session_workspace import save_agent_context
            stamp = datetime.now(timezone.utc).isoformat()
            try:
                await asyncio.to_thread(save_agent_context, user_id, session_id, self.name, {
                    "pending_task": original_task, "continuation_summary": summary,
                    "steps_used": step, "updated_at": stamp, "id": stamp,
                    "writes": sorted(run.writes | run.commands), "receipts": run.receipts[-40:],
                })
            except OSError:
                logger.warning("Agent checkpoint could not be saved", exc_info=True)
                return None
            return stamp

        async def cancelled():
            summary = "Gestoppt. " + (", ".join(run.receipts[-40:]) or "Noch kein Werkzeug ausgeführt.")
            token = await checkpoint(summary)
            await emit("cancelled", {"step": step, "summary": summary, "resume_id": token})
            return {"success": False, "error": "Task durch Benutzer abgebrochen",
                    "steps": step, "history": history_log, "cancelled": True}

        # Prefer Ollama's native tool-calling for models that support it
        # (checked once via /api/show, see ollama_capabilities.py) - a
        # thinking/"harmony"-style model like gpt-oss doesn't reliably follow
        # a freeform "emit a literal <tool_call> tag" prompt convention (its
        # `content` can come back as just a restated thought with no tags at
        # all, which the text parser below has no choice but to treat as a
        # final answer - confirmed live with gpt-oss:120b-cloud). Models
        # without native tool support keep the existing text convention.
        # Cluster tool requests use the native tool contract; local /api/show
        # cannot describe a task whose model is selected remotely by linepd.
        use_native_tools = bool(self.tools) and (
            cluster_configured() or await model_supports_tools(self.model)
        )
        native_tools_schema = self._build_native_tools_schema() if use_native_tools else None

        full_system = self.system_prompt if use_native_tools else f"{self.system_prompt}\n\n{self._build_tools_prompt()}"
        if self.tools:
            full_system += "\n\n" + PLAN
        messages = [
            {"role": "system", "content": full_system},
            {"role": "user", "content": f"Aufgabe:\n{task}"}
        ]

        await emit("start", {"task": task, "model": self.model, "max_steps": self.max_steps, "native_tools": use_native_tools})

        step = 0
        history_log = []

        dispatch = ToolDispatch()
        offered = frozenset(self.tools)
        while step < self.max_steps:
            step += 1

            # Cooperative cancellation: the caller (agent_router.py) checks a
            # cross-worker Redis flag here since a cancel POST can land on a
            # different gunicorn worker than the one running this loop, so
            # there's no local asyncio.Task handle to just .cancel().
            if is_cancelled and await is_cancelled():
                return await cancelled()

            await emit("step_start", {"step": step})

            # Weiche Vorwarnung kurz vor dem Limit, statt eines Hard-Cutoffs
            # ohne Ankündigung - gleiches Prinzip wie bei IDE-Agenten
            # (Cursor/Copilot Agent Mode): dem Modell die Chance geben, selbst
            # rechtzeitig abzuschließen, bevor der Wrap-up-Call unten
            # übernehmen muss.
            if self.max_steps > 2 and step == self.max_steps - 2:
                messages.append({
                    "role": "user",
                    "content": (
                        f"Hinweis: Nur noch {self.max_steps - step} Schritte im Budget. "
                        "Bitte fasse dich kurz, priorisiere das Wesentliche und schließe "
                        "möglichst bald mit einer finalen Antwort ab."
                    )
                })

            # LLM anfragen
            try:
                try:
                    message = await self.call_llm(messages, tools=native_tools_schema)
                except LinepEmptyResponseError:
                    pending = run.recover_empty(native_tools_schema, messages) if step < self.max_steps else None
                    if not pending:
                        raise
                    native_tools_schema = pending
                    continue
                native_tool_calls = dispatch.prepare(message.get("tool_calls"), native_tools_schema)
            except Exception as e:
                await emit("error", {"error": str(e), "step": step})
                return {
                    "success": False,
                    "error": str(e),
                    "steps": step,
                    "history": history_log
                }

            if use_native_tools:
                content = (message.get("content") or "").strip()

                if content:
                    await emit("thought", {"thought": content, "step": step})

                if native_tool_calls:
                    history_log.append({"type": "tool_call", "step": step, "tool_calls": native_tool_calls})
                    messages.append({"role": "assistant", "content": content, "tool_calls": native_tool_calls})

                    previous_count = run.executions
                    for group in run.groups(native_tool_calls):
                        if is_cancelled and await is_cancelled():
                            return await cancelled()
                        for op in group:
                            if not op.skipped:
                                await emit("tool_call", {"tool": op.name, "arguments": op.args, "step": step})
                        await run.execute(group, self.execute_tool)
                        for op in group:
                            await emit("tool_result", {"tool": op.name, "result": op.result,
                                                       "step": step, "reused": op.reused})
                            value = op.result if isinstance(op.result, str) else json.dumps(op.result, ensure_ascii=False)
                            tool_message = {"role": "tool", "content": value}
                            if op.call.get("id"):
                                tool_message["tool_call_id"] = op.call["id"]
                            messages.append(tool_message)
                    if run.executions == previous_count:
                        native_tools_schema = run.remaining_reads(native_tools_schema)
                        if not native_tools_schema:
                            messages.append({"role": "user", "content": "Schließe mit den vorliegenden Ergebnissen ab. Kennzeichne ungeprüfte Quellen."})
                    continue

                # No tool call this turn - the model's content is its answer.
                history_log.append({"type": "final_answer", "step": step, "answer": content})
                if is_cancelled and await is_cancelled():
                    return await cancelled()
                answer_file = await self._save_answer_artifact(task, content, user_id, session_id)
                await self._clear_continuation(user_id, session_id)
                await emit("done", {"answer": content, "answer_file": answer_file, "steps": step})
                return {
                    "success": True,
                    "answer": content,
                    "answer_file": answer_file,
                    "steps": step,
                    "history": history_log
                }

            # --- Prompt-based <tool_call>/<final_answer> convention (models without native tool support) ---
            raw_response = message.get("content", "")
            parsed = self._parse_llm_response(raw_response)
            if parsed["type"] == "tool_call" and parsed["tool_name"] not in offered:
                parsed = {"type": "parse_error", "error": "Werkzeug für diesen Agenten nicht angeboten."}
            parsed["step"] = step
            history_log.append(parsed)

            if parsed.get("thought"):
                await emit("thought", {"thought": parsed["thought"], "step": step})

            # Wenn Final Answer erreicht
            if parsed["type"] == "final_answer":
                if is_cancelled and await is_cancelled():
                    return await cancelled()
                answer_file = await self._save_answer_artifact(task, parsed["answer"], user_id, session_id)
                await self._clear_continuation(user_id, session_id)
                await emit("done", {"answer": parsed["answer"], "answer_file": answer_file, "steps": step})
                return {
                    "success": True,
                    "answer": parsed["answer"],
                    "answer_file": answer_file,
                    "steps": step,
                    "history": history_log
                }

            # Wenn Tool Call
            if parsed["type"] == "tool_call":
                t_name, t_args = parsed["tool_name"], parsed["arguments"]
                group = next(run.groups([{"function": {"name": t_name, "arguments": t_args}}]))
                if group[0].skipped:
                    stalled = True
                    break
                await emit("tool_call", {"tool": t_name, "arguments": t_args, "step": step})
                if is_cancelled and await is_cancelled():
                    return await cancelled()
                await run.execute(group, self.execute_tool)
                observation = group[0].result

                await emit("tool_result", {"tool": t_name, "result": observation, "step": step})

                # Observation zurück in Konversationshistorie einspeisen
                obs_str = json.dumps(observation, ensure_ascii=False) if not isinstance(observation, str) else observation
                messages.append({"role": "assistant", "content": raw_response})
                messages.append({"role": "user", "content": f"Observation aus {t_name}:\n{obs_str}"})

            elif parsed["type"] == "parse_error":
                messages.append({"role": "assistant", "content": raw_response})
                messages.append({
                    "role": "user",
                    "content": f"Fehler beim Parsen deines Tool-Calls: {parsed['error']}. Bitte korrigiere das Format."
                })

        # Max Steps erreicht - statt eines harten Fehlschlags ein Checkpoint:
        # bereits ausgeführte Tool-Aufrufe (Dateien, Recherchen) sind ja nicht
        # ungeschehen, nur weil das Schritt-Budget aufgebraucht ist. Gleiches
        # Prinzip wie bei IDE-Agenten (Cursor, Copilot Agent Mode, Claude Code
        # selbst): ein Wrap-up statt eines stillen Abbruchs, dessen Ergebnis
        # für den nächsten Lauf (resume=True) persistiert wird.
        if is_cancelled and await is_cancelled():
            return await cancelled()
        timeout_msg = f"Maximale Schrittanzahl ({self.max_steps}) erreicht, bevor die Aufgabe abgeschlossen werden konnte."
        if stalled:
            timeout_msg = "Wiederholter Werkzeugaufruf ohne Fortschritt. Aufgabe pausiert."
        continuation_summary = None
        try:
            wrapup_messages = messages + [{
                "role": "user",
                "content": (
                    f"{timeout_msg} Antworte NUR mit "
                    "einer kompakten Zusammenfassung (max. 8 Sätze) des bisherigen "
                    "Stands: was wurde bereits erledigt/geändert, und was ist noch "
                    "offen? Keine Tool-Aufrufe, keine Tags - nur Klartext."
                )
            }]
            wrapup_message = await self.call_llm(wrapup_messages, tools=None)
            continuation_summary = (wrapup_message.get("content") or "").strip() or None
        except Exception as e:
            logger.warning(f"Wrap-up-Zusammenfassung für {self.name} fehlgeschlagen: {e}")

        if is_cancelled and await is_cancelled():
            return await cancelled()
        continuation_summary = continuation_summary or ", ".join(run.receipts[-40:]) or timeout_msg
        token = await checkpoint(continuation_summary)
        await emit("paused", {"message": timeout_msg, "summary": continuation_summary,
                              "steps": step, "resume_id": token})
        return {
            "success": False,
            "paused": True,
            "error": timeout_msg,
            "continuation_summary": continuation_summary,
            "steps": step,
            "history": history_log
        }

    async def _clear_continuation(self, user_id: Optional[int], session_id: Optional[int]) -> None:
        """Löscht einen evtl. gespeicherten Fortsetzungs-Stand nach
        erfolgreichem Abschluss, damit er keinen späteren, unabhängigen Task
        in derselben Session mit veraltetem Kontext verwechselt."""
        if user_id is None or session_id is None:
            return
        try:
            from services.session_workspace import clear_agent_context
            await asyncio.to_thread(clear_agent_context, user_id, session_id, self.name)
        except Exception as e:
            logger.warning(f"Konnte Fortsetzungs-Stand für {self.name} nicht löschen: {e}")
