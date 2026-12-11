"""End-to-end tests for the `asyncvet` CLI subcommands and exit codes."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from asyncvet import __version__
from asyncvet.cli import main


def test_cli_check_exit_codes_and_output_formats(tmp_path: Path, capsys: object) -> None:
    clean_file = tmp_path / "clean.py"
    clean_file.write_text("async def ok() -> int:\n    return 1\n", encoding="utf-8")
    assert main(["check", str(clean_file)]) == 0

    bad_file = tmp_path / "bad.py"
    bad_file.write_text(
        "import time\nasync def slow() -> None:\n    time.sleep(1)\n", encoding="utf-8"
    )
    assert main(["check", str(bad_file)]) == 1

    sarif_out = tmp_path / "report.sarif"
    rc = main(["check", str(bad_file), "--format", "sarif", "--output", str(sarif_out)])
    assert rc == 1
    sarif_data = json.loads(sarif_out.read_text(encoding="utf-8"))
    assert sarif_data["version"] == "2.1.0"
    assert len(sarif_data["runs"][0]["results"]) == 1


def test_cli_baseline_init_rules_and_explain(tmp_path: Path, capsys: object) -> None:
    target = tmp_path / "svc.py"
    target.write_text(
        "import time\nasync def f() -> None:\n    time.sleep(0.1)\n", encoding="utf-8"
    )
    baseline = tmp_path / "base.json"

    assert main(["baseline", str(tmp_path), "-o", str(baseline)]) == 0
    assert main(["check", str(tmp_path), "--baseline", str(baseline)]) == 0

    cfg_path = tmp_path / "asyncvet.toml"
    assert main(["init", "--output", str(cfg_path)]) == 0
    assert main(["init", "--output", str(cfg_path)]) == 2  # refuses overwrite without --force
    assert main(["init", "--output", str(cfg_path), "--force"]) == 0

    assert main(["rules"]) == 0
    assert main(["explain", "AV002"]) == 0
    assert main(["explain", "AV999"]) == 2
    assert main(["check", str(tmp_path / "nonexistent")]) == 2
    pyproject_version = tomllib.loads(
        (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(encoding="utf-8")
    )["project"]["version"]
    assert __version__ == pyproject_version


def test_cli_doctor_text_json_and_invalid_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "asyncvet.toml").write_text('ignore = ["AV005"]\n', encoding="utf-8")
    monkeypatch.chdir(proj)

    capsys.readouterr()
    assert main(["doctor"]) == 0
    text_out = capsys.readouterr().out
    assert "asyncvet version" in text_out.lower()
    assert "pytest11" in text_out.lower()

    capsys.readouterr()
    assert main(["doctor", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["asyncvet_version"] == __version__
    assert payload["config_valid"] is True
    assert payload["rules"]["total"] == 31
    assert payload["rules"]["enabled"] == 30
    assert isinstance(payload["pytest11_plugin"], dict)
    assert "hints" in payload

    (proj / "asyncvet.toml").write_text("bad_unknown_key = 1\n", encoding="utf-8")
    capsys.readouterr()
    assert main(["doctor", "--json"]) == 1
    bad_payload = json.loads(capsys.readouterr().out)
    assert bad_payload["config_valid"] is False
    assert bad_payload["hints"]


def test_cli_gitlab_statistics_and_explain_enhancements(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from asyncvet.rules import RULES

    src = tmp_path / "app.py"
    src.write_text(
        """
import asyncio
import time

async def worker() -> None:
    time.sleep(0.1)
    time.sleep(0.2)
    asyncio.create_task(asyncio.sleep(0))
