"""Tests for everything the robot decides. They need no network: `python3 robot/test_robot.py`."""

import base64
import copy
import http.client
import io
import json
import os
import unittest
from pathlib import Path
from unittest import mock

import catalog
import fetch
import publish
import sources
import trial
import update

ROOT = Path(__file__).resolve().parent.parent
PHP = "https://dl.static-php.dev/v3/php-bin/bulk/php-{0}-{1}-macos-aarch64.tar.gz"
MYSQL = "https://cdn.mysql.com/Downloads/MySQL-8.4/mysql-{0}-{1}-arm64.tar.gz"


def listed():
    """The list these tests work on: a copy that stays as it is. The robot changes the published one
    (`published`) on its own, and a test that names a version of that one fails the day after."""
    return json.loads((ROOT / "robot/test_manifest.json").read_text())


def published():
    return json.loads((ROOT / "manifest.json").read_text())


def updated(package, old, new):
    """The list with one version replaced the way the robot does it."""
    manifest = listed()
    versions = manifest["packages"][package]["versions"]
    index = [v["version"] for v in versions].index(old)
    entry = versions[index]
    entry["version"] = new
    for name, file in catalog.files_of(entry):
        if name not in sources.GITHUB:
            file.update({k: v.replace(old, new) for k, v in file.items() if k in ("url", "dir")}, sha256="a" * 64)
    return manifest


class FakeWeb:
    """Answers from a dict; an address that is missing is a 404, an exception is raised."""

    def __init__(self, pages):
        self.pages = pages

    def text(self, url):
        page = self.pages.get(url)
        if page is None:
            raise fetch.FetchError("404 " + url)
        if isinstance(page, Exception):
            raise page
        return page if isinstance(page, str) else json.dumps(page)

    def json(self, url):
        return json.loads(self.text(url))

    def exists(self, url):
        page = self.pages.get(url)
        if isinstance(page, Exception):
            raise page
        return page is not None


class Versions(unittest.TestCase):
    def test_numbers_are_compared_as_numbers(self):
        self.assertEqual(catalog.newest(["8.4.9", "8.4.28", "8.4.10"]), "8.4.28")
        self.assertIsNone(catalog.newest([]))

    def test_a_line_keeps_the_parts_that_must_not_move(self):
        self.assertTrue(catalog.same_line("php", "8.4.28", "8.4.29"))
        self.assertFalse(catalog.same_line("php", "8.4.28", "8.5.14"))
        # As in the app: every stable nginx and every phpMyAdmin 5 takes the place of the one before.
        self.assertTrue(catalog.same_line("nginx", "1.30.9", "1.32.0"))
        self.assertTrue(catalog.same_line("phpmyadmin", "5.2.3", "5.3.0"))
        self.assertFalse(catalog.same_line("phpmyadmin", "5.2.3", "6.0.0"))
        self.assertTrue(catalog.same_line("composer", "2.11.4", "2.12.0"))
        self.assertFalse(catalog.same_line("node", "24.24.0", "26.15.1"))
        self.assertTrue(catalog.same_line("cacert", "2026-12-03", "2027-02-10"))

    def test_revision_always_grows(self):
        self.assertEqual(catalog.next_revision(2026123101, "20270105"), 2027010501)
        self.assertEqual(catalog.next_revision(2027010501, "20270105"), 2027010502)
        # A clock that is behind must not take the list back.
        self.assertEqual(catalog.next_revision(2027010501, "20261231"), 2027010502)


