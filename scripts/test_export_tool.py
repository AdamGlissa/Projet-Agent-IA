r"""End-to-end check of `export_review_markdown`, without Ollama.

Usage (from the repo root):
    .venv\Scripts\python scripts\test_export_tool.py

A scripted model replaces qwen2.5 and calls the tool once, so the check is about
the wiring, not the model. It verifies that the graph pauses before the export
(`interrupt_on` in agent.py), that nothing is written while it is paused, that
the two files appear once the call is approved, and that a rejected call writes
nothing. The resume payload is built exactly as run.py builds it.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel  # noqa: E402
from langchain_core.messages import AIMessage  # noqa: E402
from langchain_core.runnables import RunnableConfig  # noqa: E402
from langgraph.types import Command  # noqa: E402

import agent  # noqa: E402
import tools.agent_tools as agent_tools  # noqa: E402
from tools.export_review import bibtex_entries, export_review  # noqa: E402

CORPUS = [
    {
        "arxiv_id": "2506.09781",
        "title": "On the Similarities of Embeddings in Contrastive Learning",
        "authors": ["Chungpa Lee", "Sehee Lim", "Kibok Lee", "Jy-yong Sohn"],
        "year": 2025,
        "abstract": "...",
        "pdf_url": "https://arxiv.org/pdf/2506.09781",
    },
    {
        # Accented name + a "&" in the title: both must survive to the .bib.
        "arxiv_id": "2002.05709",
        "title": "A Simple Framework for Contrastive Learning & Visual Representations",
        "authors": ["Ting Chen", "Simon Kornblith", "Mohammad Nörouzi", "Geoffrey Hinton"],
        "year": 2020,
        "abstract": "...",
        "pdf_url": "https://arxiv.org/pdf/2002.05709",
    },
    {
        # Not cited at all: must stay out of the bibliography.
        "arxiv_id": "2006.07733",
        "title": "Bootstrap Your Own Latent: A New Approach to Self-Supervised Learning",
        "authors": ["Jean-Bastien Grill", "Florian Strub", "Florent Altché"],
        "year": 2020,
        "abstract": "...",
        "pdf_url": "https://arxiv.org/pdf/2006.07733",
    },
    {
        # Same first surname and year as SimCLR: "(Chen, 2020)" cannot tell them
        # apart, so the inclusive rule keeps this one too. Documented limitation.
        "arxiv_id": "2011.10566",
        "title": "Exploring Simple Siamese Representation Learning",
        "authors": ["Xinlei Chen", "Kaiming He"],
        "year": 2020,
        "abstract": "...",
        "pdf_url": "https://arxiv.org/pdf/2011.10566",
    },
]

# Cites papers 1 and 2 by author; paper 3 (Grill) is never mentioned.
RESUME = """# Apprentissage contrastif

