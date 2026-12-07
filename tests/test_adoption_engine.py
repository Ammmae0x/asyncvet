"""TDD tests for JSON incremental cache, baseline ratchet mode, and --changed-since."""

from __future__ import annotations

import ast
import json
import subprocess
from pathlib import Path

import pytest

from asyncvet.analyzer import analyze_paths
from asyncvet.cli import main
from asyncvet.config import AsyncVetConfig


def test_incremental_json_cache_hits_invalidates_recovers_and_stays_fresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_py = tmp_path / "db.py"
    api_py = tmp_path / "api.py"
    cache_dir = tmp_path / ".custom_cache"

    db_py.write_text("def fetch() -> int:\n    return 1\n", encoding="utf-8")
    api_py.write_text(
        """
import time
from db import fetch

async def endpoint() -> int:
    if False:
        time.sleep(0.01)
    return fetch()
""",
        encoding="utf-8",
    )

    # 1. Cold run populates JSON cache files under cache_dir
    cfg_cached = AsyncVetConfig(cache_dir=str(cache_dir), use_cache=True)
    cold = analyze_paths([tmp_path], config=cfg_cached, root=tmp_path)
    no_cache = analyze_paths([tmp_path], config=AsyncVetConfig(use_cache=False), root=tmp_path)
    assert [(d.rule_id, d.fingerprint, d.location.line) for d in cold.diagnostics] == [
        (d.rule_id, d.fingerprint, d.location.line) for d in no_cache.diagnostics
    ]
    cache_files = list(cache_dir.glob("*.json"))
    assert len(cache_files) == 2

    # 2. Warm run skips ast.parse completely on unchanged files and stays bit-identical
    orig_parse = ast.parse
    parsed_files: list[str] = []

    def spy_parse(
        source: str, filename: str = "<unknown>", *args: object, **kwargs: object
    ) -> ast.AST:
        parsed_files.append(filename)
        return orig_parse(source, filename, *args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(ast, "parse", spy_parse)
    warm = analyze_paths([tmp_path], config=cfg_cached, root=tmp_path)
    assert parsed_files == []
    assert [(d.rule_id, d.fingerprint, d.location.line) for d in warm.diagnostics] == [
        (d.rule_id, d.fingerprint, d.location.line) for d in cold.diagnostics
    ]

    # 3. Editing db.py re-parses ONLY db.py while still catching new AV002 in cached api.py!
    db_py.write_text(
        "import requests\ndef fetch() -> int:\n    return requests.get('https://x.invalid').status_code\n",
        encoding="utf-8",
    )
    parsed_files.clear()
    after_edit = analyze_paths([tmp_path], config=cfg_cached, root=tmp_path)
    assert len(parsed_files) == 1
    assert parsed_files[0].endswith("db.py")
    assert sorted(d.rule_id for d in after_edit.diagnostics) == ["AV001", "AV002"]

    # 4. Config invalidation (extra_offloads changes -> cache misses safely)
    parsed_files.clear()
    analyze_paths(
        [tmp_path],
        config=AsyncVetConfig(
            cache_dir=str(cache_dir), use_cache=True, offload_functions=("custom.offload",)
        ),
        root=tmp_path,
    )
    assert len(parsed_files) == 2

    # 5. Corrupt cache file recovers gracefully to fresh parse without crashing
    for cf in cache_dir.glob("*.json"):
        cf.write_text("{corrupt-json", encoding="utf-8")
    monkeypatch.undo()
    recovered = analyze_paths([tmp_path], config=cfg_cached, root=tmp_path)
    assert sorted(d.rule_id for d in recovered.diagnostics) == ["AV001", "AV002"]


def test_baseline_ratchet_cli_occurrence_distinct_and_suppressed_resolved_counts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    svc = tmp_path / "svc.py"
    svc.write_text(
        """
import time

async def alpha() -> None:
    time.sleep(0.1)

async def beta() -> None:
    time.sleep(0.1)
""",
        encoding="utf-8",
    )
    baseline = tmp_path / ".asyncvet-baseline.json"
    assert main(["check", str(tmp_path), "--generate-baseline", str(baseline)]) == 0
    assert baseline.is_file()
    payload = json.loads(baseline.read_text(encoding="utf-8"))
    assert payload["schema_version"] == "1.0"
    assert len(payload["entries"]) == 2
    assert len({e["fingerprint"] for e in payload["entries"]}) == 2

    # Line shift alone remains suppressed (0 new findings -> exit 0, suppressed=2, resolved=0)
    svc.write_text(
        """
# header comment shifted lines
import time

async def alpha() -> None:
    time.sleep(0.1)

async def beta() -> None:
    time.sleep(0.1)
""",
        encoding="utf-8",
    )
    capsys.readouterr()
    rc = main(["check", str(tmp_path), "--baseline", str(baseline), "--format", "json"])
    assert rc == 0
    out_json = json.loads(capsys.readouterr().out)
    assert out_json["summary"]["total_diagnostics"] == 0
    assert out_json["summary"]["baselined_suppressed"] == 2
    assert out_json["summary"]["baselined_resolved"] == 0

    # Adding a duplicate identical expression inside alpha() AND fixing beta()
    # -> alpha's 2nd occurrence triggers exit 1, suppressed=1, resolved=1!
    svc.write_text(
        """
# header comment shifted lines
import time

async def alpha() -> None:
    time.sleep(0.1)
    time.sleep(0.1)

async def beta() -> None:
    return None
""",
        encoding="utf-8",
    )
    capsys.readouterr()
    rc2 = main(["check", str(tmp_path), "--baseline", str(baseline), "--format", "text"])
    assert rc2 == 1
    out_text = capsys.readouterr().out
    assert "suppressed 1" in out_text.lower()
    assert "1 resolved" in out_text.lower()


def test_changed_since_reverse_call_graph_and_git_ref_safety(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Non-git directory returns clean exit code 2
    assert main(["check", str(tmp_path), "--changed-since", "HEAD"]) == 2

    repo = tmp_path / "repo"
    repo.mkdir()
    db_py = repo / "db.py"
    api_py = repo / "api.py"
    unrelated_py = repo / "unrelated.py"

    db_py.write_text("def query_user() -> int:\n    return 1\n", encoding="utf-8")
    api_py.write_text(
        "from db import query_user\n\nasync def get_profile() -> int:\n    return query_user()\n",
        encoding="utf-8",
    )
    unrelated_py.write_text(
        "import time\n\nasync def background_legacy() -> None:\n    time.sleep(0.5)\n",
        encoding="utf-8",
    )

    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True
    )
    subprocess.run(
        ["git", "config", "user.email", "t@example.invalid"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=repo, check=True, capture_output=True)

    # Modify ONLY db.py to introduce blocking I/O; api.py and unrelated.py are untouched.
    db_py.write_text(
        "import requests\ndef query_user() -> int:\n    return requests.get('https://x.invalid').status_code\n",
        encoding="utf-8",
    )

    monkeypatch.chdir(repo)
    # Flag injection attempt rejected cleanly with exit code 2
    assert main(["check", ".", "--changed-since=--upload-pack=evil"]) == 2
    assert main(["check", ".", "--changed-since=-n"]) == 2

    capsys.readouterr()
    rc = main(["check", ".", "--changed-since", "HEAD", "--format", "json"])
    assert rc == 1
    data = json.loads(capsys.readouterr().out)
    files_flagged = {d["location"]["file"] for d in data["diagnostics"]}
    assert files_flagged == {"api.py"}
    assert "unrelated.py" not in files_flagged
