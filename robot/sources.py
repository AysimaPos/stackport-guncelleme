"""Where each publisher announces its versions."""

import re
from collections import namedtuple

import catalog
from catalog import GITHUB
from fetch import FetchError, checksum_for

PHP_INDEX = "https://dl.static-php.dev/v3/php-bin/bulk/?format=json"
NGINX_PAGE = "https://nginx.org/en/download.html"
NODE_INDEX = "https://nodejs.org/dist/index.json"
COMPOSER_INDEX = "https://getcomposer.org/versions"
PHPMYADMIN_INDEX = "https://www.phpmyadmin.net/home_page/version.json"
CACERT_PAGE = "https://curl.se/docs/caextract.html"

# The macOS versions MySQL may be built for: nothing newer than the Mac the app runs on.
MYSQL_SYSTEMS = ("macos26", "macos27")

Dependency = namedtuple("Dependency", "version url sha256")


def some(versions, where):
    """`versions`, sorted — or an error, because every one of these pages always names some. An
    empty answer means the page changed, and must not pass for "nothing new"."""
    if not versions:
        raise FetchError("no versions found at " + where)
    return sorted(set(versions), key=catalog.key)


def candidates(package, current, url, web):
    """Every version the publisher offers for this Mac, any line."""
    if package == "php":
        names = {str(file.get("name")) for file in web.json(PHP_INDEX)}
        pattern = r"php-(\d+\.\d+\.\d+)-cli-macos-aarch64\.tar\.gz"
        found = [m.group(1) for m in (re.fullmatch(pattern, n) for n in names) if m]
        return some([v for v in found if "php-%s-fpm-macos-aarch64.tar.gz" % v in names], PHP_INDEX)
    if package == "nginx":
        return some([v for v in re.findall(r"nginx-(\d+\.\d+\.\d+)\.tar\.gz", web.text(NGINX_PAGE))
                     if catalog.is_stable(package, v)], NGINX_PAGE)
    if package == "node":
        return node_versions(web, lambda release: True)
    if package == "composer":
        return some([r["version"] for r in web.json(COMPOSER_INDEX)["stable"]
                     if re.fullmatch(r"\d+\.\d+\.\d+", r["version"])], COMPOSER_INDEX)
    if package == "phpmyadmin":
        return some([r["version"] for r in web.json(PHPMYADMIN_INDEX)["releases"]
                     if re.fullmatch(r"\d+\.\d+\.\d+", r["version"])], PHPMYADMIN_INDEX)
    if package == "cacert":
        return some(re.findall(r"cacert-(\d{4}-\d\d-\d\d)\.pem", web.text(CACERT_PAGE)), CACERT_PAGE)
    raise FetchError("no source for " + package)


def node_versions(web, wanted):
    return some([r["version"].lstrip("v") for r in web.json(NODE_INDEX)
                 if re.fullmatch(r"v\d+\.\d+\.\d+", r["version"]) and "osx-arm64-tar" in r["files"] and wanted(r)],
                NODE_INDEX)


def supported(package, current, web):
    """The versions a new line may start with. Node.js names the ones with long-term support; a line
    without it is an experiment that ends after a few months."""
    if package == "node":
        return node_versions(web, lambda release: release.get("lts"))
    return candidates(package, current, None, web)


def mysql_successor(current, url, web):
    """MySQL's download page refuses robots, so the server is asked for the next files by name.

    A release is sometimes skipped, and the macOS version in the name moves on now and then."""
    series, patch = current.rsplit(".", 1)
    built_for = re.search(r"-(macos\d+)-", url).group(1)
    systems = [built_for] + [s for s in MYSQL_SYSTEMS if s != built_for]
    for step in range(5, 0, -1):
        version = "%s.%d" % (series, int(patch) + step)
        for system in systems:
            address = url.replace(current, version).replace(built_for, system)
            if web.exists(address):
                return version, address
    return None


def releases_url(name):
    return "https://api.github.com/repos/%s/releases?per_page=100" % GITHUB[name]


def newest_dependency(name, current, web):
    """The newest release of `current`'s line whose archive and digest are published."""
    found = {}
    for release in web.json(releases_url(name)):
        match = re.fullmatch(r"(?:%s-|v)(\d+(?:\.\d+)+)" % name, release["tag_name"])
        if not match or release["prerelease"] or release["draft"]:
            continue
        version = match.group(1)
        for asset in release["assets"]:
            digest = asset.get("digest") or ""
            if asset["name"] == "%s-%s.tar.gz" % (name, version) and digest.startswith("sha256:"):
                found[version] = Dependency(version, asset["browser_download_url"], digest[len("sha256:"):])
    best = catalog.newest([v for v in found if catalog.same_line(name, current, v) and not catalog.is_newer(current, v)])
    return found[best] if best else None


def published_checksum(package, url, web):
    """`(algorithm, digest)` as the publisher states it; `None` for nginx, which only signs."""
    name = url.rsplit("/", 1)[1]
    if package == "nginx":
        return None
    if package == "node":
        return "sha256", checksum_for(web.text(url.rsplit("/", 1)[0] + "/SHASUMS256.txt"), name)
    if package == "mysql":
        return "md5", checksum_for(web.text(url + ".md5"), name)
    suffix = ".sha256sum" if package == "composer" else ".sha256"
    return "sha256", checksum_for(web.text(url + suffix), name)