Le cadre SimCLR montre qu'une augmentation forte suffit (Chen, 2020). L'alignement
parfait des paires positives est inatteignable sous un seuil de similarité
(Lee et al., 2025).
"""


class ScriptedModel(FakeMessagesListChatModel):
    """Fake model that replays `responses`; `bind_tools` is a no-op."""

    def bind_tools(self, tools: Any, **kwargs: Any) -> "ScriptedModel":  # noqa: ANN401, ARG002
        return self


def scripted_agent(run_dir: Path):
    """Build the real agent from agent.py, driven by the scripted model."""
    agent_tools.RUN_DIR = run_dir
    agent.MODEL = ScriptedModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "export_review_markdown",
                        "args": {"rationale": "Résumé validé par le reviewer."},
                        "id": "call_export_1",
                    }
                ],
            ),
            AIMessage(content="Export terminé."),
        ]
    )
    return agent.build_agent(run_dir)


def seed(run_dir: Path, *, resume: str = RESUME, corpus: list[dict] | None = None) -> None:
    (run_dir / "corpus.json").write_text(
        json.dumps(CORPUS if corpus is None else corpus, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    if resume:
        (run_dir / "resume.md").write_text(resume, encoding="utf-8")


def drive(run_dir: Path, decision: dict) -> tuple[Any, list[str]]:
    """Run the agent to its pause, answer with `decision`, return (state, tool messages)."""
    graph = scripted_agent(run_dir)
    config: RunnableConfig = {"configurable": {"thread_id": run_dir.name}, "recursion_limit": 20}
    graph.invoke({"messages": [{"role": "user", "content": "Fais la revue."}]}, config=config)
    state = graph.get_state(config)

    interrupts = state.interrupts
    assert interrupts, "the graph did not pause before the export"
    requests = [r for it in interrupts for r in it.value["action_requests"]]
    assert [r["name"] for r in requests] == ["export_review_markdown"], requests
    print(f"   paused on: {requests[0]['name']} {requests[0]['args']}")
    assert not (run_dir / "output").exists(), "output/ written before approval"

    # Same shape as the resume payload built by run.py.
    resume = {it.id: {"decisions": [decision]} for it in interrupts}
    graph.invoke(Command(resume=resume), config=config)
    state = graph.get_state(config)
    assert not state.interrupts, "still paused after the decision"
    tool_messages = [m.text for m in state.values["messages"] if m.type == "tool"]
    return state, tool_messages


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows console is cp1252

    with tempfile.TemporaryDirectory() as tmp:
        print("\n1) approved export")
        run_dir = Path(tmp) / "approved"
        run_dir.mkdir()
        seed(run_dir)
        _, tool_messages = drive(run_dir, {"type": "approve"})
        print(f"   tool said: {tool_messages[-1]}")

        review = (run_dir / "output" / "review.md").read_text(encoding="utf-8")
        bib = (run_dir / "output" / "references.bib").read_text(encoding="utf-8")
        print(f"   output/: {[p.name for p in sorted((run_dir / 'output').iterdir())]}")
        print("   --- references.bib ---")
        print("\n".join(f"   {line}" for line in bib.strip().splitlines()))

        assert review.startswith("# Apprentissage contrastif"), "the summary was not kept as is"
        assert "## Références" in review, "no reference section appended"
        assert "lee2025similarities" in review and "chen2020simple" in review, review
        assert "@misc{lee2025similarities," in bib and "@misc{chen2020simple," in bib, bib
        # Xinlei Chen 2020 is kept: "(Chen, 2020)" matches it as well as SimCLR.
        assert "@misc{chen2020exploring," in bib, bib
        assert bib.count("@misc{") == 3, "expected 3 entries, Grill excluded"
        assert "2006.07733" not in bib, "an uncited paper reached the bibliography"
        assert r"Learning \& Visual" in bib, "'&' not escaped for BibTeX"
        assert "Mohammad Nörouzi" in bib, "accents must survive (UTF-8 .bib)"
        assert "{{On the Similarities" in bib, "title capitals not protected"
        assert "2006.07733" in tool_messages[-1], "the uncited paper was not reported"

        print("\n2) rejected export")
        rejected = Path(tmp) / "rejected"
        rejected.mkdir()
        seed(rejected)
        _, tool_messages = drive(rejected, {"type": "reject", "message": "Pas encore validé."})
        print(f"   tool said: {tool_messages[-1]}")
        assert not (rejected / "output").exists(), "a rejected export wrote files"

        print("\n3) resume.md missing -> readable failure, no crash")
        empty = Path(tmp) / "empty"
        empty.mkdir()
        seed(empty, resume="")
        _, tool_messages = drive(empty, {"type": "approve"})
        print(f"   tool said: {tool_messages[-1]}")
        assert "Export failed" in tool_messages[-1], tool_messages[-1]
        assert not (empty / "output").exists()

        print("\n4) no citation recognized -> whole corpus exported")
        whole = Path(tmp) / "whole"
        whole.mkdir()
        seed(whole, resume="# Revue\n\nAucun nom propre ici.\n")
        report = export_review(whole)
        print(f"   report: {report['cited']} whole_corpus={report['whole_corpus']}")
        assert report["whole_corpus"] and len(report["cited"]) == len(CORPUS)

        print("\n5) made-up citation -> export refused, nothing written")
        fake = Path(tmp) / "fake"
        fake.mkdir()
        seed(fake, resume=RESUME + "\nUn résultat inventé [arxiv:1999.99999].\n")
        _, tool_messages = drive(fake, {"type": "approve"})
        print(f"   tool said: {tool_messages[-1]}")
        assert "Export failed" in tool_messages[-1] and "1999.99999" in tool_messages[-1]
        assert not (fake / "output").exists(), "a review with a made-up citation was exported"

    print("\n6) two papers that would share a key get distinct ones")
    twins = [dict(CORPUS[0], arxiv_id="2506.09781"), dict(CORPUS[0], arxiv_id="2401.00001")]
    keys = [key for key, _ in bibtex_entries(twins)]
    print(f"   keys: {keys}")
    assert keys == ["lee2025similarities", "lee2025similaritiesb"], keys

    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
