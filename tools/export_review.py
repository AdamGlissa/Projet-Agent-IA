"""`export_review`: resume.md + corpus.json -> output/review.md + references.bib.

Plain code (not an LLM tool): it runs after HITL 2, on the summary the reviewer
validated and the user approved for export.

1. Read `resume.md` (the writer's summary) and `corpus.json` (the corpus the
   user approved at HITL 1).
2. Refuse the export if the summary cites an arXiv id that is not in the
   approved corpus (`[arxiv:ID]` format): nothing is written in that case.
   Then decide which papers the summary really cites: its arXiv id, or as a
   safety net its exact title or its first author's family name. This fallback
   stays deliberately inclusive: one extra entry in the bibliography is a lesser
   fault than a reference that is cited but missing.
3. Give each cited paper a BibTeX key (`lee2025similarities`) and write the two
   files side by side in `<run_dir>/output/`.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from pathlib import Path

logger = logging.getLogger(__name__)

OUTPUT_DIR = "output"
REVIEW_NAME = "review.md"
BIB_NAME = "references.bib"

MIN_SURNAME_LEN = 3  # "Li" or "He" as a word would match far too much prose
NEAR_YEAR_CHARS = 30  # window allowed between a short surname and its year
MIN_TITLE_LEN = 15  # below that, a title is too short to be a reliable signal
MAX_LISTED_AUTHORS = 3  # in the Markdown list only; BibTeX keeps every author

# Dropped when picking the title word of a BibTeX key.
_STOPWORDS = {
    "a", "an", "and", "the", "of", "for", "in", "on", "to", "with", "by", "from",
    "at", "as", "or", "is", "are", "using", "via", "based", "towards", "toward",
}
# `&`, `%` and `#` break BibTeX and never mean anything in a title. `$ { } \ _ ^`
# are left as is: arXiv titles use them for maths ("$O(n)$", "L_2"), and escaping
# them would break more entries than it would fix.
_ESCAPES = {"&": r"\&", "%": r"\%", "#": r"\#"}

Entries = list[tuple[str, dict]]


# --------------------------------------------------------------------------- text helpers

def _flat(text: str) -> str:
    """Collapse every run of whitespace, so a line break never hides a match."""
    return " ".join((text or "").split())


def _ascii_lower(text: str) -> str:
    """Lowercase without accents, so "Müller" and "Muller" compare equal."""
    stripped = unicodedata.normalize("NFKD", text or "")
    return stripped.encode("ascii", "ignore").decode("ascii").lower()


def _surname(author: str) -> str:
    """Family name of an author: "Jy-yong Sohn" -> "Sohn", "Lee, Chungpa" -> "Lee"."""
    name = author.split(",", 1)[0] if "," in author else author
    parts = name.split()
    return parts[-1] if parts else ""


# --------------------------------------------------------------------------- citation detection

# "arxiv:2002.05709", "arXiv: 2002.05709v2" or an old-style id "arxiv:hep-th/9901001".
_ARXIV_CITATION = re.compile(
    r"arxiv:\s*(\d{4}\.\d{4,5}|[a-z\-]+(?:\.[a-z]{2})?/\d{7})(?:v\d+)?", re.IGNORECASE
)


def cited_arxiv_ids(summary: str) -> list[str]:
    """Every arXiv id cited as `arxiv:ID` in `summary`, without duplicates, in order of appearance."""
    return list(dict.fromkeys(match.lower() for match in _ARXIV_CITATION.findall(summary)))


def unknown_citations(summary: str, papers: list[dict]) -> list[str]:
    """arXiv ids cited in `summary` that are not in the approved corpus, in order of appearance.

    The reviewer runs the same check earlier, with the `check_citations` tool.
    """
    known = {str(p.get("arxiv_id", "")).lower() for p in papers}
    return [arxiv_id for arxiv_id in cited_arxiv_ids(summary) if arxiv_id not in known]

def _mentions_author(surname: str, year: int | str, haystack: str) -> bool:
    """True if `haystack` names this author, as "(Chen, 2020)" or "Chen et al."."""
    if not surname:
        return False
    word = rf"\b{re.escape(surname)}\b"
    if len(surname) >= MIN_SURNAME_LEN:
        return re.search(word, haystack) is not None
    # "He" or "Li" alone would match far too much prose, so a short surname only
    # counts with its year next to it: "(He, 2016)", "He et al. (2016)".
    if not year:
        return False
    return re.search(rf"{word}.{{0,{NEAR_YEAR_CHARS}}}\b{year}\b", haystack) is not None


def is_cited(paper: dict, haystack: str) -> bool:
    """True if `haystack` (a summary passed through `_ascii_lower`) mentions this paper."""
    arxiv_id = _ascii_lower(paper.get("arxiv_id", ""))
    if arxiv_id and arxiv_id in haystack:
        return True
    title = _ascii_lower(_flat(paper.get("title", "")))
    if len(title) >= MIN_TITLE_LEN and title in haystack:
        return True
    # First author only: the writer cites "(Chen, 2020)" or "Chen et al.", so a
    # paper that merely shares a middle author with a cited one stays out.
    authors = [a for a in paper.get("authors", []) if a.strip()]
    first = _ascii_lower(_surname(authors[0])) if authors else ""
    return _mentions_author(first, paper.get("year") or "", haystack)


def split_cited(papers: list[dict], summary: str) -> tuple[list[dict], list[dict]]:
    """Split the corpus into (cited, not cited) against the summary, keeping its order."""
    haystack = _ascii_lower(_flat(summary))
    tested = [(paper, is_cited(paper, haystack)) for paper in papers]
    return [p for p, ok in tested if ok], [p for p, ok in tested if not ok]


# --------------------------------------------------------------------------- BibTeX

def _title_word(title: str) -> str:
    """First meaningful word of a title, for the BibTeX key."""
    for word in re.findall(r"[a-z0-9]+", _ascii_lower(title)):
        if len(word) > 2 and word not in _STOPWORDS:
            return word
    return "paper"


def bibtex_key(paper: dict, taken: set[str]) -> str:
    """Build a unique citation key: first author, year, first title word."""
    authors = [a for a in paper.get("authors", []) if a.strip()]
    surname = re.sub(r"[^a-z]", "", _ascii_lower(_surname(authors[0]))) if authors else ""
    year = paper.get("year") or ""
    key = f"{surname or 'anon'}{year or 'nd'}{_title_word(paper.get('title', ''))}"
    # Same first author, same year, same first title word: "...b", "...c", ...
    # keeps every key unique inside references.bib.
    base, suffix = key, "b"
    while key in taken:
        key = base + suffix
        suffix = chr(ord(suffix) + 1)
    taken.add(key)
    return key


def bibtex_entries(papers: list[dict]) -> Entries:
    """Pair each paper with its citation key, in corpus order."""
    taken: set[str] = set()
    return [(bibtex_key(paper, taken), paper) for paper in papers]


def _escape(text: str) -> str:
    return "".join(_ESCAPES.get(char, char) for char in _flat(text))


def _bibtex_entry(key: str, paper: dict) -> str:
    # @misc is the form arXiv recommends for a preprint; corpus.json carries no
    # journal, so nothing more specific would be honest.
    fields = [("title", f"{{{_escape(paper.get('title', ''))}}}")]  # inner braces keep the capitals
    authors = [_escape(a) for a in paper.get("authors", []) if a.strip()]
    if authors:
        fields.append(("author", " and ".join(authors)))
    if paper.get("year"):
        fields.append(("year", str(paper["year"])))
    if arxiv_id := paper.get("arxiv_id", ""):
        fields += [
            ("eprint", arxiv_id),
            ("archivePrefix", "arXiv"),
            ("url", f"https://arxiv.org/abs/{arxiv_id}"),
        ]
    width = max(len(name) for name, _ in fields)
    body = ",\n".join(f"  {name:<{width}} = {{{value}}}" for name, value in fields)
    return f"@misc{{{key},\n{body}\n}}"


def render_bibtex(entries: Entries) -> str:
    """Render the whole references.bib file."""
    header = "% Generated from corpus.json by export_review_markdown. Do not edit by hand.\n"
    blocks = [_bibtex_entry(key, paper) for key, paper in entries]
    return header + "\n" + "\n\n".join(blocks) + "\n"


# --------------------------------------------------------------------------- Markdown

def render_references_md(entries: Entries) -> str:
    """Render the "Références" section appended to the summary."""
    lines = [
        "## Références",
        "",
        f"Les mêmes références au format BibTeX : `{BIB_NAME}`.",
        "",
    ]
    for key, paper in entries:
        authors = [_flat(a) for a in paper.get("authors", []) if a.strip()]
        shown = ", ".join(authors[:MAX_LISTED_AUTHORS])
        if len(authors) > MAX_LISTED_AUTHORS:
            shown += " et al."
        line = f"- `{key}` — {shown or 'Auteur inconnu'} ({paper.get('year') or 's.d.'}). "
        line += f"*{_flat(paper.get('title', '')) or 'Titre inconnu'}*."
        if arxiv_id := paper.get("arxiv_id", ""):
            line += f" arXiv:{arxiv_id}, <https://arxiv.org/abs/{arxiv_id}>"
        lines.append(line)
    return "\n".join(lines) + "\n"


def render_review_md(summary: str, entries: Entries) -> str:
    """The summary as written, plus its reference list."""
    return summary.rstrip() + "\n\n" + render_references_md(entries)


# --------------------------------------------------------------------------- main entry point

def _read_required(path: Path, hint: str) -> str:
    if not path.is_file():
        raise FileNotFoundError(f"{path.name} not found: {hint}")
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        raise FileNotFoundError(f"{path.name} is empty: {hint}")
    return text


def export_review(run_dir: Path) -> dict:
    """Write the final review and its bibliography for one run.

    Args:
        run_dir: Folder of the current run, holding `resume.md` and `corpus.json`.

    Returns:
        A report: {"review", "bib": the two paths written, "cited", "uncited":
        arXiv ids, "whole_corpus": True when no citation could be recognized in
        the summary and every approved paper was exported instead}.

    Raises:
        FileNotFoundError: If `resume.md` or `corpus.json` is missing or empty.
        ValueError: If `corpus.json` holds no usable paper, or if `resume.md` cites
        an arXiv id that is not in the approved corpus (nothing is written).
    """
    summary = _read_required(run_dir / "resume.md", "the writer must write the summary first")
    raw_corpus = _read_required(
        run_dir / "corpus.json", "the researcher must get a corpus approved first"
    )

    corpus = json.loads(raw_corpus)
    papers = [p for p in corpus if isinstance(p, dict)] if isinstance(corpus, list) else []
    if not papers:
        raise ValueError("corpus.json holds no paper: nothing to cite")

    unknown = unknown_citations(summary, papers)
    if unknown:
        raise ValueError(
            f"resume.md cites papers that are not in the approved corpus: {unknown}. "
            "Nothing was exported. Ask the writer to remove these citations or replace "
            "them with papers of the corpus, then call export_review_markdown again."
        )

    cited, uncited = split_cited(papers, summary)
    whole_corpus = not cited
    if whole_corpus:
        # Rather than ship an empty bibliography, export everything and say so:
        # the summary may cite in a form this detection does not know.
        logger.warning("No citation recognized in resume.md: exporting the whole corpus")
        cited, uncited = papers, []

    entries = bibtex_entries(cited)
    out_dir = run_dir / OUTPUT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    review_path = out_dir / REVIEW_NAME
    bib_path = out_dir / BIB_NAME
    review_path.write_text(render_review_md(summary, entries), encoding="utf-8")
    bib_path.write_text(render_bibtex(entries), encoding="utf-8")

    return {
        "review": review_path,
        "bib": bib_path,
        "cited": [p.get("arxiv_id", "?") for p in cited],
        "uncited": [p.get("arxiv_id", "?") for p in uncited],
        "whole_corpus": whole_corpus,
    }
