"""In-memory состояние поиска и пагинации."""
from typing import Any, Dict

pending_search: Dict[str, Dict[str, Any]] = {}
search_results: Dict[str, Dict[str, Any]] = {}