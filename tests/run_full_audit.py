"""Run the repository audit from its root: python -m tests.run_full_audit."""
import asyncio
import csv
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports"


def command(args, cwd=ROOT):
    if not shutil.which(args[0]) and not Path(args[0]).exists():
        return {"status": "BLOCKED", "output": f"Executable unavailable: {args[0]}"}
    try:
        run = subprocess.run(args, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=120)
    except subprocess.TimeoutExpired:
        return {"status": "BLOCKED", "output": "120-second audit timeout"}
    return {"status": "PASS" if not run.returncode else "FAIL", "exit_code": run.returncode,
            "output": run.stdout + run.stderr}


async def questions():
    from rag.answering import AnswerService
    data = json.loads((ROOT / "data/raw/ldrp_contacts.json").read_text(encoding="utf-8"))
    cases = []
    for entry in data["branches"] + data["offices"]:
        alias = entry["aliases"][0]
        expected = entry.get("phone") or entry.get("email") or (
            f"ext. {entry['extension']}" if "extension" in entry else entry["name"]
        )
        for template in ("LDRP {0} contact", "What is the {0} contact at LDRP?",
                         "LDRP {0} phone number"):
            cases.append((template.format(alias), expected, "ldrp_contacts.json"))
    cases.extend([
        ("MCA LDRP fees 2025", "99,000", "Official MCA admission FAQ"),
        ("MCA LDRP fees 2026", "1,01,000", "MCA research PDF page 4, provisional"),
        ("How many NCC cadets are in the LDRP Army Wing?", "50 cadets", "Campus activities PDF page 3"),
        ("What is TRIUNFADOR?", "sports festival", "Campus activities PDF page 2"),
        ("Computer Engineering intake at LDRP in 2026", "203", "Institutional research PDF page 3, provisional"),
    ])
    cases.extend((question, None, None) for question in (
        "Tell me about MCA at LDRP", "What are its fees?", "What about admission?",
        "Is hostel available?", "LDRP MBA semester subjects", "LDRP BE exam timetable",
        "LDRP ME eligibility", "LDRP scholarship eligibility", "LDRP current faculty list",
        "Highest package in LDRP history", "LDRP syllabus semester four", "LDRP hostel facilities",
        "LDRP NCC training", "LDRP NSS volunteers", "LDRP technical events",
        "LDRP cultural activities", "When was KSV established?", "LDRP campus facilities",
        "LDRP MCA ની ફી કેટલી છે?", "LDRP में MCA की फीस कितनी है?",
    ))
    service = AnswerService(None, generation_available=False)
    rows = []
    try:
        with patch.object(service, "_search", return_value=None):
            for question, expected, source in cases:
                start = perf_counter()
                try:
                    events = [event async for event in service.events(1, question)]
                    result = events[-1][1]
                    status = ("UNVERIFIED" if expected is None else
                              "PASS" if expected.casefold() in result["answer"].casefold() else "FAIL")
                    rows.append(dict(question=question, status=status, expected=expected, reference=source,
                                     answer=result["answer"], citations=result["sources"],
                                     ms=round((perf_counter() - start) * 1000, 2)))
                except Exception as error:
                    rows.append(dict(question=question, status="ERROR", expected=expected,
                                     reference=source, error=type(error).__name__))
    finally:
        service.close()
    return rows


