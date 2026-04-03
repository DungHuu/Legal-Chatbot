"""Agent tools: web search, comparable search, calculator."""

# Lazy imports to avoid circular dependency:
# tools → quality → retrieval → tools
__all__ = [
    "create_web_search_tool",
    "get_web_search_tool",
    "search_comparable_properties",
    "ComparableProperty",
    "legal_web_search",
    "postprocess_citations",
]


def create_web_search_tool():
    from .web_search import create_web_search_tool as _create
    return _create()


def get_web_search_tool():
    from .web_search import get_web_search_tool as _get
    return _get()


def search_comparable_properties(*args, **kwargs):
    from .comparable_search import search_comparable_properties as _search
    return _search(*args, **kwargs)
