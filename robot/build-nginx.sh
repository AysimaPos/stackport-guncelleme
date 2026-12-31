#!/bin/sh
# Builds nginx the way StackPort does on the user's Mac (static OpenSSL, PCRE2 and zlib, Xcode
# command line tools only) and prints its version. Fails when the result needs more than macOS.
# Usage: build-nginx.sh <empty workdir> <nginx.tgz> <openssl.tgz> <pcre2.tgz> <zlib.tgz>
set -eu
WORK="$1"
export PATH="/usr/bin:/bin:/usr/sbin:/sbin"
export MACOSX_DEPLOYMENT_TARGET="14.0"
export LANG=C
unpack() {
  mkdir "$WORK/$1"
  tar -xzf "$2" -C "$WORK/$1" --strip-components 1
}
unpack nginx "$2"
unpack openssl "$3"
unpack pcre2 "$4"
unpack zlib "$5"
cd "$WORK/nginx"
./configure \
  --prefix="$WORK/prefix" \
  --sbin-path=bin/nginx \
  --conf-path=conf/nginx.conf \
  --with-pcre=../pcre2 --with-pcre-jit \
  --with-zlib=../zlib \
  --with-openssl=../openssl \
  --with-openssl-opt="no-apps no-docs no-tests no-legacy no-module" \
  --with-http_ssl_module --with-http_v2_module --with-http_realip_module \
  --with-http_gzip_static_module --with-http_gunzip_module \
  --with-http_stub_status_module --with-http_sub_module \
  --with-threads --with-cc-opt="-O2"
make -j"$(sysctl -n hw.ncpu)"
make install
"$WORK/prefix/bin/nginx" -v 2>&1
"$WORK/prefix/bin/nginx" -t -p "$WORK/prefix" 2>&1
if otool -L "$WORK/prefix/bin/nginx" | tail -n +2 | grep -v "/usr/lib/libSystem"; then
  echo "nginx is linked against more than libSystem" >&2
  exit 1
fi
