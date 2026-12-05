"""Agent orchestrateur pour la recherche et le résumé de papiers scientifiques.

Trois subagents spécialisés : recherche, rédaction, relecture (voir `subagents.py`).
Les subagents sont isolés (ils ne voient pas la conversation du parent) mais
partagent le système de fichiers : c'est par là qu'ils se passent le travail.
"""

from pathlib import Path

from deepagents import create_deep_agent
from deepagents.backends import FilesystemBackend
from langgraph.checkpoint.memory import InMemorySaver

from subagents import SUBAGENTS
from system_prompts import load_prompt
from tools.agent_tools import export_review_markdown
from tools.guards import RevisionLimit

from langchain.chat_models import init_chat_model

from dotenv import load_dotenv

load_dotenv(override=True)  # le .env l'emporte sur les variables du terminal

MODEL = init_chat_model(
    model="qwen2.5:3b",
    model_provider="ollama",
    base_url="http://localhost:11434",
    temperature=0,  # deterministic: fewer malformed tool calls
    num_ctx=16384,
)


def build_agent(run_dir: Path):
    """Crée l'agent pour un lancement : ses fichiers vont dans `run_dir`."""
    return create_deep_agent(
        model=MODEL,
        system_prompt=load_prompt("orchestrator"),
        tools=[export_review_markdown],
        subagents=SUBAGENTS,
        backend=FilesystemBackend(root_dir=str(run_dir), virtual_mode=True),
        # Validation humaine 2 : le graphe se met en pause avant l'export final,
        # et run.py demande la décision à l'utilisateur (comme pour le corpus).
        interrupt_on={
            "export_review_markdown": {"allowed_decisions": ["approve", "reject"]},
        },
        # Limite de révisions garantie par le code : 1 rédaction + 2 révisions.
        middleware=[RevisionLimit()],
        checkpointer=InMemorySaver(),
    )