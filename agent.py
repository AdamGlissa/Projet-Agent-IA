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

from langchain.chat_models import init_chat_model

from dotenv import load_dotenv

load_dotenv()

MODEL = init_chat_model(
    model="qwen2.5:3b",
    model_provider="ollama",
    base_url="http://localhost:11434",
    temperature=0.5,
    num_ctx=16384,
)


def build_agent(run_dir: Path):
    """Crée l'agent pour un lancement : ses fichiers vont dans `run_dir`."""
    return create_deep_agent(
        model=MODEL,
        system_prompt=load_prompt("orchestrator"),
        subagents=SUBAGENTS,
        backend=FilesystemBackend(root_dir=str(run_dir), virtual_mode=True),
        checkpointer=InMemorySaver(),
    )