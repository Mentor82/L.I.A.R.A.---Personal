"""Workspace tool schemas and registration for the agent and chat registries."""

from services.tool_registry import ToolCategory, ToolDefinition, ToolParameter


async def _workspace_list_stub(**kwargs):
    """Placeholder - routed directly in ToolExecutor._execute_tool instead."""
    return {"error": "Not implemented", "tool": "workspace_list_files"}


async def _workspace_read_stub(**kwargs):
    """Placeholder - routed directly in ToolExecutor._execute_tool instead."""
    return {"error": "Not implemented", "tool": "workspace_read_file"}


async def _workspace_propose_stub(**kwargs):
    """Placeholder - routed directly in ToolExecutor._execute_tool instead."""
    return {"error": "Not implemented", "tool": "workspace_propose_change"}


async def _workspace_propose_dependency_stub(**kwargs):
    """Placeholder - routed directly in ToolExecutor._execute_tool instead."""
    return {"error": "Not implemented", "tool": "workspace_propose_dependency_change"}


def register_workspace_tools(registry):
    # 🗂️ Workspace: inspect + propose (Agent-Vorbereitung v1). Reading
    # and proposing are both gated behind the same opt-in consent
    # (user_preferences.workspace_agent_enabled, default False) - see
    # ToolExecutor._check_workspace_agent_consent. privacy_level stays
    # "low" so get_tools_for_ollama() actually offers these to the model;
    # the real gate is requires_consent, exactly like web_search.
    registry.register_tool(ToolDefinition(
        name="workspace_list_files",
        description=(
            "Listet Dateien und Ordner im Workspace der aktuellen Chat-Session auf "
            "(Pfad, Größe, Herkunft) - inklusive Unterordner. Nur möglich, wenn der "
            "Nutzer LIARA Workspace-Zugriff erlaubt hat."
        ),
        category=ToolCategory.WORKSPACE,
        parameters=[],
        function=_workspace_list_stub,
        requires_consent=True,
        privacy_level="low"
    ))

    registry.register_tool(ToolDefinition(
        name="workspace_read_file",
        description="Liest den Inhalt einer Datei im Workspace der aktuellen Chat-Session.",
        category=ToolCategory.WORKSPACE,
        parameters=[
            ToolParameter(
                name="filename",
                type="string",
                description="Relativer Pfad der zu lesenden Datei im Workspace, z.B. 'analyse.py' oder 'utils/helper.py'",
                required=True
            )
        ],
        function=_workspace_read_stub,
        requires_consent=True,
        privacy_level="low"
    ))

    registry.register_tool(ToolDefinition(
        name="workspace_propose_change",
        description=(
            "Schlägt eine Änderung an einer Workspace-Datei vor (anlegen, "
            "überschreiben oder löschen). Ändert NICHTS direkt - der Nutzer "
            "sieht den Vorschlag mit Diff im Workspace-Tab und muss ihn "
            "explizit annehmen, bevor er wirksam wird."
        ),
        category=ToolCategory.WORKSPACE,
        parameters=[
            ToolParameter(
                name="filename",
                type="string",
                description="Relativer Pfad der betroffenen Datei im Workspace, z.B. 'analyse.py' oder 'utils/helper.py' (Zwischenordner werden bei Annahme automatisch angelegt)",
                required=True
            ),
            ToolParameter(
                name="action",
                type="string",
                description="Art der vorgeschlagenen Änderung",
                required=True,
                enum=["create", "update", "delete"]
            ),
            ToolParameter(
                name="content",
                type="string",
                description="Neuer Dateiinhalt (erforderlich bei create/update, entfällt bei delete)",
                required=False
            ),
            ToolParameter(
                name="description",
                type="string",
                description="Kurze Begründung, warum diese Änderung vorgeschlagen wird",
                required=True
            )
        ],
        function=_workspace_propose_stub,
        requires_consent=True,
        privacy_level="low"
    ))

    registry.register_tool(ToolDefinition(
        name="workspace_propose_dependency_change",
        description=(
            "Schlägt vor, ein Python-Paket im venv dieser Session zu "
            "installieren oder zu entfernen. Ändert NICHTS direkt - der "
            "Nutzer sieht den Vorschlag im Workspace-Tab und muss ihn "
            "explizit annehmen, bevor das Paket tatsächlich installiert/"
            "entfernt wird. Nur für Pakete aus PyPI per Name/Version, "
            "keine URLs oder lokalen Pfade."
        ),
        category=ToolCategory.WORKSPACE,
        parameters=[
            ToolParameter(
                name="package",
                type="string",
                description="Paket-Angabe: nur 'name', 'name==version' oder 'name>=version' - keine URLs, keine Flags",
                required=True
            ),
            ToolParameter(
                name="action",
                type="string",
                description="Installieren oder Entfernen",
                required=True,
                enum=["install", "remove"]
            ),
            ToolParameter(
                name="description",
                type="string",
                description="Kurze Begründung, warum dieses Paket gebraucht/entfernt wird",
                required=True
            )
        ],
        function=_workspace_propose_dependency_stub,
        requires_consent=True,
        privacy_level="low"
    ))
