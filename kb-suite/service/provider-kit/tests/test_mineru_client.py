import asyncio

import httpx
import pytest

from kb_provider_kit.parsing import ParseError, mineru_client


@pytest.mark.parametrize("error", [httpx.ReadError, httpx.RemoteProtocolError])
def test_mineru_only_retries_interrupted_reads_once(error):
    attempts = []

    def respond(request):
        attempts.append(request.method)
        if len(attempts) == 2:
            return httpx.Response(200, json={"status": "done"})
        raise error("connection closed")

    async def verify():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            session = mineru_client._Session(client, "https://mineru.example.org", 90)
            result = await session.call("GET", "/tasks/demo", 10)
            assert result.json()["status"] == "done"
            with pytest.raises(ParseError):
                await session.call("GET", "/tasks/demo/result", 10)
            with pytest.raises(ParseError):
                await session.call("POST", "/tasks", 10)
            assert attempts == ["GET", "GET", "GET", "GET", "POST"]

    asyncio.run(verify())
