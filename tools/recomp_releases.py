"""Compare the releases in recomps.py and gopher64.py with what their projects offer now.

    python3 tools/recomp_releases.py [KEY...]

It says whether the file that tubeplay knows is still there and still the same, and lists
the releases that came after it, with the numbers that recomps.py needs. It downloads
nothing but GitHub's public lists, without an account. GitHub allows 60 of those an hour.
"""

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).parent.parent))
from tubeplay.games import gopher64, recomps
from tubeplay.games.recomps import Release

NEWEST = 10


def ask(project: str, what: str) -> Any:
    url = f"https://api.github.com/repos/{project}/{what}"
    with urllib.request.urlopen(url, timeout=20) as answer:
        return json.load(answer)


def numbers(asset: dict[str, Any]) -> str:
    """Return an asset as recomps.py describes it."""
    digest = (asset.get("digest") or "no checksum").removeprefix("sha256:")
    return f"{asset['name']}\n        {asset['size']:_}, {digest}"


def compare(release: Release) -> bool:
    """Print what has changed for one release. Return whether anything has."""
    parts = urlsplit(release.url).path.strip("/").split("/")
    owner, name = parts[0], parts[1]
    project = f"{owner}/{name}"
    if len(parts) == 4 and parts[2] == "archive":
        commit = parts[3].removesuffix(".zip")
        latest = ask(project, "commits?per_page=1")[0]
        if latest["sha"] == commit:
            return False
        date = latest["commit"]["committer"]["date"][:10]
        print(f"   {date}  {latest['sha']}  {latest['html_url']}")
        return True
    _, _, _, _, tag, file = parts
    listed = ask(project, f"releases?per_page={NEWEST}")
    ours = next((one for one in listed if one["tag_name"] == tag), None)
    try:
        ours = ours or ask(project, f"releases/tags/{tag}")
    except urllib.error.HTTPError:
        print(f"   GONE: {project} has no release {tag} any more")
        return True
    asset = next((one for one in ours["assets"] if one["name"] == file), None)
    changed = False
    if asset is None:
        print(f"   GONE: the release {tag} has no {file} any more")
        changed = True
    elif (asset["size"], asset.get("digest")) != (release.size, f"sha256:{release.sha256}"):
        print(f"   REPLACED on {asset['updated_at'][:10]}: {numbers(asset)}")
        changed = True
    for one in listed:
        if one["draft"] or one["published_at"] <= ours["published_at"]:
            continue
        changed = True
        kind = ", a preview" if one["prerelease"] else ""
        print(f"   {one['published_at'][:10]}  {one['tag_name']}{kind}  {one['html_url']}")
        for other in one["assets"]:
            if any(word in other["name"].lower() for word in ("linux", "appimage")):
                print(f"      {numbers(other)}")
    return changed


def main() -> int:
    known = {recomp.key: recomp for recomp in (*recomps.RECOMPS, gopher64.PROGRAM)}
    wanted = [known[key] for key in sys.argv[1:]] or known.values()
    done: set[str] = set()
    for recomp in wanted:
        if recomp.release.url in done:
            continue  # Another game of the same program.
        done.add(recomp.release.url)
        print(f"{recomp.family or recomp.key} {recomp.release.version}")
        try:
            if not compare(recomp.release):
                print("   up to date")
        except (OSError, KeyError, ValueError) as error:
            print(f"   could not be compared: {error}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
