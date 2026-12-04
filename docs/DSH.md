# DSH registration

Verified on DSH headless **new sessions** and in the current DSH desktop
session on the build machine. A separate fresh desktop session was not run
after installation; the headless new-session test is the discovery evidence.

1. Clone this repository and keep the absolute path.
2. Generate a machine-specific MCP bundle:

```powershell
python .\scripts\install_dsh_bundle.py
```

3. Install the generated directory (`state/dsh-mcp-bundle` by default) through
   **Plugins > Add plugin**, or `plugin_manager install_bundle`.
4. Start a **new** DSH session.
5. Ask the Agent to call `mcp__lcr__capabilities`; a successful call returns
   `{"status":"ok",...}`.
6. For a plan-only request, say: “Only show plans; do not execute.” The Agent
   should call only `mcp__lcr__plan`.
7. To execute, call `mcp__lcr__run` with the chosen `plan_id`.

The bundle uses the installed `@deepseek-ai/dsh-mcp-client`; it does not copy
the DSH client into this repository. The cloud sub-session used by `run` is a
DSH headless one-shot session, and the MCP server is not exposed to it, so it
cannot recursively call the router.

If the local bundle fails, `doctor` reports the MCP server startup separately
from the local endpoint and cloud executor. Remove the bundle through
**Plugins** or `plugin_manager remove_bundle` and re-add after fixing the path.
