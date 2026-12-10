"""Run after npm run build with CHROME_BIN set to Chromium's executable."""

import json
import os
import subprocess
import tempfile
import threading
from time import perf_counter, sleep
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import uvicorn
from starlette.staticfiles import StaticFiles
from websockets.sync.client import connect

from tests.test_search_providers import ENV, OVERVIEW, SOURCE, app, answering, get_current_user


def wait_for(check, seconds=20):
    deadline = perf_counter() + seconds
    while perf_counter() < deadline:
        try:
            if value := check():
                return value
        except (httpx.HTTPError, OSError):
            pass
        sleep(0.1)
    raise RuntimeError("Timed out waiting for the browser test condition")


def run():
    upstream_requests = []

    def upstream(request):
        upstream_requests.append(request.url.params["q"])
        return httpx.Response(200, json={"ai_overview": OVERVIEW})

    summary = {"id": 1, "title": "Orbit", "created_at": "2026-01-01T00:00:00", "updated_at": "2026-01-01T00:00:00"}
    with patch.dict(os.environ, {**ENV, "LDRP_KB_ENABLED": "0"}), \
         patch("rag.api.create_client", return_value=httpx.AsyncClient(transport=httpx.MockTransport(upstream))), \
         patch("rag.api.configured_providers", return_value=[]), patch.object(answering.AnswerService, "prewarm"), \
         patch("rag.api.save_turn", return_value=summary), patch("rag.api.request_limits.check"), \
         patch.object(answering, "stream_answer", side_effect=AssertionError("Unexpected model call")):
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
            id=123, name="Test User", email="fixture@example.org",
        )
        # The fixture serves the built UI and the production API routes from the same origin.
        app.mount("/", StaticFiles(directory="frontend/dist", html=True))
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
        worker = threading.Thread(target=server.run, daemon=True)
        worker.start()
        try:
            wait_for(lambda: server.started)
            port = server.servers[0].sockets[0].getsockname()[1]
            # Keep Chromium's profile and the fixture credentials local and disposable.
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
                chrome = subprocess.Popen([
                    os.environ["CHROME_BIN"], "--headless", "--disable-gpu", "--no-first-run",
                    "--no-default-browser-check", "--remote-debugging-port=0",
                    f"--user-data-dir={profile}", "about:blank",
                ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    started = perf_counter()
                    browser_check(profile, port)
                    print(f"Mocked browser E2E passed in {(perf_counter() - started) * 1000:.0f} ms")
                finally:
                    chrome.terminate()
                    try:
                        chrome.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        chrome.kill()
        finally:
            server.should_exit = True
            worker.join(timeout=10)
            app.dependency_overrides.pop(get_current_user, None)
    assert upstream_requests == ["How do satellites stay in orbit?"], upstream_requests


def browser_check(profile, backend_port):
    def discover():
        with open(os.path.join(profile, "DevToolsActivePort"), encoding="ascii") as port_file:
            debug_port = int(port_file.readline())
        return httpx.get(f"http://127.0.0.1:{debug_port}/json/list").json()[0]["webSocketDebuggerUrl"]

    target = wait_for(discover)
    with connect(target, max_size=4_000_000, proxy=None) as socket:
        sequence = 0

        def call(method, **params):
            nonlocal sequence
            sequence += 1
            socket.send(json.dumps({"id": sequence, "method": method, "params": params}))
            while True:
                message = json.loads(socket.recv(timeout=8))
                if message.get("id") == sequence:
                    assert "error" not in message, message
                    return message.get("result", {})

        def evaluate(expression):
            result = call("Runtime.evaluate", expression=expression, returnByValue=True)
            assert "exceptionDetails" not in result, result
            return result["result"].get("value")

        call("Page.enable")
        call("Page.addScriptToEvaluateOnNewDocument", source=f"""
            if (location.hostname === '127.0.0.1') {{
              window.qaRequests = [];
              localStorage.setItem('access_token', 'browser-test-fixture');
              const realFetch = window.fetch.bind(window);
              window.fetch = async (url, init) => {{
                const target = typeof url === 'string'
                  ? url.replace('http://127.0.0.1:8000/', 'http://127.0.0.1:{backend_port}/') : url;
                try {{
                  const response = await realFetch(target, init);
                  window.qaRequests.push([String(target), response.status]);
                  return response;
                }} catch (error) {{
                  window.qaRequests.push([String(target), String(error)]);
                  throw error;
                }}
              }};
            }}
        """)
        call("Page.navigate", url=f"http://127.0.0.1:{backend_port}/index.html")
        try:
            wait_for(lambda: evaluate("Boolean(document.querySelector('textarea'))"))
        except RuntimeError as err:
            raise RuntimeError(evaluate("JSON.stringify({location: location.href, text: document.body?.innerText, requests: window.qaRequests})")) from err
        evaluate("document.querySelector('textarea').focus()")
        call("Input.insertText", text="How do satellites stay in orbit?")
        evaluate("document.querySelector('[aria-label=\"Send message\"]').click()")
        wait_for(lambda: evaluate("document.body.innerText.includes('Gravity keeps a satellite in orbit.')"))
        rendered = evaluate("""({
            answer: [...document.querySelectorAll('.answer-markdown')].at(-1)?.innerText,
            citation: document.querySelector('.answer-markdown a')?.href,
            table: Boolean(document.querySelector('.answer-markdown table')),
            label: document.body.innerText.includes('Google AI Overview'),
            fallbackLink: document.body.innerText.includes('Continue searching')
        })""")
        assert rendered["label"] and rendered["table"] and rendered["citation"] == SOURCE, rendered
        assert "Gravity keeps a satellite in orbit." in rendered["answer"] and not rendered["fallbackLink"], rendered


if __name__ == "__main__":
    run()
