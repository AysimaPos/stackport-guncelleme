"""Brings manifest.json up to date: finds newer versions, checks and tries them, writes the list.

Every version is handled on its own. One that cannot be checked stays as it is and is reported,
and the others are still published."""

import argparse
import base64
import copy
import datetime
import json
import os
import secrets
import tempfile
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import catalog
import sources
import trial
from fetch import FetchError, Web

Found = namedtuple("Found", "version url")
Result = namedtuple("Result", "manifest changes failures")


def choose(package, entry, offered):
    """The newest offered version of the entry's own line, if it is newer than the entry."""
    current = entry["version"]
    best = catalog.newest([v for v in offered if catalog.same_line(package, current, v)])
    return best if best and catalog.is_newer(best, current) else None


def choose_line(package, versions, offered):
    """The newest offered version, if its line is newer than every listed one."""
    listed = catalog.newest_entry(versions)["version"]
    best = catalog.newest(offered)
    return best if best and catalog.is_newer(best, listed) and not catalog.same_line(package, listed, best) else None


def look_ahead(package, versions, web):
    version = choose_line(package, versions, sources.supported(package, versions[0]["version"], web))
    return version and Found(version, None)


def look(package, entry, web):
    if package == "mysql":
        found = sources.mysql_successor(entry["version"], entry["assets"]["tarball"]["url"], web)
        return found and Found(*found)
    version = choose(package, entry, sources.candidates(package, entry["version"], None, web))
    return version and Found(version, None)


def download(package, file, web, folder):
    """Fetches one file of an entry, compares it with its publisher's checksum and fills in what
    the list says about it."""
    target = folder / file["url"].rsplit("/", 1)[1]
    published = sources.published_checksum(package, file["url"], web)
    got = web.download(file["url"], target)
    if published and got[published[0]] != published[1]:
        raise FetchError("%s: %s is %s, its publisher says %s" % (file["url"], published[0], got[published[0]], published[1]))
    file["sha256"] = got["sha256"]
    if "size" in file:
        file["size"] = got["size"]
    return target


def nginx_dependencies(entry, web):
    """nginx's libraries move together with nginx: one version always means one recipe."""
    for name in sources.GITHUB:
        source = entry["build"][name]
        newest = sources.newest_dependency(name, source["dir"].rsplit("-", 1)[1], web)
        if newest is None:
            raise FetchError("no release of %s found" % name)
        source.update(url=newest.url, sha256=newest.sha256, dir="%s-%s" % (name, newest.version))


def prepare(package, entry, found, web, manifest):
    """The entry for `found`, downloaded, compared and tried."""
    new = copy.deepcopy(entry)
    old_version, new["version"] = entry["version"], found.version
    for name, file in catalog.files_of(new):
        if package != "nginx" or name == "nginx":
            file["url"] = found.url or file["url"].replace(old_version, found.version)
            if "dir" in file:
                file["dir"] = file["dir"].replace(old_version, found.version)
    if package == "nginx":
        nginx_dependencies(new, web)
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary).resolve()
        files = {}
        for name, file in catalog.files_of(new):
            expected = file["sha256"] if name in sources.GITHUB else None
            files[name] = download("nginx" if name in sources.GITHUB else package, file, web, folder)
            if expected and file["sha256"] != expected:
                raise FetchError("%s: GitHub states another checksum" % file["url"])

        def php_cli():
            """The list's default PHP, to run Composer with."""
            default = next(v for v in manifest["packages"]["php"]["versions"] if v.get("default"))
            cli = default["assets"]["cli"]
            archive = folder / "php-for-composer.tgz"
            if web.download(cli["url"], archive)["sha256"] != cli["sha256"]:
                raise FetchError(cli["url"] + ": not the listed file")
            return trial.unpack(archive, folder / "php-for-composer") / "php"

        trial.TRIALS[package](files, found.version, folder / "trial", php_cli)
    return new


