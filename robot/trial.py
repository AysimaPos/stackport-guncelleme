"""Tries a downloaded version on this Mac. A list entry nobody has run is a guess."""

import socket
import ssl
import subprocess
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent

# What Laravel and phpMyAdmin need, and what the app's own test asks of PHP.
PHP_MODULES = ["pdo_mysql", "mysqli", "intl", "mbstring", "openssl", "curl", "zip", "gd", "redis", "Zend OPcache"]


PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


class TrialError(Exception):
    pass


def output(args, path=PATH, timeout=300):
    """Runs a program to its end; answers what it printed, or raises with its last lines.

    It gets an environment of its own: a program that is only being tried has no business with
    the robot's token, and must not depend on what happens to be installed here."""
    env = {"PATH": path, "HOME": tempfile.gettempdir(), "TMPDIR": tempfile.gettempdir(), "LANG": "C"}
    try:
        done = subprocess.run([str(a) for a in args], env=env, timeout=timeout, text=True, errors="replace",
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise TrialError("%s: %s" % (Path(str(args[0])).name, e))
    if done.returncode != 0:
        tail = "\n".join(done.stdout.splitlines()[-15:])
        raise TrialError("%s exited with %d\n%s" % (Path(str(args[0])).name, done.returncode, tail))
    return done.stdout


def expect(text, wanted):
    if wanted not in text:
        raise TrialError("expected %r in: %s" % (wanted, text.strip()[:300]))


def unpack(archive, target, strip=0):
    target.mkdir(parents=True)
    output(["/usr/bin/tar", "-xzf", archive, "-C", target, "--strip-components", strip])
    return target


def php(files, version, work, php_cli):
    cli = unpack(files["cli"], work / "cli") / "php"
    fpm = unpack(files["fpm"], work / "fpm") / "php-fpm"
    expect(output([cli, "-n", "-v"]), "PHP %s " % version)
    expect(output([fpm, "-n", "-v"]), "PHP %s " % version)
    modules = output([cli, "-n", "-m"])
    for module in PHP_MODULES:
        expect(modules, module)


def nginx(files, version, work, php_cli):
    work.mkdir(parents=True)
    built = output(["/bin/sh", HERE / "build-nginx.sh", work] + [files[n] for n in ("nginx", "openssl", "pcre2", "zlib")],
                   timeout=2400)
    expect(built, "nginx version: nginx/" + version)


def mysql(files, version, work, php_cli):
    base = unpack(files["tarball"], work / "base", strip=1)
    expect(output([base / "bin/mysqld", "--no-defaults", "--version"]), "Ver %s " % version)
    expect(output([base / "bin/mysql", "--no-defaults", "--version"]), "Ver %s " % version)
    output([base / "bin/mysqld", "--no-defaults", "--initialize-insecure", "--basedir=%s" % base,
            "--datadir=%s" % (work / "data")])
    if not (work / "data/mysql.ibd").is_file():
        raise TrialError("mysqld did not create its data directory")


def phpmyadmin(files, version, work, php_cli):
    top = "phpMyAdmin-%s-all-languages/" % version
    with zipfile.ZipFile(files["zip"]) as archive:
        damaged = archive.testzip()
        names = set(archive.namelist())
    if damaged:
        raise TrialError("damaged file in the archive: " + damaged)
    if not {top + "index.php", top + "RELEASE-DATE-" + version} <= names:
        raise TrialError("the archive is not laid out as expected")


def composer(files, version, work, php_cli):
    expect(output([php_cli(), "-n", files["phar"], "--version", "--no-ansi", "--no-interaction"]),
           "Composer version %s " % version)


def node(files, version, work, php_cli):
    base = unpack(files["tar"], work / "base", strip=1)
    expect(output([base / "bin/node", "--version"]), "v" + version)
    # npm is a script that looks for `node` on the PATH.
    output([base / "bin/npm", "--version"], path="%s:%s" % (base / "bin", PATH))


def cacert(files, version, work, php_cli):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=str(files["pem"]))
    if len(context.get_ca_certs()) < 100:
        raise TrialError("only %d certificates in the bundle" % len(context.get_ca_certs()))
    # Composer's own server, which is what PHP mostly uses the bundle for.
    host = "repo.packagist.org"
    with socket.create_connection((host, 443), timeout=30) as raw, context.wrap_socket(raw, server_hostname=host):
        pass


TRIALS = {"php": php, "nginx": nginx, "mysql": mysql, "phpmyadmin": phpmyadmin, "composer": composer, "node": node,
          "cacert": cacert}
