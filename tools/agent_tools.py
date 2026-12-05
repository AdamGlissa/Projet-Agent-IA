"""Agent tools: search_arxiv and submit_corpus_for_review (Researcher), retrieve_passages
(Writer, Reviewer), check_citations (Reviewer), export_review_markdown (orchestrator).
RUN_DIR is set by run.py at startup."""
import json
import threading
from pathlib import Path

from langchain_core.tools import tool

from tools.arxiv_search import search_arxiv as _search_arxiv
from tools.export_review import cited_arxiv_ids, export_review, unknown_citations
from tools.indexing import embed_texts, get_collection, index_corpus

RUN_DIR: Path | None = None
# Cosine distance above which a chunk is not relevant. Measured on the test corpus:
# on-topic questions give 0.17-0.33, off-topic ones 0.34-0.53.
MAX_DISTANCE = 0.35
PASSAGE_CHARS = 700  # excerpt length returned to the model (chunks are ~1500 chars)
_seen_lock = threading.Lock()  # the model may call search_arxiv several times in parallel


def _run_dir() -> Path:
    """Return the folder of the current run (set by run.py)."""
    if RUN_DIR is None:
        raise RuntimeError("RUN_DIR is not set: start the agent with run.py")
    return RUN_DIR


def _seen_path() -> Path:
    return _run_dir() / "search_results.json"


def _load_seen() -> dict:
    p = _seen_path()
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


@tool("search_arxiv")
def search_arxiv(query: str, max_results: int = 15) -> str:
    """Search arXiv papers. Returns id, title, year and a short abstract per paper.
    Example: search_arxiv("contrastive learning image representation", 15)"""
    papers = _search_arxiv(query, max_results)
    with _seen_lock:
        seen = _load_seen()
        seen.update({p["arxiv_id"]: p for p in papers})
        _seen_path().write_text(json.dumps(seen, ensure_ascii=False, indent=2), encoding="utf-8")
    if not papers:
        return "No paper found. Try other keywords or fewer words."
    return "\n".join(
        f"[{p['arxiv_id']}] {p['title']} ({p['year']}): {p['abstract'][:400]}..." for p in papers
    )


