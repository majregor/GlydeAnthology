"""Stand-ins for the Wikipedia, Wikidata, Commons and Claude APIs used by `captions`."""

from __future__ import annotations

import json
import re

from anthology.httpclient import HttpClient
from anthology.media.commons import COMMONS_API
from anthology.wikidata import SPARQL_ENDPOINT
from anthology.wikipedia import MEDIAWIKI_API

ARTICLE = (
    "The Fall of Constantinople was the capture of the city by the Ottoman Empire on 29 May 1453. "
    "Sultan Mehmed II led an army of about 80,000 men against roughly 7,000 defenders.\n\n"
    "== Aftermath ==\nThe city became the Ottoman capital.\n\n== References ==\nSomebody, 2009."
)


def words(n: int) -> str:
    return " ".join(["city"] * n) + "."


def answer(summary="The Ottomans took Constantinople in 1453.", caption=None, contested=False) -> str:
    return json.dumps({"summary": summary, "caption": caption or words(150), "contested": contested})


class FakeWikimedia:
    """articles: {title: text}; described: {qid: [urls]}; descriptions: {file: html}."""

    def __init__(self, articles=None, described=None, descriptions=None, revision=111):
        self.articles = {"Fall of Constantinople": ARTICLE} if articles is None else dict(articles)
        self.described = dict(described or {})
        self.descriptions = dict(descriptions or {})
        self.revision = revision
        self.calls = []

    def request_json(self, url, *, params=None, form=None, accept=None):
        args = form or params
        self.calls.append(url)
        if url == SPARQL_ENDPOINT:
            qid = re.search(r"wd:(Q\d+) wdt:P973", args["query"])[1]
            return {"results": {"bindings": [{"url": {"value": u}} for u in self.described.get(qid, [])]}}
        if url == COMMONS_API:
            return {"query": {"pages": [
                {"title": t, "imageinfo": [{"extmetadata": {"ImageDescription": {
                    "value": self.descriptions.get(t, "")}}}]}
                for t in args["titles"].split("|")]}}
        assert url == MEDIAWIKI_API, url
        title = args["titles"]
        if title not in self.articles:
            return {"query": {"pages": [{"title": title, "missing": True}]}}
        return {"query": {"pages": [
            {"title": title, "extract": self.articles[title], "revisions": [{"revid": self.revision}]}]}}


class FakeClaude:
    """An HTTP transport that answers like the Messages API.

    `replies` are used in order and the last one repeats. Each is the answer
    text, or an HTTP status code to fail with.
    """

    def __init__(self, *replies):
        self.replies = list(replies) or [answer()]
        self.requests: list[dict] = []
        self.headers: list[dict] = []

    def transport(self, req, timeout):
        assert req.full_url == "https://api.anthropic.com/v1/messages"
        self.requests.append(json.loads(req.data))
        self.headers.append({k.lower(): v for k, v in req.header_items()})
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, int):
            # An unfriendly server that echoes the key back in its error.
            body = {"type": "error", "error": {"message": f"failed for {self.headers[-1]['x-api-key']}"}}
            return reply, {}, json.dumps(body).encode()
        return 200, {}, json.dumps({
            "type": "message", "role": "assistant", "stop_reason": "end_turn",
            "content": [{"type": "text", "text": reply}],
            "usage": {"input_tokens": 1000, "output_tokens": 200},
        }).encode()

    def http(self, **kw) -> HttpClient:
        options = dict(min_interval=0, max_retries=2, backoff_base=1, sleep=lambda s: None)
        options.update(kw)
        return HttpClient("test", transport=self.transport, **options)
