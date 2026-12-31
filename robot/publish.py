"""`python3 robot/publish.py <manifest.json> <new.json>` puts the new list in place of the current one
and prints the commit message — if the new list holds up.

The new list comes from a job that ran freshly downloaded programs, and any of those could have
tampered with it. So it is checked against the current list, and every file it adds is fetched
again from its publisher and compared. Nothing that is downloaded here is run."""

import copy
import datetime
import json
import sys
import tempfile
from pathlib import Path

import catalog
import sources
import update
from fetch import Web


def confirm(before, after, web, today):
    """`after` with a revision of our own; raises unless every new file is what the list says."""
    catalog.check(after, before)
    if not catalog.changes(before, after):
        raise ValueError("nothing new in this list")
    for name in after["packages"]:
        for was, now in catalog.pairs(before, after, name):
            if was is None:
                current = before["packages"][name]["versions"][0]["version"]
                if now["version"] not in sources.supported(name, current, web):
                    raise ValueError("%s %s: its publisher does not offer it as a new line" % (name, now["version"]))
            listed = dict(catalog.files_of(was)) if was else {}
            for file, new in catalog.files_of(now):
                if new == listed.get(file):
                    continue
                arrived = copy.deepcopy(new)
                with tempfile.TemporaryDirectory() as folder:
                    update.download(name, arrived, web, Path(folder))
                if arrived != new:
                    raise ValueError("%s: the list has another checksum or size" % new["url"])
    return dict(after, revision=catalog.next_revision(before["revision"], today))


def main():
    current, new = Path(sys.argv[1]), Path(sys.argv[2])
    before = json.loads(current.read_text())
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d")
    confirmed = confirm(before, json.loads(new.read_text()), Web(), today)
    current.write_text(update.as_text(confirmed))
    print(update.commit_message(update.Result(confirmed, catalog.changes(before, confirmed), [])), end="")


if __name__ == "__main__":
    main()