class Sources(unittest.TestCase):
    def test_php_needs_both_programs_for_this_mac(self):
        names = [
            "php-8.4.29-cli-macos-aarch64.tar.gz",
            "php-8.4.29-fpm-macos-aarch64.tar.gz",
            "php-8.4.30-cli-macos-aarch64.tar.gz",  # fpm is not uploaded yet
            "php-8.4.31-cli-linux-aarch64.tar.gz",
            "php-8.4.31-fpm-linux-aarch64.tar.gz",
            "php-8.5.14-cli-macos-aarch64.tar.gz",
            "php-8.5.14-fpm-macos-aarch64.tar.gz",
        ]
        web = FakeWeb({sources.PHP_INDEX: [{"name": n} for n in names]})
        self.assertEqual(sources.candidates("php", "8.4.28", None, web), ["8.4.29", "8.5.14"])

    def test_only_the_stable_branches_of_nginx(self):
        """Its even minor versions; 1.31 is where the next features are tried out."""
        web = FakeWeb({sources.NGINX_PAGE: "nginx-1.31.11.tar.gz nginx-1.30.10.tar.gz.asc nginx-1.30.10.zip nginx-1.32.0.tar.gz"})
        self.assertEqual(sources.candidates("nginx", "1.30.9", None, web), ["1.30.10", "1.32.0"])

    def test_a_new_node_line_is_offered_once_it_has_long_term_support(self):
        def release(version, lts):
            return {"version": version, "lts": lts, "files": ["osx-arm64-tar"]}
        web = FakeWeb({sources.NODE_INDEX: [release("v27.1.0", False), release("v26.15.1", "Lithium"),
                                            release("v26.3.0", False), release("v24.25.0", "Krypton")]})
        self.assertEqual(sources.supported("node", "24.24.0", web), ["24.25.0", "26.15.1"])
        self.assertIn("27.1.0", sources.candidates("node", "24.24.0", None, web))

    def test_node_only_with_a_mac_build(self):
        web = FakeWeb({sources.NODE_INDEX: [
            {"version": "v24.26.0", "files": ["linux-x64"]},
            {"version": "v24.25.0", "files": ["osx-arm64-tar"]},
        ]})
        self.assertEqual(sources.candidates("node", "24.24.0", None, web), ["24.25.0"])

    def test_mysql_is_found_by_asking_for_the_next_files(self):
        url = MYSQL.format("8.4.13", "macos15")
        web = FakeWeb({MYSQL.format("8.4.15", "macos15"): "", MYSQL.format("8.4.14", "macos15"): ""})
        self.assertEqual(sources.mysql_successor("8.4.13", url, web), ("8.4.15", MYSQL.format("8.4.15", "macos15")))

    def test_mysql_built_for_a_newer_macos(self):
        url = MYSQL.format("8.4.13", "macos15")
        web = FakeWeb({MYSQL.format("8.4.14", "macos26"): ""})
        self.assertEqual(sources.mysql_successor("8.4.13", url, web), ("8.4.14", MYSQL.format("8.4.14", "macos26")))
        self.assertIsNone(sources.mysql_successor("8.4.13", url, FakeWeb({})))

    def test_mysql_for_a_macos_newer_than_the_users_is_not_taken(self):
        web = FakeWeb({MYSQL.format("8.4.14", "macos28"): ""})
        self.assertIsNone(sources.mysql_successor("8.4.13", MYSQL.format("8.4.13", "macos15"), web))

    def test_an_empty_page_is_an_error_and_not_no_news(self):
        """A redesigned page would otherwise look like "nothing new" for ever."""
        for package, page in (("nginx", sources.NGINX_PAGE), ("cacert", sources.CACERT_PAGE)):
            with self.assertRaises(fetch.FetchError):
                sources.candidates(package, "1.30.9", None, FakeWeb({page: "<html></html>"}))

    def test_github_release_skips_previews_and_needs_the_archive(self):
        def release(tag, preview=False, name=None):
            version = tag.split("-")[1]
            return {"tag_name": tag, "prerelease": preview, "draft": False,
                    "assets": [{"name": name or "openssl-%s.tar.gz" % version, "digest": "sha256:" + "a" * 64,
                                "browser_download_url": "https://github.com/x/" + version}]}
        web = FakeWeb({sources.releases_url("openssl"): [
            release("openssl-4.1.1"), release("openssl-3.5.12", preview=True),
            release("openssl-3.5.11", name="notes.txt"), release("openssl-3.5.10"), release("openssl-3.5.9")]})
        found = sources.newest_dependency("openssl", "3.5.8", web)
        self.assertEqual((found.version, found.sha256), ("3.5.10", "a" * 64))


class Checksums(unittest.TestCase):
    def test_every_publisher_format(self):
        digest = "ab" * 32
        for text in (digest + "  file.tgz\n", digest + " *file.tgz\n", "00" * 32 + "  other\n" + digest + "  file.tgz\n"):
            self.assertEqual(fetch.checksum_for(text, "file.tgz"), digest)

    def test_a_missing_or_malformed_checksum_is_an_error(self):
        for text in ("", "<html>not found</html>", "ab" * 32 + "  other.tgz"):
            with self.assertRaises(fetch.FetchError):
                fetch.checksum_for(text, "file.tgz")


