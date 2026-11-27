import importlib.util
from pathlib import Path

SPEC = importlib.util.spec_from_file_location("demo", Path(__file__).resolve().parent.parent / "scripts" / "demo.py")
demo = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(demo)


def test_hackathon_scenario(server):
    out = demo.run_hackathon(server.client("alice"), server.client("bob"))
    assert out["main"]


def test_resume_scenario(server):
    demo.run_resume(server.client("alice"))