@tool("submit_corpus_for_review")
def submit_corpus_for_review(paper_ids: list[str], rationale: str) -> str:
    """Submit your final selection of papers to the user for approval.
    Call it when the selection is final; again only if the user rejected it. rationale: one line per paper."""
    # Runs only after the user approved or edited the call (interrupt_on).
    run_dir = _run_dir()
    seen = _load_seen()
    papers = [seen[i] for i in paper_ids if i in seen]
    unknown = [i for i in paper_ids if i not in seen]
    if not papers:
        return f"None of these ids come from search_arxiv: {unknown}. Search first, then submit real ids."
    (run_dir / "corpus.json").write_text(json.dumps(papers, ensure_ascii=False, indent=2), encoding="utf-8")
    report = index_corpus(papers, run_id=run_dir.name)
    (run_dir / "index_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    msg = f"Corpus approved and indexed: {report['indexed']} ({report['chunks']} chunks)."
    if unknown:
        msg += f" Ignored unknown ids: {unknown}."
    return msg


@tool("export_review_markdown")
def export_review_markdown(rationale: str) -> str:
    """Export the validated summary: writes output/review.md and output/references.bib.
    Call it once, after the reviewer validated resume.md. rationale: one line on what is exported."""
    # Runs only after the user approved the call (interrupt_on). `rationale` is
    # not used here: it is what the user reads at the approval prompt.
    run_dir = _run_dir()
    try:
        report = export_review(run_dir)
    except (FileNotFoundError, ValueError) as exc:  # ValueError also covers a broken corpus.json
        return f"Export failed: {exc}"
    msg = (
        f"Exported {report['review'].relative_to(run_dir).as_posix()} and "
        f"{report['bib'].relative_to(run_dir).as_posix()} in {run_dir} "
        f"({len(report['cited'])} references)."
    )
    if report["whole_corpus"]:
        msg += " No citation recognized in resume.md: every approved paper was included."
    elif report["uncited"]:
        msg += f" Left out, not cited in the summary: {report['uncited']}."
    return msg


@tool("retrieve_passages")
def retrieve_passages(query: str, k: int = 5) -> str:
    """Search the full text of the approved papers for passages answering a precise question.
    Returns short excerpts, each tagged with its [arxiv:ID].
    query: the precise fact you need, built from the notes or the summary you are working on
    (method name + what you look for: result, dataset, limitation). Never a file name."""
    run_id = _run_dir().name
    k = max(1, min(k, 10))
    try:
        collection = get_collection()
        result = collection.query(
            query_embeddings=embed_texts([query], kind="query"),
            n_results=k,
            where={"run_id": run_id},
        )
    except Exception as exc:  # Ollama down, ChromaDB error...: report it, never crash the agent
        return f"Retrieval failed ({exc}). Rely on notes_recherche.md and say so."

    hits = [
        (doc, meta, dist)
        for doc, meta, dist in zip(result["documents"][0], result["metadatas"][0], result["distances"][0])
        if dist <= MAX_DISTANCE
    ]
    if not result["ids"][0]:
        return "No indexed passage for this run: the corpus has not been approved and indexed yet."
    if not hits:
        return (
            f"No relevant passage found for {query!r} in the approved papers. "
            "Try other, more precise keywords; if still nothing, do not state this point."
        )

    lines = []
    for doc, meta, dist in hits:
        excerpt = " ".join(doc.split())[:PASSAGE_CHARS]
        source = "full text" if meta["source"] == "pdf" else "abstract only"
        lines.append(
            f"[arxiv:{meta['arxiv_id']}] {meta['title']} ({meta['year']}, {source}, "
            f"distance {dist:.2f}):\n{excerpt}..."
        )
    return "\n\n".join(lines)


@tool("check_citations")
def check_citations() -> str:
    """Check every [arxiv:ID] citation of resume.md against the approved corpus (corpus.json).
    Reports citations outside the corpus (made up: blocking defect) and approved papers never
    cited. Takes no argument. Call it first, before writing your verdict."""
    # Same check as the export (unknown_citations), run during the review loop so a
    # made-up citation is fixed by the writer before the user is asked to approve the export.
    run_dir = _run_dir()
    resume = run_dir / "resume.md"
    corpus_file = run_dir / "corpus.json"
    if not resume.is_file() or not resume.read_text(encoding="utf-8").strip():
        return "resume.md is missing or empty: verdict À CORRIGER, the writer must write it first."
    if not corpus_file.is_file():
        return "corpus.json is missing: the corpus was never approved, so no citation can be checked."
    try:
        papers = [p for p in json.loads(corpus_file.read_text(encoding="utf-8")) if isinstance(p, dict)]
    except (ValueError, TypeError) as exc:
        return f"corpus.json is unreadable ({exc}): citations cannot be checked."

    summary = resume.read_text(encoding="utf-8")
    cited = cited_arxiv_ids(summary)
    if not cited:
        return (
            "resume.md contains no [arxiv:ID] citation. BLOCKING defect: every claim must cite "
            "its paper as [arxiv:ID]."
        )
    unknown = unknown_citations(summary, papers)
    never_cited = [p["arxiv_id"] for p in papers if p.get("arxiv_id", "").lower() not in cited]
    lines = [f"{len(cited) - len(unknown)} valid citation(s) of approved papers."]
    if unknown:
        lines.append(
            f"BLOCKING: citations outside the approved corpus (made up or external): {unknown}. "
            "Verdict À CORRIGER: the writer must remove them or replace them with approved papers."
        )
    else:
        lines.append("No citation outside the approved corpus.")
    if never_cited:
        lines.append(f"Approved papers never cited (completeness, minor unless central): {never_cited}.")
    return "\n".join(lines)