class Update(unittest.TestCase):
    """The whole run, with the downloads and the trials replaced."""

    def run_robot(self, manifest, found, broken=()):
        def look(package, entry, web):
            if package in broken:
                raise fetch.FetchError("page changed")
            version = found.get((package, entry["version"]))
            return version and update.Found(version, None)

        def install(package, entry, new, web, manifest):
            result = copy.deepcopy(entry)
            for asset in list(result.get("assets", {}).values()) + list(result.get("build", {}).values()):
                asset["url"] = asset["url"].replace(entry["version"], new.version)
                asset["sha256"] = "c" * 64
            result["version"] = new.version
            return result

        return update.run(manifest, None, today="20270105", look=look, prepare=install,
                          look_ahead=lambda *_: None)

    def test_only_what_changed_is_touched(self):
        before = listed()
        old = before["packages"]["php"]["versions"][1]["version"]
        new = old.rsplit(".", 1)[0] + ".99"
        result = self.run_robot(before, {("php", old): new})
        self.assertEqual(result.changes, ["PHP %s → %s" % (old, new)])
        self.assertEqual(result.failures, [])
        after = result.manifest
        self.assertGreater(after["revision"], before["revision"])
        php = after["packages"]["php"]["versions"]
        self.assertEqual([v["version"] for v in php].count(new), 1)
        self.assertTrue(php[1]["default"], "flags stay where they were")
        self.assertEqual(php[0], before["packages"]["php"]["versions"][0])
        self.assertEqual(after["packages"]["mysql"], before["packages"]["mysql"])
        self.assertEqual(before, listed(), "the input is not modified")

    def test_no_news_keeps_the_revision(self):
        result = self.run_robot(listed(), {})
        self.assertEqual((result.changes, result.manifest), ([], listed()))

    def test_one_broken_source_does_not_stop_the_others(self):
        before = listed()
        old = before["packages"]["composer"]["versions"][0]["version"]
        result = self.run_robot(before, {("composer", old): "2.99.0"}, broken=("nginx",))
        self.assertEqual(len(result.changes), 1)
        self.assertEqual(len(result.failures), 1)
        self.assertIn("Nginx", result.failures[0])
        self.assertEqual(result.manifest["packages"]["nginx"], before["packages"]["nginx"])

    def test_a_version_from_another_line_or_an_older_one_is_never_taken(self):
        entry = {"version": "8.4.28", "assets": {}}
        for offered in (["8.5.14", "8.3.99"], ["8.4.27"], ["8.4.28"]):
            self.assertIsNone(update.choose("php", entry, offered))
        self.assertEqual(update.choose("php", entry, ["8.5.14", "8.4.30", "8.4.29"]), "8.4.30")


def with_new_node(version="26.15.1"):
    """The list with a new Node.js line, the way the robot adds one."""
    manifest = listed()
    versions = manifest["packages"]["node"]["versions"]
    entry = catalog.start_of_line("node", versions[0], version)
    tar = entry["assets"]["tar"]
    tar.update(url=tar["url"].replace(entry["version"], version), sha256="a" * 64)
    entry["version"] = version
    versions.insert(0, entry)
    return manifest