def run(manifest, web, today, look=look, prepare=prepare, look_ahead=look_ahead):
    before, manifest = manifest, copy.deepcopy(manifest)
    failures = []
    for package, data in manifest["packages"].items():
        for index, entry in enumerate(data["versions"]):
            label = "%s %s" % (data["name"], entry["version"])
            try:
                found = look(package, entry, web)
                if not found:
                    print("%s: current" % label, flush=True)
                    continue
                print("%s → %s: checking" % (label, found.version), flush=True)
                data["versions"][index] = prepare(package, entry, found, web, manifest)
            # Whatever goes wrong with one version is that version's problem.
            except Exception as e:  # noqa: BLE001
                failures.append("%s: %s: %s" % (label, type(e).__name__, e))
                print("%s: FAILED: %s" % (label, e), flush=True)
    for package in catalog.NEW_LINES:
        data = manifest["packages"][package]
        try:
            found = look_ahead(package, data["versions"], web)
            if found:
                print("%s %s: checking a new series" % (data["name"], found.version), flush=True)
                template = catalog.start_of_line(package, catalog.newest_entry(data["versions"]), found.version)
                data["versions"].insert(0, prepare(package, template, found, web, manifest))
        except Exception as e:  # noqa: BLE001
            print("%s: no new series: %s" % (data["name"], e), flush=True)
            # Nothing that is listed is affected, and it may take its publisher weeks to be ready:
            # a reminder on Mondays is enough.
            if datetime.datetime.strptime(today, "%Y%m%d").weekday() == 0:
                failures.append("%s, new series: %s: %s" % (data["name"], type(e).__name__, e))
    changes = catalog.changes(before, manifest)
    if changes:
        manifest["revision"] = catalog.next_revision(manifest["revision"], today)
        catalog.check(manifest, before)
    return Result(manifest, changes, failures)


def check_listed(manifest, web):
    """Listed files the app could not install any more: gone (MySQL removes a patch release as soon
    as the next one is out), or replaced by its publisher under the same name."""

    def problem(package, label, name, file):
        try:
            if not web.exists(file["url"]):
                return "%s: %s is gone" % (label, file["url"])
            published = None if name in sources.GITHUB else sources.published_checksum(package, file["url"], web)
            if published and published[0] == "sha256" and published[1] != file["sha256"]:
                return "%s: %s now has another checksum" % (label, file["url"])
        except FetchError as e:
            return "%s: %s" % (label, e)
        return None

    files = [(package, "%s %s" % (data["name"], entry["version"]), name, file)
             for package, data in manifest["packages"].items()
             for entry in data["versions"] for name, file in catalog.files_of(entry)]
    with ThreadPoolExecutor(max_workers=6) as pool:
        return [found for found in pool.map(lambda args: problem(*args), files) if found]


def as_text(manifest):
    return json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"


def commit_message(result):
    changes = "\n".join(result.changes)
    subject = changes if len(result.changes) == 1 else "%d updates\n\n%s" % (len(result.changes), changes)
    return "%s\n\nRevision %d\n" % (subject, result.manifest["revision"])


def outputs(result):
    """What the workflow's other jobs need (`publish.py` checks the list again). The list travels as base64, one line whatever is in it."""
    return {
        "changed": str(bool(result.changes)).lower(),
        "failed": str(bool(result.failures)).lower(),
        "manifest": base64.b64encode(as_text(result.manifest).encode()).decode(),
        "problems": "\n".join(result.failures),
    }


def hand_over(result, path):
    """Appends to the file GitHub Actions reads a step's outputs from."""
    end = "END-" + secrets.token_hex(16)
    with open(path, "a") as out:
        for name, value in outputs(result).items():
            out.write("%s<<%s\n%s\n%s\n" % (name, end, value, end))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manifest", type=Path, default=Path(__file__).resolve().parent.parent / "manifest.json")
    options = parser.parse_args()
    web = Web()
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d")
    result = run(json.loads(options.manifest.read_text()), web, today)
    result.failures.extend(check_listed(result.manifest, web))
    if os.environ.get("GITHUB_OUTPUT"):
        hand_over(result, os.environ["GITHUB_OUTPUT"])
    elif result.changes:
        written = options.manifest.with_suffix(".new")
        written.write_text(as_text(result.manifest))
        written.replace(options.manifest)
    print("\n".join(["", "Updated:"] + (result.changes or ["nothing"]) + ["", "Problems:"] + (result.failures or ["none"])))


if __name__ == "__main__":
    main()
