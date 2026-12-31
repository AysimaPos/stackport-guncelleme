"""The version list itself: which versions belong together, and what a valid list looks like."""

import copy
import re

# How many leading parts of a version stay fixed within a line. A listed version is only ever
# replaced by a newer one of its line. The same lines as in the app (`Package::line`).
LINE_PARTS = {
    "php": 2,
    "mysql": 2,
    "nginx": 1,
    "phpmyadmin": 1,
    "composer": 1,
    "node": 1,
    "cacert": 0,
    # what nginx is built with
    "openssl": 2,
    "pcre2": 1,
    "zlib": 2,
}

# Packages whose new lines (PHP 8.6, Node 26) are added to the list, next to the ones that are
# there. The app offers them and changes nothing by itself. MySQL is not one of them: it cannot take
# its databases along.
NEW_LINES = ("php", "node", "composer", "phpmyadmin")

# What nginx is built with, and the GitHub repositories it comes from.
GITHUB = {"openssl": "openssl/openssl", "pcre2": "PCRE2Project/pcre2", "zlib": "madler/zlib"}


def key(version):
    return [int(part) for part in re.findall(r"\d+", version)]


def newest(versions):
    return max(versions, key=key, default=None)


def is_newer(a, b):
    return key(a) > key(b)


def same_line(name, a, b):
    parts = LINE_PARTS[name]
    return key(a)[:parts] == key(b)[:parts]


def is_stable(name, version):
    """nginx tries new things out on branches with an odd minor version."""
    return name != "nginx" or key(version)[1] % 2 == 0


def next_revision(current, today):
    """`YYYYMMDDNN`. The app takes a list only when this number grew."""
    return max(current + 1, int(today) * 100 + 1)


def files_of(entry):
    """Every download of one version: `(name, {url, sha256, ...})`."""
    return list(entry.get("assets", {}).items()) + list(entry.get("build", {}).items())


def start_of_line(name, template, version):
    """`template` made ready to become `version`, the first of a new line: an extra, not the default."""
    entry = copy.deepcopy(template)
    entry.pop("default", None)
    if "series" in entry:
        entry["series"] = ".".join(version.split(".")[:LINE_PARTS[name]])
    return entry


def newest_entry(versions):
    return max(versions, key=lambda v: key(v["version"]))


def pairs(before, manifest, name):
    """`[(was, now), ...]` for the versions of a package; `was` is None for an added one, and those
    come first."""
    old, new = (m["packages"][name]["versions"] for m in (before, manifest))
    added = max(0, len(new) - len(old))
    return [(None, now) for now in new[:added]] + list(zip(old, new[added:]))


def changes(before, manifest):
    """`["PHP 8.4.28 → 8.4.29", "Node.js 26.15.1 (new series)", ...]`."""
    return ["%s %s (new series)" % (package["name"], now["version"]) if was is None
            else "%s %s → %s" % (package["name"], was["version"], now["version"])
            for name, package in manifest["packages"].items()
            for was, now in pairs(before, manifest, name)
            if was is None or was["version"] != now["version"]]


def is_official(name, was, now, old_version, new_version):
    """Whether file `name` of `new_version` comes from where the file of `old_version` came from."""
    if name in GITHUB:
        old, new = (file["dir"][len(name) + 1:] for file in (was, now))
        tags = ("v" + new, "%s-%s" % (name, new))
        return (re.fullmatch(r"\d+(\.\d+)+", new) and now["dir"] == "%s-%s" % (name, new)
                and same_line(name, old, new) and not is_newer(old, new)
                and now["url"] in ["https://github.com/%s/releases/download/%s/%s-%s.tar.gz" % (GITHUB[name], tag, name, new)
                                   for tag in tags])
    # MySQL names the macOS it was built on; everything else changes by the version alone.
    expected, url = (re.sub(r"-macos\d+-", "-macos-", u) for u in (was["url"].replace(old_version, new_version), now["url"]))
    return url == expected and now.get("dir", "") == was.get("dir", "").replace(old_version, new_version)


def check(manifest, before):
    """Raises ValueError unless `manifest` is `before` with newer versions of the same lines, and at
    most one new line per package that may have one.

    The app validates the list as well and refuses a bad one; this keeps a bad one from being
    published in the first place."""

    def need(condition, message):
        if not condition:
            raise ValueError(message)

    need(manifest.get("version") == before["version"], "schema version changed")
    need(manifest["revision"] >= before["revision"], "revision went back")
    need(set(manifest) == set(before), "the list has other fields")
    need(list(manifest["packages"]) == list(before["packages"]), "the packages changed")
    for name, package in manifest["packages"].items():
        old = before["packages"][name]["versions"]
        new = package["versions"]
        need({k: v for k, v in package.items() if k != "versions"}
             == {k: v for k, v in before["packages"][name].items() if k != "versions"}, name + ": its details changed")
        need(0 <= len(new) - len(old) <= (name in NEW_LINES), "%s: a version was added or dropped" % name)
        need(len({v["version"] for v in new}) == len(new), "%s: a version is listed twice" % name)
        for was, now in pairs(before, manifest, name):
            label = "%s %s" % (name, now["version"])
            need(re.fullmatch(r"\d+([.-]\d+)+", now["version"]), label + ": not a version")
            if was is None:
                was = start_of_line(name, newest_entry(old), now["version"])
                need(not same_line(name, was["version"], now["version"]), label + ": not a new line")
            else:
                need(same_line(name, was["version"], now["version"]), label + ": another line")
            need(not is_newer(was["version"], now["version"]), label + ": older than before")
            need(is_stable(name, now["version"]), label + ": not a stable version")
            need(set(now) == set(was), label + ": other fields")
            need({k: v for k, v in now.items() if k not in ("version", "assets", "build")}
                 == {k: v for k, v in was.items() if k not in ("version", "assets", "build")},
                 label + ": its flags changed")
            need([n for n, _ in files_of(now)] == [n for n, _ in files_of(was)], label + ": its files changed")
            if now["version"] == was["version"]:
                need(now == was, label + ": changed without a new version")
                continue
            for (file, data), (_, old_data) in zip(files_of(now), files_of(was)):
                need(set(data) == set(old_data), label + ": the fields of " + file)
                # `is_official` looks at the address and the folder, the publisher's file at the rest.
                fixed = set(data) - {"url", "sha256", "size", "dir"}
                need(all(data[f] == old_data[f] for f in fixed), label + ": how to unpack " + file)
                need(is_official(file, old_data, data, was["version"], now["version"]), label + ": origin of " + file)
                need(re.fullmatch(r"https://[A-Za-z0-9.-]+/[A-Za-z0-9._/-]+", data["url"]), label + ": address of " + file)
                need(re.fullmatch(r"[0-9a-f]{64}", data["sha256"]), label + ": checksum of " + file)

