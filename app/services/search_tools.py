"""Web and image search handlers for ToolExecutor."""

import asyncio
from datetime import datetime
from typing import Any, Dict, List


# How many top SearXNG results get a real fetch-and-extract enrichment pass
# via the (SSRF-hardened) ProxySandbox - each one is a real HTTP request with
# its own timeout, not just a cheap snippet lookup, but they run concurrently
# (see asyncio.gather below) so this costs ~one fetch's wall-clock time
# regardless of N.
WEB_SEARCH_ENRICH_TOP_N = 10
WEB_SEARCH_SOURCE_TEXT_CAP = 2000


class SearchToolsMixin:
    """Uses the executor's search broker, web search service and proxy sandbox."""

    async def _execute_web_search(self, params: Dict[str, Any]) -> Dict:
        """Führt Web-Suche aus"""
        query = params.get("query")
        search_type = params.get("search_type", "instant")
        language = params.get("language", "de")

        if search_type == "web":
            policy = params.get("policy", "general")
            return await self._execute_web_search_general(query, language, policy)

        if search_type == "images":
            return await self._execute_image_search(query, language)

        if search_type == "wikipedia":
            result = await self.web_search.search_wikipedia(query, language)
        else:
            result = await self.web_search.search_instant_answer(query)

        # Formatiere für LLM-Konsum
        return {
            "query": query,
            "type": search_type,
            "summary": self._format_search_result(result),
            "raw": result
        }

    async def _execute_web_search_general(self, query: str, language: str, policy: str = "general") -> Dict:
        """
        General/research-style web search (issue #4 phase 1) - SearXNG via
        SearchBroker for discovery, then real fetch-and-extract enrichment
        of the top few results via the (SSRF-hardened) ProxySandbox, so the
        model gets actual source text with URL/title/retrieval time instead
        of just a short snippet. Degrades gracefully (empty sources list,
        not an exception) if SearXNG is unreachable - the caller/model
        should be able to say "couldn't find anything" rather than the
        whole tool call failing.

        policy="fresh" (issue #4 phase 2) re-sorts by publish date instead
        of SearXNG's relevance order - dated results first, most recent
        first, undated ones pushed to the end rather than dropped (a
        result having no known date doesn't mean it's wrong, just that
        recency can't be claimed for it).
        """
        broker_results = await self.search_broker.search(query, language=language)

        if policy == "fresh":
            broker_results = self._sort_by_freshness(broker_results)

        to_enrich = broker_results[:WEB_SEARCH_ENRICH_TOP_N]

        # fetch_safe() is a synchronous, blocking call (real HTTP request,
        # up to its own 10s timeout) - run each in a thread, concurrently,
        # so this doesn't block the event loop for every other request this
        # worker is serving, and so N sources cost ~one fetch's worth of
        # wall-clock time instead of N times that.
        fetched_pages = await asyncio.gather(
            *[asyncio.to_thread(self.proxy_sandbox.fetch_safe, item["url"]) for item in to_enrich],
            return_exceptions=True
        )

        sources = []
        for item, fetched in zip(to_enrich, fetched_pages):
            if isinstance(fetched, Exception) or fetched.get("error"):
                # Fetch failed for this one source (blocked, timed out,
                # non-HTML, etc.) - fall back to just the search snippet
                # rather than dropping the source entirely.
                text = item.get("snippet", "")
                title = item.get("title", "")
            else:
                text = fetched.get("text_content", "")[:WEB_SEARCH_SOURCE_TEXT_CAP]
                title = item.get("title") or fetched.get("title", "")

            sources.append({
                "url": item["url"],
                "title": title,
                "domain": item.get("domain", ""),
                "published_at": item.get("published_at"),
                "dated": bool(item.get("published_at")),
                "retrieved_at": datetime.utcnow().isoformat(),
                "source_type": "search_result",
                "text": text,
                "search_rank": item.get("rank")
            })

        summary = (
            f"{len(sources)} Quelle(n) gefunden für '{query}'." if sources
            else f"Keine Ergebnisse für '{query}' gefunden (Suche nicht verfügbar oder keine Treffer)."
        )
        undated_count = sum(1 for s in sources if not s["dated"])
        if policy == "fresh" and undated_count:
            summary += (
                f" Hinweis: {undated_count} von {len(sources)} Quelle(n) haben kein bekanntes "
                "Veröffentlichungsdatum - nicht als Beleg für aktuelle Ereignisse werten."
            )

        return {
            "query": query,
            "type": "web",
            "sources": sources,
            "summary": summary
        }

    async def _execute_image_search(self, query: str, language: str) -> Dict:
        """
        Image-category search via the same SearchBroker/SearXNG instance as
        the general web search - see SearchBroker.search_images(). Unlike
        web_search_general, there's no fetch-and-extract enrichment step
        here (nothing to fetch text from), so this is just a direct
        pass-through of the broker's normalized results.
        """
        images = await self.search_broker.search_images(query, language=language)

        summary = (
            f"{len(images)} Bild(er) gefunden für '{query}'. Die Bilder werden dem Nutzer direkt "
            "im Chat angezeigt - fasse sie in deiner Antwort kurz zusammen, ohne die Bild-URLs "
            "selbst als Text/Markdown zu wiederholen."
            if images
            else f"Keine Bilder für '{query}' gefunden (Suche nicht verfügbar oder keine Treffer)."
        )

        return {
            "query": query,
            "type": "images",
            "images": images,
            "summary": summary
        }

    def _sort_by_freshness(self, results: List[Dict]) -> List[Dict]:
        """
        Dated entries first (most recent first), undated entries after in
        their original relative order - never drops undated results, just
        deprioritizes them, since "no known date" isn't the same as "not
        relevant".
        """
        def parse_date(item):
            raw = item.get("published_at")
            if not raw:
                return None
            try:
                return datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except (ValueError, AttributeError):
                return None

        dated = [(parse_date(item), item) for item in results]
        with_date = [d for d in dated if d[0] is not None]
        without_date = [d[1] for d in dated if d[0] is None]
        with_date.sort(key=lambda d: d[0], reverse=True)
        return [d[1] for d in with_date] + without_date
    def _format_search_result(self, result: Dict) -> str:
        """Formatiert Suchergebnis für LLM"""
        parts = []

        if result.get("abstract"):
            parts.append(f"**Zusammenfassung**: {result['abstract']}")

        if result.get("answer"):
            parts.append(f"**Antwort**: {result['answer']}")

        if result.get("definition"):
            parts.append(f"**Definition**: {result['definition']}")

        if not parts:
            parts.append("Keine detaillierten Informationen gefunden.")

        return "\n\n".join(parts)
