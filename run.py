import json
import sys
import time
import uuid
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(override=True)  # avant le reste, et le .env l'emporte sur le terminal (LangSmith)

from langchain_core.runnables import RunnableConfig  # noqa: E402
from langgraph.types import Command  # noqa: E402

import tools.agent_tools as agent_tools  # noqa: E402
from agent import build_agent  # noqa: E402

question = " ".join(sys.argv[1:]) or "State of the art of contrastive learning for image representation, 2020-2025"
run_id = uuid.uuid4().hex[:8]
run_dir = (Path("runs") / run_id).resolve()
run_dir.mkdir(parents=True)
agent_tools.RUN_DIR = run_dir

agent = build_agent(run_dir)
config: RunnableConfig = {"configurable": {"thread_id": run_id}, "recursion_limit": 60}  # safety net; RevisionLimit stops loops first
start = time.monotonic()


def log(text: str, depth: int) -> None:
    """Print one progress line, indented when it comes from a subagent."""
    elapsed = int(time.monotonic() - start)
    text = " ".join(text.split())
    if len(text) > 120:
        text = text[:117] + "..."
    print(f"[{elapsed // 60:02d}:{elapsed % 60:02d}] {'    ' * depth}{text}", flush=True)


def run_agent(agent_input):
    """Run until the end or the next pause, printing each step; return the state."""
    log("agent running...", 0)
    for namespace, update in agent.stream(
        agent_input, config=config, stream_mode="updates", subgraphs=True
    ):
        if not isinstance(update, dict):  # for the type checker: "updates" always yields dicts
            continue
        for node, values in update.items():
            if node not in ("model", "tools") or not isinstance(values, dict):
                continue
            depth = len(namespace)  # 0 = orchestrator, 1 = subagent
            for message in values.get("messages", []):
                if message.type == "tool":
                    log(f"<- {message.name}: {message.text}", depth)
                elif message.type == "ai":
                    for call in message.tool_calls:
                        log(f"-> {call['name']} {call['args']}", depth)
                    if not message.tool_calls:
                        log(f"answer: {message.text}", depth)
    return agent.get_state(config)


state = run_agent({"messages": [{"role": "user", "content": question}]})


def show_draft() -> None:
    """At the export approval, show what is about to be exported."""
    for name, max_lines in (("resume.md", 40), ("review.md", 8)):
        path = run_dir / name
        print(f"\n--- {name} ---")
        if not path.exists():
            print("(missing)")
            continue
        lines = path.read_text(encoding="utf-8").splitlines()
        print("\n".join(lines[:max_lines]))
        if len(lines) > max_lines:
            print(f"... ({len(lines) - max_lines} more lines in {path})")


def ask_decision(request: dict) -> dict:
    """Show one pending tool call and return the user's decision."""
    if request["name"] == "export_review_markdown":
        # HITL 2: the user must see the draft and the reviewer's verdict before approving.
        print("\n=== Approval needed: export the final review ===")
        show_draft()
        print(f"\nRationale: {request['args'].get('rationale', '')}")
        while True:
            choice = input("[a]pprove export / [r]eject: ").strip().lower()
            if choice == "a":
                return {"type": "approve"}
            if choice == "r":
                return {"type": "reject", "message": input("What must change? ")}
            print("Please answer a or r.")  # export only allows approve / reject (agent.py)

    ids = request["args"].get("paper_ids", [])
    seen_file = run_dir / "search_results.json"
    seen = json.loads(seen_file.read_text(encoding="utf-8")) if seen_file.exists() else {}
    print(f"\n=== Approval needed: {request['name']} ({len(ids)} papers) ===")
    for i in ids:
        print(f"  {i}  {seen.get(i, {}).get('title', '?? (not found by search_arxiv)')}")
    print(f"Rationale: {request['args'].get('rationale', '')}")
    while True:
        choice = input("[a]pprove / [e]dit (remove papers) / [r]eject: ").strip().lower()
        if choice == "a":
            return {"type": "approve"}
        if choice == "r":
            return {"type": "reject", "message": input("Reason: ")}
        if choice == "e":
            drop = input("ids to remove (space-separated): ").split()
            kept = [i for i in ids if i not in drop]
            if not kept:
                print("No paper left: use [r]eject instead.")
                continue
            args = dict(request["args"], paper_ids=kept)
            return {"type": "edit", "edited_action": {"name": request["name"], "args": args}}
        print("Please answer a, e or r.")  # never approve by accident


while interrupts := state.interrupts:
    # One decision per pending call; interrupts are keyed by id because several
    # researchers may be paused at the same time.
    resume = {
        it.id: {"decisions": [ask_decision(r) for r in it.value["action_requests"]]}
        for it in interrupts
    }
    state = run_agent(Command(resume=resume))

print("\n" + state.values["messages"][-1].text)
print(f"\nFiles: {run_dir}")