class NewLines(unittest.TestCase):
    """PHP 8.6 or Node.js 26: added next to what is there, never in place of it."""

    def robot(self, offered, today="20270105", broken=()):
        def look(package, entry, web):
            return None

        def look_ahead(package, versions, web):
            if package in broken:
                raise fetch.FetchError("does not start")
            return offered.get(package) and update.Found(offered[package], None)

        def prepare(package, entry, new, web, manifest):
            result = copy.deepcopy(entry)
            for asset in result["assets"].values():
                asset.update(url=asset["url"].replace(entry["version"], new.version), sha256="c" * 64)
            result["version"] = new.version
            return result

        return update.run(listed(), None, today=today, look=look, prepare=prepare, look_ahead=look_ahead)

    def test_a_new_line_is_added_first_and_is_not_the_default(self):
        result = self.robot({"php": "8.6.2", "node": "26.15.1"})
        self.assertEqual(result.changes, ["PHP 8.6.2 (new series)", "Node.js 26.15.1 (new series)"])
        before = listed()["packages"]
        for package, version in (("php", "8.6.2"), ("node", "26.15.1")):
            versions = result.manifest["packages"][package]["versions"]
            self.assertEqual(versions[0]["version"], version)
            self.assertNotIn("default", versions[0])
            self.assertEqual(versions[1:], before[package]["versions"])
        self.assertEqual(result.manifest["packages"]["php"]["versions"][0]["series"], "8.6")
        self.assertTrue(result.manifest["packages"]["node"]["versions"][0]["lts"])

    def test_the_day_after_both_lines_move_on_in_their_places(self):
        before = with_new_node("26.15.1")
        newer = {"26.15.1": "26.16.0", "24.24.0": "24.25.0"}

        def prepare(package, entry, new, web, manifest):
            after = updated("node", "24.24.0", new.version)["packages"]["node"]["versions"][0]
            return dict(entry, version=new.version, assets=after["assets"])

        result = update.run(before, None, today="20270105", prepare=prepare, look_ahead=lambda *_: None,
                            look=lambda _, entry, web: entry["version"] in newer and update.Found(newer[entry["version"]], None))
        self.assertEqual(result.failures, [])
        self.assertEqual(result.changes, ["Node.js 26.15.1 → 26.16.0", "Node.js 24.24.0 → 24.25.0"])
        self.assertEqual([(v["version"], v.get("default")) for v in result.manifest["packages"]["node"]["versions"]],
                         [("26.16.0", None), ("24.25.0", True)])

    def test_choosing_a_new_line(self):
        php = [{"version": v} for v in ("8.5.13", "8.4.28")]
        self.assertEqual(update.choose_line("php", php, ["8.6.1", "8.6.2", "8.5.14", "8.4.29"]), "8.6.2")
        for offered in (["8.5.14"], ["8.3.40", "8.1.99"], []):
            self.assertIsNone(update.choose_line("php", php, offered))

    def test_only_packages_whose_lines_live_side_by_side_or_are_a_choice_get_new_ones(self):
        """MySQL cannot take its databases along, and a new nginx or CA bundle is an update."""
        self.assertEqual(set(catalog.NEW_LINES), {"php", "node", "composer", "phpmyadmin"})

    def test_one_that_cannot_be_added_yet_is_reported_on_mondays_only(self):
        self.assertEqual(self.robot({}, today="20270105", broken=("node",)).failures, [])
        (failure,) = self.robot({}, today="20270104", broken=("node",)).failures
        self.assertIn("Node.js", failure)

    def test_an_added_entry_is_checked_like_every_other(self):
        catalog.check(with_new_node(), listed())
        def older(m): m["packages"]["node"]["versions"][0]["version"] = "22.1.0"
        def same(m): m["packages"]["node"]["versions"][0]["version"] = "24.99.0"
        def default(m): m["packages"]["node"]["versions"][0]["default"] = True
        def elsewhere(m): m["packages"]["node"]["versions"][0]["assets"]["tar"]["url"] = "https://evil.example/node.tar.gz"
        def digest(m): m["packages"]["node"]["versions"][0]["assets"]["tar"]["sha256"] = "x"
        def two(m): m["packages"]["node"]["versions"].insert(0, with_new_node("28.1.0")["packages"]["node"]["versions"][0])
        def last(m): m["packages"]["node"]["versions"].reverse()
        def mysql(m): m["packages"]["mysql"]["versions"].insert(0, dict(m["packages"]["mysql"]["versions"][0], version="9.7.4"))
        def unpacked(m): m["packages"]["node"]["versions"][0]["assets"]["tar"]["stripComponents"] = 8
        for damage in (older, same, default, elsewhere, digest, two, last, mysql, unpacked):
            broken = with_new_node()
            damage(broken)
            with self.assertRaises(ValueError, msg=damage.__name__):
                catalog.check(broken, listed())

    def test_the_series_of_an_added_php_is_its_own(self):
        php = listed()["packages"]["php"]["versions"]
        default = next(v for v in php if v.get("default"))
        self.assertEqual({k: v for k, v in catalog.start_of_line("php", default, "8.6.2").items() if k != "assets"},
                         {"version": default["version"], "series": "8.6"})