def api_checks():
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from rag import api, database

    checks, load = [], []
    with TemporaryDirectory(dir=OUT) as tmp:
        engine = create_engine(f"sqlite:///{Path(tmp, 'audit.db').as_posix()}")
        database.Base.metadata.create_all(bind=engine)
        sessions = sessionmaker(bind=engine)

        def db():
            with sessions() as session:
                yield session

        def check(name, response, expected):
            checks.append(dict(name=name, status="PASS" if response.status_code == expected else "FAIL",
                               expected=expected, actual=response.status_code))

        api.app.dependency_overrides[database.get_db] = db
        try:
            with (patch.object(api, "SessionLocal", sessions),
                  patch.dict(os.environ, {"LDRP_KB_ENABLED": "0"}),
                  patch.object(api.AnswerService, "prewarm"),
                  patch("rag.auth.send_password_reset_email", return_value=True),
                  TestClient(api.app, raise_server_exceptions=False) as client):
                check("health", client.get("/health"), 200)
                routes = client.get("/openapi.json").json()["paths"]
                for path, methods in routes.items():
                    if path in ("/", "/health") or path.startswith("/api/auth/") and path != "/api/auth/me":
                        continue
                    path = re.sub(r"\{[^}]+\}", "1", path)
                    for method in methods:
                        check(f"anonymous {method} {path}", client.request(method, path), 401)
                credentials = {"name": "Audit Fixture", "email": "audit@example.net", "password": "AuditPassword123"}
                registered = client.post("/api/auth/register", json=credentials)
                check("register", registered, 201)
                check("duplicate registration", client.post("/api/auth/register", json=credentials), 409)
                if registered.status_code == 201:
                    headers = {"Authorization": "Bearer " + registered.json()["access_token"]}
                    for path, payload, expected in (
                        ("/api/chat", {"question": ""}, 400),
                        ("/api/chat", {"question": "hello"}, 200),
                        ("/api/pdf-chat", {"question": "hello"}, 400),
                    ):
                        check(path + " " + repr(payload), client.post(path, json=payload, headers=headers), expected)
                    check("malformed JSON", client.post("/api/chat", content="{", headers=headers), 422)
                    check("corrupt PDF", client.post("/api/upload-pdf", files={"file": ("fixture.pdf", b"not pdf")}, headers=headers), 422)
                    check("normal user admin access", client.get("/api/admin/knowledge/jobs", headers=headers), 403)
                    check("authenticated identity", client.get("/api/auth/me", headers=headers), 200)
                    challenge = client.get("/api/auth/captcha")
                    check("CAPTCHA endpoint", challenge, 200)
                    if challenge.status_code == 200 and challenge.json().get("question"):
                        data = challenge.json()
                        answer = sum(map(int, re.findall(r"\d+", data["question"])))
                        check("valid login", client.post("/api/auth/login", json={
                            **credentials, "captcha_token": data["captcha_token"], "captcha_answer": str(answer),
                        }), 200)

                def request(_):
                    start = perf_counter()
                    response = client.get("/health")
                    return (perf_counter() - start) * 1000, response.status_code

                for count in (1, 5, 10, 25, 50):
                    start = perf_counter()
                    with ThreadPoolExecutor(max_workers=count) as pool:
                        values = list(pool.map(request, range(count)))
                    durations = sorted(value[0] for value in values)
                    load.append(dict(concurrency=count, avg_ms=sum(durations)/count, median_ms=median(durations),
                                     p95_ms=durations[max(0, (95*count+99)//100-1)],
                                     p99_ms=durations[max(0, (99*count+99)//100-1)],
                                     rps=count/(perf_counter()-start), errors=sum(code != 200 for _, code in values)))
        finally:
            api.app.dependency_overrides.pop(database.get_db, None)
            engine.dispose()
            database.engine.dispose()
    return checks, load, routes


def main():
    OUT.mkdir(exist_ok=True)
    # Import the app in a temporary working directory to isolate module-time SQLite setup.
    with TemporaryDirectory(dir=Path(sys.executable).resolve().parents[1], ignore_cleanup_errors=True) as directory:
        with patch.object(tempfile, "tempdir", directory):
            os.chdir(directory)
            try:
                api, load, routes = api_checks()
            finally:
                os.chdir(ROOT)
    samples = asyncio.run(questions())
    baseline = {
        "unit": command([sys.executable, "-m", "unittest", "discover", "-s", "tests"]),
        "python_dependencies": command([sys.executable, "-m", "pip", "check"]),
        "frontend_lint": command(["node", "node_modules/eslint/bin/eslint.js", "."], ROOT / "frontend"),
        "frontend_build": command(["node", "node_modules/vite/bin/vite.js", "build", "--outDir",
                                   str(ROOT / ".venv/project-run/full-audit-build")], ROOT / "frontend"),
    }
    audit = dict(baseline=baseline, api=api, routes=sorted(routes), information_accuracy=samples,
                 load={"target": "isolated ASGI health endpoint", "results": load})
    (OUT / "full_system_audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    from tests.audit_reports import write_reports
    write_reports(OUT, audit)
    print(Counter(row["status"] for row in samples), Counter(row["status"] for row in api))


if __name__ == "__main__":
    main()
