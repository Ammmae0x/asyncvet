"""Collect verifiable GitHub and PyPI metrics for `docs/impact/` using live APIs."""

from __future__ import annotations

import argparse
import json
import subprocess
import urllib.error
import urllib.request
from datetime import UTC, datetime
from typing import Any


def _gh_api_json(endpoint: str) -> Any:
    proc = subprocess.run(
        ["gh", "api", endpoint],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


def _pypi_status(package: str) -> dict[str, Any]:
    url = f"https://pypi.org/pypi/{package}/json"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310
            data = json.loads(resp.read().decode("utf-8"))
            return {
                "published": True,
                "latest_version": data.get("info", {}).get("version"),
                "source_url": url,
            }
    except urllib.error.HTTPError as exc:
        return {
            "published": False,
            "http_status": exc.code,
            "source_url": url,
        }
    except urllib.error.URLError as exc:
        return {
            "published": False,
            "error": str(exc.reason),
            "source_url": url,
        }


def collect(repo: str, package: str) -> dict[str, Any]:
    """Gather factual, uninflated GitHub and PyPI status metrics."""
    repo_data = _gh_api_json(f"repos/{repo}")
    owner_login = repo_data["owner"]["login"]
    user_data = _gh_api_json(f"users/{owner_login}")
    contributors = _gh_api_json(f"repos/{repo}/contributors?per_page=100")
    pulls = _gh_api_json(f"repos/{repo}/pulls?state=closed&per_page=100")
    releases = _gh_api_json(f"repos/{repo}/releases?per_page=50")

    owner_contribs: list[str] = []
    external_humans: list[str] = []
    bots: list[str] = []
    for entry in contributors:
        login = entry.get("login", "")
        ctype = entry.get("type", "")
        if ctype == "Bot" or login.endswith("[bot]"):
            bots.append(login)
        elif login == owner_login:
            owner_contribs.append(login)
        else:
            external_humans.append(login)

    merged_external_prs = 0
    merged_bot_prs = 0
    merged_owner_prs = 0
    for pr in pulls:
        if not pr.get("merged_at"):
            continue
        author = (pr.get("user") or {}).get("login", "")
        atype = (pr.get("user") or {}).get("type", "")
        if atype == "Bot" or author.endswith("[bot]"):
            merged_bot_prs += 1
        elif author == owner_login:
            merged_owner_prs += 1
        else:
            merged_external_prs += 1

    created_at = user_data.get("created_at", "")
    created_dt = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    account_age_days = (datetime.now(UTC) - created_dt).days

    return {
        "collected_at_utc": datetime.now(UTC).isoformat(),
        "repository": {
            "full_name": repo_data["full_name"],
            "license": (repo_data.get("license") or {}).get("spdx_id"),
            "stars": repo_data["stargazers_count"],
            "forks": repo_data["forks_count"],
            "open_issues": repo_data["open_issues_count"],
            "releases_count": len(releases),
            "source_url": f"https://api.github.com/repos/{repo}",
        },
        "owner": {
            "login": owner_login,
            "account_created_at": created_at,
            "account_age_days": account_age_days,
            "meets_two_year_github_age": account_age_days >= 730,
        },
        "contributors": {
            "owner_accounts": owner_contribs,
            "external_human_accounts": external_humans,
            "external_human_count": len(external_humans),
            "bot_accounts": bots,
        },
        "merged_pull_requests": {
            "owner": merged_owner_prs,
            "external_human": merged_external_prs,
            "bots": merged_bot_prs,
        },
        "pypi": _pypi_status(package),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit verifiable OSS metrics for asyncvet.")
    parser.add_argument("--repo", default="Ammmae0x/asyncvet")
    parser.add_argument("--package", default="asyncvet")
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    args = parser.parse_args()

    metrics = collect(args.repo, args.package)
    if args.format == "json":
        print(json.dumps(metrics, indent=2))
    else:
        r = metrics["repository"]
        o = metrics["owner"]
        c = metrics["contributors"]
        p = metrics["merged_pull_requests"]
        py = metrics["pypi"]
        print(f"# Verified Impact Snapshot ({metrics['collected_at_utc']})\n")
        print(f"- **Repo**: `{r['full_name']}` ({r['license']})")
        print(
            f"- **Stars / Forks / Open Issues**: {r['stars']} / {r['forks']} / {r['open_issues']}"
        )
        print(f"- **Releases**: {r['releases_count']}")
        print(
            f"- **Owner Account Age**: {o['account_age_days']} days "
            f"(2-year requirement met: {o['meets_two_year_github_age']})"
        )
        print(f"- **External Human Contributors**: {c['external_human_count']}")
        print(f"- **Bot Accounts Excluded**: {len(c['bot_accounts'])}")
        print(
            f"- **Merged PRs (Owner / External / Bots)**: "
            f"{p['owner']} / {p['external_human']} / {p['bots']}"
        )
        print(f"- **PyPI Published**: {py['published']} ({py['source_url']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