class Downloads(unittest.TestCase):
    """A file that is not what its publisher says never reaches the list, nor a trial."""

    URL = "https://nodejs.org/dist/v24.25.0/node-v24.25.0-darwin-arm64.tar.gz"

    def fetch_with(self, published, arrived):
        web = FakeWeb({"https://nodejs.org/dist/v24.25.0/SHASUMS256.txt": published + "  " + self.URL.rsplit("/", 1)[1]})
        web.download = lambda url, target: {"sha256": arrived, "md5": "0" * 32, "size": 5}
        file = {"url": self.URL, "sha256": "0" * 64, "size": 1}
        update.download("node", file, web, Path("/nowhere"))
        return file

    def test_the_list_gets_the_digest_and_size_of_what_arrived(self):
        self.assertEqual(self.fetch_with("a" * 64, "a" * 64), {"url": self.URL, "sha256": "a" * 64, "size": 5})

    def test_another_digest_is_refused(self):
        with self.assertRaises(fetch.FetchError):
            self.fetch_with("a" * 64, "b" * 64)

    def test_plain_http_is_refused(self):
        with self.assertRaises(fetch.FetchError):
            fetch.Web().text("http://nodejs.org/dist/index.json")


class Retries(unittest.TestCase):
    """A connection that breaks is tried again; one that stays broken is a FetchError like any other."""

    def text_from(self, *answers):
        web = fetch.Web()
        with mock.patch.object(web, "_open", side_effect=answers) as opened, mock.patch("fetch.time.sleep"):
            try:
                return web.text("https://nodejs.org/dist/index.json"), opened.call_count
            except fetch.FetchError as e:
                return e, opened.call_count

    def test_an_answer_cut_off_in_the_middle_is_fetched_again(self):
        self.assertEqual(self.text_from(http.client.IncompleteRead(b"[{"), io.BytesIO(b"[]")), ("[]", 2))

    def test_a_connection_that_stays_broken_is_a_fetch_error(self):
        """Anything else would end the whole run, and with it the updates that were found."""
        problem, attempts = self.text_from(*[http.client.IncompleteRead(b"[{")] * fetch.ATTEMPTS)
        self.assertIsInstance(problem, fetch.FetchError)
        self.assertEqual(attempts, fetch.ATTEMPTS)


class ListedFiles(unittest.TestCase):
    """What is already listed has to stay installable."""

    def pages(self):
        """The publishers' side of the current list: every file, with the digest the list has."""
        pages = {}
        for name, package in listed()["packages"].items():
            for entry in package["versions"]:
                for file, data in catalog.files_of(entry):
                    url, base = data["url"], data["url"].rsplit("/", 1)[1]
                    pages[url] = ""
                    page = {"composer": url + ".sha256sum", "node": url.rsplit("/", 1)[0] + "/SHASUMS256.txt"}.get(name, url + ".sha256")
                    if name == "mysql":
                        pages[url + ".md5"] = "%s  %s" % ("c" * 32, base)
                    elif name != "nginx":
                        pages[page] = "%s  %s" % (data["sha256"], base)
        return pages

    def test_a_healthy_list_has_no_problems(self):
        self.assertEqual(update.check_listed(listed(), FakeWeb(self.pages())), [])

    def test_a_removed_file_is_reported(self):
        pages = self.pages()
        gone = listed()["packages"]["mysql"]["versions"][0]["assets"]["tarball"]["url"]
        del pages[gone]
        self.assertEqual(update.check_listed(listed(), FakeWeb(pages)), ["MySQL 8.4.13: %s is gone" % gone])

    def test_a_file_replaced_under_the_same_name_is_reported(self):
        pages = self.pages()
        url = listed()["packages"]["php"]["versions"][0]["assets"]["cli"]["url"]
        pages[url + ".sha256"] = "%s  %s" % ("b" * 64, url.rsplit("/", 1)[1])
        (problem,) = update.check_listed(listed(), FakeWeb(pages))
        self.assertIn("another checksum", problem)


