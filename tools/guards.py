"""Guards written as fixed code, so they hold whatever the model does."""

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage

MAX_WRITER_CALLS = 3  # 1 first draft + 2 revisions (canvas: "max 2 revisions")


class RevisionLimit(AgentMiddleware):
    """Block the orchestrator's `task` calls to the writer beyond `max_writer_calls`.

    The prompt also asks for two revisions at most, but a small model can forget it;
    this counter cannot. Fixes asked after a refused export count too. A new agent,
    so a new counter, is built for each run (run.py calls build_agent once).
    """

    def __init__(self, max_writer_calls: int = MAX_WRITER_CALLS) -> None:
        super().__init__()
        self.max_writer_calls = max_writer_calls
        self.writer_calls = 0

    def wrap_tool_call(self, request, handler):
        call = request.tool_call
        if call["name"] == "task" and call["args"].get("subagent_type") == "writer":
            if self.writer_calls >= self.max_writer_calls:
                # Answer in place of the writer: the orchestrator reads this as the tool result.
                return ToolMessage(
                    content=(
                        f"Revision limit reached ({self.max_writer_calls} writer calls: "
                        "1 draft + 2 revisions). Do not call the writer again. If the reviewer "
                        "validated resume.md, call export_review_markdown; otherwise stop and "
                        "report the remaining issues listed in review.md to the user."
                    ),
                    tool_call_id=call["id"],
                    name="task",
                )
            self.writer_calls += 1
        return handler(request)
