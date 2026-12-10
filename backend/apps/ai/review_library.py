"""Look up the advocate's exact library query, preserving the search engine's coverage report."""

from django.db import DatabaseError

from apps.sources.ordinances import notice_snippet, pending_notices
from apps.sources.research import engine


def lookup(query, jurisdiction):
    try:
        found = engine.search(query, jurisdiction=jurisdiction, expansion_mode="thesaurus", limit=5)
        notices = pending_notices(query)
    except (OSError, DatabaseError):
        return [], {
            "query": query,
            "jurisdiction": jurisdiction,
            "total": None,
            "returned": 0,
            "coverage": "",
            "gaps": ["The local library search could not run. Its coverage is unknown."],
        }
    gaps = [f'Unmatched {item["kind"]}: {item["value"]}.' for item in found["unmatched"]]
    gaps.extend(notice_snippet(item) for item in notices)
    if not found["results"] and not gaps:
        gaps.append("The local library returned no matches for this query.")
    return found["results"], {
        "query": query,
        "jurisdiction": jurisdiction,
        "total": found["total"],
        "gaps": gaps,
        "coverage": found["coverage"].get("note", ""),
        "returned": len(found["results"]),
    }