class Handover(unittest.TestCase):
    """What the job that tries the programs hands to the job that may write to the repository."""

    def test_one_update_is_the_subject_of_the_commit(self):
        result = update.Result({"revision": 7}, ["PHP 8.4.28 → 8.4.29"], [])
        self.assertEqual(update.commit_message(result), "PHP 8.4.28 → 8.4.29\n\nRevision 7\n")

    def test_several_updates_are_listed(self):
        result = update.Result({"revision": 7}, ["A 1 → 2", "B 1 → 2"], [])
        self.assertEqual(update.commit_message(result), "2 updates\n\nA 1 → 2\nB 1 → 2\n\nRevision 7\n")

    def test_the_message_is_read_off_the_lists(self):
        new = updated("node", "24.24.0", "24.25.0")
        self.assertEqual(catalog.changes(listed(), new), ["Node.js 24.24.0 → 24.25.0"])

    def test_outputs(self):
        handed = update.outputs(update.Result({"revision": 7}, ["A 1 → 2"], ["B: broken"]))
        self.assertEqual((handed["changed"], handed["failed"], handed["problems"]), ("true", "true", "B: broken"))
        self.assertEqual(base64.b64decode(handed["manifest"]).decode(), '{\n  "revision": 7\n}\n')
        quiet = update.outputs(update.Result({"revision": 7}, [], []))
        self.assertEqual((quiet["changed"], quiet["failed"]), ("false", "false"))

    def test_a_tried_program_does_not_see_the_robots_secrets(self):
        os.environ["GITHUB_TOKEN"] = "secret"
        try:
            self.assertFalse("secret" in trial.output(["/usr/bin/env"]))
        finally:
            del os.environ["GITHUB_TOKEN"]


class Shape(unittest.TestCase):
    def test_the_published_list_is_valid(self):
        catalog.check(published(), published())

    def test_damage_is_refused(self):
        def http(m): m["packages"]["php"]["versions"][0]["assets"]["cli"]["url"] = "http://x/y.tgz"
        def digest(m): m["packages"]["node"]["versions"][0]["assets"]["tar"]["sha256"] = "abc"
        def dropped(m): del m["packages"]["mysql"]
        def fewer(m): m["packages"]["php"]["versions"].pop()
        def series(m): m["packages"]["php"]["versions"][0]["version"] = "9.0.1"
        def elsewhere(m): m["packages"]["node"]["versions"][0]["assets"]["tar"]["url"] = "https://evil.example/node.tar.gz"
        def library(m): m["packages"]["nginx"]["versions"][0]["build"]["zlib"]["url"] = "https://github.com/evil/zlib/releases/download/v1.3.9/zlib-1.3.9.tar.gz"
        def renamed(m): m["packages"]["php"]["name"] = "Evil"
        def extra(m): m["note"] = "x"
        def odd_version(m): m["packages"]["node"]["versions"][0].update(updated("node", "24.24.0", "24.25.0/../x")["packages"]["node"]["versions"][0])
        def unpacked(m):
            m["packages"]["node"] = updated("node", "24.24.0", "24.25.0")["packages"]["node"]
            m["packages"]["node"]["versions"][0]["assets"]["tar"]["stripComponents"] = 0
        def kind(m):
            m["packages"]["composer"] = updated("composer", "2.11.4", "2.11.5")["packages"]["composer"]
            m["packages"]["composer"]["versions"][0]["assets"]["phar"]["kind"] = "zip"
        def mainline(m): m["packages"]["nginx"] = updated("nginx", "1.30.9", "1.31.11")["packages"]["nginx"]
        for damage in (unpacked, kind, mainline, http, digest, dropped, fewer, series, elsewhere, library, renamed, extra, odd_version):
            broken = listed()
            damage(broken)
            with self.assertRaises(ValueError, msg=damage.__name__):
                catalog.check(broken, listed())


    def test_a_new_version_keeps_its_publishers_address(self):
        catalog.check(updated("node", "24.24.0", "24.25.0"), listed())
        moved = updated("mysql", "8.4.13", "8.4.14")
        tarball = moved["packages"]["mysql"]["versions"][0]["assets"]["tarball"]
        tarball["url"] = tarball["url"].replace("macos15", "macos26")
        catalog.check(moved, listed())
        tarball["url"] = tarball["url"].replace("macos26-arm64", "macos26-x86_64")
        with self.assertRaises(ValueError):
            catalog.check(moved, listed())

    def test_nginx_libraries_move_within_their_line(self):
        new = updated("nginx", "1.30.9", "1.30.10")
        zlib = new["packages"]["nginx"]["versions"][0]["build"]["zlib"]
        zlib.update(url="https://github.com/madler/zlib/releases/download/v1.3.9/zlib-1.3.9.tar.gz", dir="zlib-1.3.9")
        catalog.check(new, listed())
        zlib.update(url="https://github.com/madler/zlib/releases/download/v1.4/zlib-1.4.tar.gz", dir="zlib-1.4")
        with self.assertRaises(ValueError):
            catalog.check(new, listed())


