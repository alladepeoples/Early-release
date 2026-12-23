#!/usr/bin/env bash
# Builds small arm64 ffmpeg and ffprobe programs with MP3 (LAME) support.
set -euo pipefail
ROOT="$PWD"
NDK="${ANDROID_NDK_LATEST_HOME:-$ANDROID_NDK_HOME}"
TC="$NDK/toolchains/llvm/prebuilt/linux-x86_64/bin"
CC="$TC/aarch64-linux-android26-clang"
WORK="$ROOT/.ffbuild"
PREFIX="$WORK/prefix"
OUT="$ROOT/app/src/main/jniLibs/arm64-v8a"
mkdir -p "$WORK" "$OUT"
cd "$WORK"

curl -fL --retry 5 -o lame.tar.gz \
  https://downloads.sourceforge.net/project/lame/lame/3.100/lame-3.100.tar.gz
tar xzf lame.tar.gz
cd lame-3.100
CC="$CC" AR="$TC/llvm-ar" RANLIB="$TC/llvm-ranlib" CFLAGS="-O2 -fPIC" ./configure \
  --host=aarch64-linux-android --prefix="$PREFIX" \
  --disable-shared --enable-static --disable-frontend
make -j"$(nproc)"
make install
cd ..

git clone --depth 1 --branch n7.1 https://github.com/FFmpeg/FFmpeg.git ffmpeg
cd ffmpeg
./configure \
  --target-os=android --arch=aarch64 --enable-cross-compile \
  --cc="$CC" --ar="$TC/llvm-ar" --nm="$TC/llvm-nm" \
  --ranlib="$TC/llvm-ranlib" --strip="$TC/llvm-strip" \
  --enable-libmp3lame --disable-shared --enable-static \
  --disable-doc --disable-debug --disable-ffplay --disable-avdevice --disable-network \
  --extra-cflags="-I$PREFIX/include" --extra-ldflags="-L$PREFIX/lib" --extra-libs="-lm"
make -j"$(nproc)"
# Android only installs executables that are named like libraries
cp ffmpeg "$OUT/libffmpeg.so"
cp ffprobe "$OUT/libffprobe.so"
