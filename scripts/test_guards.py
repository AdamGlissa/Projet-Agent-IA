r"""Checks of the two guards against made-up citations and endless revisions, without Ollama.

Usage (from the repo root):
    .venv\Scripts\python scripts\test_guards.py

1. `check_citations` (Reviewer tool) on a few resume.md / corpus.json pairs.
2. `RevisionLimit` (agent.py middleware): a scripted model asks for the writer
   4 times; the 4th call must be blocked, so the writer runs at most 3 times.
"""

from __future__ import annotations

import io
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel  # noqa: E402
from langchain_core.messages import AIMessage  # noqa: E402
from langchain_core.runnables import RunnableConfig  # noqa: E402

import agent  # noqa: E402
import tools.agent_tools as agent_tools  # noqa: E402
from tools.guards import MAX_WRITER_CALLS  # noqa: E402

CORPUS = [
    {"arxiv_id": "2002.05709", "title": "SimCLR", "authors": ["Ting Chen"], "year": 2020},
    {"arxiv_id": "2006.07733", "title": "BYOL", "authors": ["Jean-Bastien Grill"], "year": 2020},
]


class ScriptedModel(FakeMessagesListChatModel):
    """Fake model that replays `responses`; `bind_tools` is a no-op."""

    def bind_tools(self, tools: Any, **kwargs: Any) -> "ScriptedModel":  # noqa: ANN401, ARG002
        return self


def check(run_dir: Path, resume: str | None) -> str:
    """Run check_citations on a run folder holding CORPUS and `resume` (None: no resume.md)."""
    (run_dir / "corpus.json").write_text(json.dumps(CORPUS), encoding="utf-8")
    resume_file = run_dir / "resume.md"
    resume_file.unlink(missing_ok=True)
    if resume is not None:
        resume_file.write_text(resume, encoding="utf-8")
    agent_tools.RUN_DIR = run_dir
    return agent_tools.check_citations.invoke({})


def main() -> None:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows console is cp1252

    with tempfile.TemporaryDirectory() as tmp:
        run_dir = Path(tmp)

        print("\n1) check_citations")
        out = check(run_dir, "SimCLR [arxiv:2002.05709] et BYOL [arXiv:2006.07733v2].")
        print(f"   all valid      -> {out!r}")
        assert "2 valid" in out and "No citation outside" in out and "BLOCKING" not in out

        out = check(run_dir, "SimCLR [arxiv:2002.05709] et un faux [arxiv:1999.99999].")
        print(f"   made-up id     -> {out!r}")
        assert "BLOCKING" in out and "1999.99999" in out and "2006.07733" in out

        out = check(run_dir, "Aucune citation au bon format (Chen, 2020).")
        print(f"   no [arxiv:ID]  -> {out!r}")
        assert "no [arxiv:ID] citation" in out

        out = check(run_dir, None)
        print(f"   no resume.md   -> {out!r}")
        assert "missing or empty" in out

        print(f"\n2) RevisionLimit: the orchestrator asks for the writer {MAX_WRITER_CALLS + 1} times")
        responses = []
        for i in range(MAX_WRITER_CALLS + 1):
            responses.append(AIMessage(content="", tool_calls=[{
                "name": "task",
                "args": {"description": "Write resume.md", "subagent_type": "writer"},
                "id": f"call_writer_{i}",
            }]))
            if i < MAX_WRITER_CALLS:  # the blocked call never reaches the writer
                responses.append(AIMessage(content=f"writer pass {i + 1} done"))
        responses.append(AIMessage(content="Stopped: revision limit reached."))
        agent.MODEL = ScriptedModel(responses=responses)
        graph = agent.build_agent(run_dir)
        config: RunnableConfig = {"configurable": {"thread_id": "guards"}, "recursion_limit": 60}
        result = graph.invoke({"messages": [{"role": "user", "content": "Fais la revue."}]}, config=config)

        task_results = [m.text for m in result["messages"] if m.type == "tool"]
        for text in task_results:
            print(f"   task -> {text[:90]!r}")
        assert task_results[:MAX_WRITER_CALLS] == [f"writer pass {i + 1} done" for i in range(MAX_WRITER_CALLS)]
        assert task_results[MAX_WRITER_CALLS].startswith("Revision limit reached"), task_results

    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