""",
        encoding="utf-8",
    )

    # --format gitlab
    capsys.readouterr()
    rc_gl = main(["check", str(src), "--format", "gitlab"])
    assert rc_gl == 1
    gl_data = json.loads(capsys.readouterr().out)
    assert len(gl_data) == 3
    assert {item["check_name"].split()[0] for item in gl_data} == {"AV001", "AV005"}
    assert all(item["location"]["path"] == "app.py" for item in gl_data)

    # --statistics text + json + baseline interaction
    capsys.readouterr()
    assert main(["check", str(src), "--statistics"]) == 1
    stat_txt = capsys.readouterr().out
    assert "AV001" in stat_txt and "AV005" in stat_txt
    assert stat_txt.index("AV001") < stat_txt.index("AV005")

    capsys.readouterr()
    assert main(["check", str(src), "--statistics", "--format", "json"]) == 1
    stat_json = json.loads(capsys.readouterr().out)
    assert [r["rule_id"] for r in stat_json["statistics"]] == ["AV001", "AV005"]
    assert [r["count"] for r in stat_json["statistics"]] == [2, 1]

    baseline_path = tmp_path / "base.json"
    assert main(["baseline", str(src), "-o", str(baseline_path)]) == 0
    capsys.readouterr()
    assert main(["check", str(src), "--baseline", str(baseline_path), "--statistics"]) == 0
    clean_stat = capsys.readouterr().out
    assert "Baseline: suppressed 3 known issue(s), 0 resolved." in clean_stat

    # asyncvet explain case-insensitive, suppression syntax, --json, all rules, unknown rule
    capsys.readouterr()
    assert main(["explain", "av002"]) == 0
    exp_out = capsys.readouterr().out
    assert "AV002" in exp_out
    assert "# asyncvet: ignore[AV002]" in exp_out

    for rule in RULES:
        capsys.readouterr()
        assert main(["explain", rule.id.lower(), "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["id"] == rule.id
        assert payload["suppression"] == f"# asyncvet: ignore[{rule.id}]"
        assert payload["bad_example"] and payload["good_example"]

    capsys.readouterr()
    assert main(["explain", "AV999"]) == 2
    err = capsys.readouterr().err
    assert "AV001" in err and "AV002" in err


@pytest.mark.parametrize(
    "dependency,source,framework,depth,excludes",
    [
        ("FastAPI[standard]>=0.115", "project", "fastapi", 10, []),
        ("Starlette~=0.41", "project", "starlette", 10, []),
        ("Litestar", "project", "litestar", 10, []),
        ("aiohttp>=3.10", "optional", "aiohttp", 10, []),
        (
            "pytest_asyncio; python_version >= '3.11'",
            "group",
            "pytest-asyncio",
            8,
            [".nox", ".tox", "htmlcov"],
        ),
    ],
)
def test_cli_init_detect_framework(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    dependency: str,
    source: str,
    framework: str,
    depth: int,
    excludes: list[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    header, key = {
        "project": ("project", "dependencies"),
        "optional": ("project.optional-dependencies", "web"),
        "group": ("dependency-groups", "test"),
    }[source]
    Path("pyproject.toml").write_text(
        f"[{header}]\n{key} = {json.dumps([dependency])}\n", encoding="utf-8"
    )
    Path("sample.py").write_text("async def sample():\n    return 1\n", encoding="utf-8")
    assert main(["init", "--detect", "--output", ".asyncvet.toml"]) == 0
    assert f"Detected frameworks: {framework}\n" in capsys.readouterr().out
    raw = tomllib.loads(Path(".asyncvet.toml").read_text(encoding="utf-8"))
    assert raw["max-depth"] == depth
    assert raw["extend-exclude"] == excludes
    assert main(["check", "sample.py"]) == 0
    capsys.readouterr()
    assert main(["doctor", "--json"]) == 0
    doctor = json.loads(capsys.readouterr().out)
    assert doctor["config_valid"] is True
    assert doctor["config_file"] == str(Path(".asyncvet.toml").resolve())


@pytest.mark.parametrize(
    "manifest", [None, b"[broken", b"\xff", b'[project]\ndependencies=["fastapi-utils"]']
)
def test_cli_init_detect_falls_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    manifest: bytes | None,
) -> None:
    monkeypatch.chdir(tmp_path)
    if manifest is not None:
        Path("pyproject.toml").write_bytes(manifest)
    assert main(["init", "--output", "plain.toml"]) == 0
    capsys.readouterr()
    assert main(["init", "--detect", "--output", "preset.toml"]) == 0
    assert "Detected frameworks:" not in capsys.readouterr().out
    assert Path("preset.toml").read_bytes() == Path("plain.toml").read_bytes()


def test_cli_init_detect_preserves_opt_in_and_force(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    Path("pyproject.toml").write_text(
        '[project]\ndependencies=["pytest-asyncio", "FastAPI", "fastapi"]\n', encoding="utf-8"
    )
    target = Path("asyncvet.toml")
    assert main(["init"]) == 0
    expected_default = target.read_bytes()
    assert tomllib.loads(expected_default.decode())["max-depth"] == 8
    capsys.readouterr()
    assert main(["init", "--detect"]) == 2
    assert target.read_bytes() == expected_default
    assert "Detected frameworks:" not in capsys.readouterr().out
    assert main(["init", "--detect", "--force"]) == 0
    assert "Detected frameworks: fastapi, pytest-asyncio\n" in capsys.readouterr().out
    result = tomllib.loads(target.read_text(encoding="utf-8"))
    assert result["max-depth"] == 10
    assert result["extend-exclude"] == [".nox", ".tox", "htmlcov"]


def test_cli_format_markdown_and_html(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    app = tmp_path / "web.py"
    app.write_text(
        "import time\nasync def run() -> None:\n    time.sleep(0.1)\n",
        encoding="utf-8",
    )

    capsys.readouterr()
    assert main(["check", "--no-cache", str(app), "--format", "markdown"]) == 1
    md_out = capsys.readouterr().out
    assert "| Files | Functions |" in md_out
    assert "AV001" in md_out

    html_out = tmp_path / "audit.html"
    assert (
        main(["check", "--no-cache", str(app), "--format", "html", "--output", str(html_out)]) == 1
    )
    assert html_out.is_file()
    html_text = html_out.read_text(encoding="utf-8")
    assert html_text.lstrip().startswith("<!DOCTYPE html>")
    assert "AV001" in html_text


def test_cli_compare_subcommand_all_formats_and_regression_gate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app = tmp_path / "svc.py"
    before_json = tmp_path / "before.json"
    after_json = tmp_path / "after.json"

    app.write_text(
        "import time\nasync def f() -> None:\n    time.sleep(0.1)\n",
        encoding="utf-8",
    )
    assert (
        main(["check", "--no-cache", str(app), "--format", "json", "--output", str(before_json)])
        == 1
    )

    # Add a second blocking bug -> 1 persisting + 1 introduced
    app.write_text(
        "import time, requests\n"
        "async def f() -> None:\n"
        "    time.sleep(0.1)\n"
        "    requests.get('https://example.com', timeout=5)\n",
        encoding="utf-8",
    )
    assert (
        main(["check", "--no-cache", str(app), "--format", "json", "--output", str(after_json)])
        == 1
    )

    capsys.readouterr()
    assert main(["compare", str(before_json), str(after_json), "--fail-on-regression"]) == 1
    txt = capsys.readouterr().out
    assert "+1" in txt and "introduced" in txt

    capsys.readouterr()
    assert main(["compare", str(before_json), str(after_json), "--format", "markdown"]) == 0
    md = capsys.readouterr().out
    assert "new async regression" in md.lower()

    capsys.readouterr()
    assert main(["compare", str(before_json), str(after_json), "--format", "json"]) == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["summary"]["introduced"] == 1
    assert parsed["summary"]["persisting"] == 1
    assert parsed["summary"]["resolved"] == 0

    html_out = tmp_path / "diff.html"
    assert (
        main(
            [
                "compare",
                str(before_json),
                str(after_json),
                "--format",
                "html",
                "--output",
                str(html_out),
            ]
        )
        == 0
    )
    assert html_out.is_file()
    assert "<!DOCTYPE html>" in html_out.read_text(encoding="utf-8")

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    assert main(["compare", str(bad_json), str(after_json)]) == 2


def test_cli_jobs_flag_config_and_unsafe_fixes_end_to_end(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import asyncvet
    from asyncvet.indexer import index_paths

    # Verify top-level middleware exports & AV014 registration
    assert hasattr(asyncvet, "AsyncVetASGIMiddleware")
    assert hasattr(asyncvet, "RequestStallReport")
    assert hasattr(asyncvet, "ASGIStats")
    assert asyncvet.get_rule("AV014") is not None
    assert asyncvet.get_rule("AV018") is not None
    assert asyncvet.get_rule("AV019") is not None

    capsys.readouterr()
    assert main(["explain", "AV018", "--json"]) == 0
    av018_info = json.loads(capsys.readouterr().out)
    assert av018_info["id"] == "AV018"

    capsys.readouterr()
    assert main(["explain", "AV019", "--json"]) == 0
    av019_info = json.loads(capsys.readouterr().out)
    assert av019_info["id"] == "AV019"

    # Config key `jobs = "auto"` and CLI `--jobs` validation
    (tmp_path / "asyncvet.toml").write_text('jobs = "auto"\n', encoding="utf-8")
    sample = tmp_path / "sample.py"
    sample.write_text(
        "import requests\n"
        "import httpx\n\n"
        "async def make_gen():\n"
        "    yield 1\n\n"
        "async def work(url: str) -> str:\n"
        "    gen = make_gen()\n"
        "    _ = await anext(gen)\n"
        "    requests.get(url, timeout=5)\n"
        "    client = httpx.AsyncClient()\n"
        "    resp = await client.get(url)\n"
        "    return resp.text\n",
        encoding="utf-8",
    )

    idx = index_paths([sample], root=tmp_path, jobs="auto")
    assert idx.files_scanned == 1
    assert main(["check", "--no-cache", "--jobs", "0", str(sample)]) == 2
    assert main(["check", "--no-cache", "-j", "auto", str(sample)]) == 1

    # Default `asyncvet fix --dry-run --diff` MUST apply SAFE AV019 only, NOT UNSAFE AV001/AV017
    capsys.readouterr()
    assert main(["fix", "--dry-run", "--diff", str(sample)]) == 0
    safe_diff = capsys.readouterr().out
    assert "aclosing(" in safe_diff
    assert "to_thread(" not in safe_diff
    assert "async with httpx.AsyncClient()" not in safe_diff

    # With `--unsafe-fixes`, AV001 to_thread and AV017 async with are also applied
    capsys.readouterr()
    assert main(["fix", "--dry-run", "--diff", "--unsafe-fixes", str(sample)]) == 0
    unsafe_diff = capsys.readouterr().out
    assert "aclosing(" in unsafe_diff
    assert "asyncio.to_thread(" in unsafe_diff
    assert "async with httpx.AsyncClient()" in unsafe_diff

    # Verify `check --fix --unsafe-fixes` mutates file cleanly
    assert main(["check", "--no-cache", "--fix", "--unsafe-fixes", str(sample)]) == 0
    fixed_text = sample.read_text(encoding="utf-8")
    assert "from contextlib import aclosing" in fixed_text
    assert "import asyncio" in fixed_text
    assert "await asyncio.to_thread(requests.get, url, timeout=5)" in fixed_text
    assert "async with httpx.AsyncClient() as client:" in fixed_text