class Publishing(unittest.TestCase):
    """The job that may write believes nothing it is handed: it fetches every new file itself."""

    def confirm(self, new, arrived="a" * 64):
        fetched = []
        node = "node-v24.25.0-darwin-arm64.tar.gz"
        web = FakeWeb({"https://nodejs.org/dist/v24.25.0/SHASUMS256.txt": arrived + "  " + node})

        def download(url, target):
            fetched.append(url)
            return {"sha256": arrived, "md5": "0" * 32, "size": 5}

        web.download = download
        return publish.confirm(listed(), new, web, "20270105"), fetched

    def new_node(self):
        new = updated("node", "24.24.0", "24.25.0")
        tar = new["packages"]["node"]["versions"][0]["assets"]["tar"]
        tar["sha256"] = "a" * 64
        if "size" in tar:
            tar["size"] = 5
        return new

    def test_only_the_changed_files_are_fetched_and_the_revision_is_its_own(self):
        new = self.new_node()
        new["revision"] = 9999999999
        confirmed, fetched = self.confirm(new)
        self.assertEqual(fetched, ["https://nodejs.org/dist/v24.25.0/node-v24.25.0-darwin-arm64.tar.gz"])
        self.assertEqual(confirmed["revision"], 2027010501)

    def test_a_digest_that_is_not_the_files_is_refused(self):
        with self.assertRaises(ValueError):
            self.confirm(self.new_node(), arrived="b" * 64)

    def test_a_changed_digest_of_an_old_version_is_refused(self):
        new = listed()
        new["packages"]["node"]["versions"][0]["assets"]["tar"]["sha256"] = "a" * 64
        with self.assertRaises(ValueError):
            self.confirm(new)

    def test_every_file_of_an_added_version_is_fetched(self):
        new = with_new_node("26.15.0")
        node = "node-v26.15.0-darwin-arm64.tar.gz"
        base = "https://nodejs.org/dist/v26.15.0/"
        new["packages"]["node"]["versions"][0]["assets"]["tar"]["size"] = 5
        for arrived, accepted in (("a" * 64, True), ("b" * 64, False)):
            web = FakeWeb({base + "SHASUMS256.txt": arrived + "  " + node,
                           sources.NODE_INDEX: [{"version": "v26.15.0", "lts": "Lithium", "files": ["osx-arm64-tar"]}]})
            web.download = lambda url, target: {"sha256": arrived, "md5": "0" * 32, "size": 5}
            if accepted:
                confirmed = publish.confirm(listed(), new, web, "20270105")
                self.assertEqual(confirmed["packages"]["node"]["versions"][0]["version"], "26.15.0")
            else:
                with self.assertRaises(ValueError):
                    publish.confirm(listed(), new, web, "20270105")

    def test_a_new_line_its_publisher_does_not_support_is_refused(self):
        new = with_new_node("27.1.0")
        new["packages"]["node"]["versions"][0]["assets"]["tar"]["size"] = 5
        web = FakeWeb({"https://nodejs.org/dist/v27.1.0/SHASUMS256.txt": "a" * 64 + "  node-v27.1.0-darwin-arm64.tar.gz",
                       sources.NODE_INDEX: [{"version": "v27.1.0", "lts": False, "files": ["osx-arm64-tar"]},
                                            {"version": "v26.15.0", "lts": "Lithium", "files": ["osx-arm64-tar"]}]})
        web.download = lambda url, target: {"sha256": "a" * 64, "md5": "0" * 32, "size": 5}
        with self.assertRaisesRegex(ValueError, "27.1.0"):
            publish.confirm(listed(), new, web, "20270105")

    def test_nothing_new_is_refused(self):
        with self.assertRaises(ValueError):
            self.confirm(listed())


if __name__ == "__main__":
    unittest.main()
