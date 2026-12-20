#!/bin/bash
#
# build.sh - build libhark-whisper.dylib (whisper.cpp + ggml + the Hark shim) and fetch the models.
#
#   ./build.sh lib     clone whisper.cpp at the pinned commit, compile, link the dylib
#   ./build.sh model   download and verify the two speech models (Parakeet 0.7 GB, Whisper 1.6 GB)
#   ./build.sh all     lib + model (default)
#   ./build.sh clean   remove build/ (keeps vendor/ and the models)
#
# Why this script exists: whisper.cpp's own build uses cmake, whose configure step
# compiles and runs probe programs. A Mac with binary allowlisting stops a program that
# was compiled on the machine when it starts, so that step cannot finish there; and Hark
# asks for no build tool beyond the Xcode Command Line Tools. This script does by hand what
#     cmake -DCMAKE_BUILD_TYPE=Release -DGGML_METAL=ON -DGGML_METAL_EMBED_LIBRARY=ON
# would do on an Apple Silicon Mac, with every probe result hardcoded, and it produces
# exactly one dynamic library and no executable. hark.py loads that library with ctypes.
# README.md says the same under "Why it is built this way", for whoever has to decide
# whether this is acceptable on a managed Mac.
#
# This script never executes anything it builds.
#
# Layout (everything lives next to this script):
#   vendor/whisper.cpp/            pinned upstream checkout (shallow clone)
#   build/obj/                     object files
#   build/gen/                     generated files (ggml-version.h, embedded Metal source,
#                                  embedded VAD model)
#   build/libhark-whisper.dylib    the result
#   ../models/                     model files (override with HARK_MODEL_DIR)

set -euo pipefail

# Only Apple's own tools. Never pick up a compiler or git from somewhere else on PATH:
# the build must be the same on every Mac, and on a Mac with binary allowlisting a tool
# from elsewhere may not start at all.
PATH=/usr/bin:/bin:/usr/sbin:/sbin
export PATH

# ----------------------------------------------------------------------------------
# Pins
# ----------------------------------------------------------------------------------

REPO_URL="https://github.com/ggml-org/whisper.cpp"
PIN_TAG="v1.9.6"
PIN_COMMIT="96ec4d9823e9d0211944172da35f9f29134af990"

# The Silero VAD model the shim uses to tell speech from silence. It ships inside the
# pinned checkout (byte-identical to ggml-silero-v6.2.0.bin from
# https://huggingface.co/ggml-org/whisper-vad) and is embedded into the dylib.
VAD_MODEL_REL="models/for-tests-silero-v6.2.0-ggml.bin"
VAD_MODEL_SHA256="2aa269b785eeb53a82983a20501ddf7c1d9c48e33ab63a41391ac6c9f7fb6987"

# Whisper large-v3-turbo, full precision.
MODEL_NAME="ggml-large-v3-turbo.bin"
MODEL_URL="https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/$MODEL_NAME"
MODEL_SIZE=1624555275
MODEL_SHA256="1fc70f774d38eb169993ac391eea357ef47c88757ef72ee5943879b7e8e2bc69"

# Parakeet TDT 0.6b v3, 8-bit: measured to write the same text as the 16-bit file at half the size.
PARAKEET_NAME="ggml-parakeet-tdt-0.6b-v3-q8_0.bin"
PARAKEET_URL="https://huggingface.co/ggml-org/parakeet-GGUF/resolve/35156454d1a39de06863303dd209fd2bed6ee079/$PARAKEET_NAME"
PARAKEET_SIZE=668757119
PARAKEET_SHA256="4d64e9e96c2792186d072fde0034df0ad670cf680a2f53069052ead827fd600e"

# ----------------------------------------------------------------------------------
# Paths
# ----------------------------------------------------------------------------------

HERE="$(cd "$(dirname "$0")" && pwd -P)"
SELF="$HERE/$(basename "$0")"

VENDOR="$HERE/vendor/whisper.cpp"
GGML="$VENDOR/ggml"
BUILD="$HERE/build"
OBJ="$BUILD/obj"
GEN="$BUILD/gen"
DYLIB="$BUILD/libhark-whisper.dylib"
SHIM="$HERE/shim.cpp"
MODEL_DIR="${HARK_MODEL_DIR:-$(dirname "$HERE")/models}"

CC=/usr/bin/clang
CXX=/usr/bin/clang++

info() { printf '[hark-whisper] %s\n' "$*"; }
die()  { printf '[hark-whisper] ERROR: %s\n' "$*" >&2; exit 1; }

# ----------------------------------------------------------------------------------
# Sources, taken from the CMakeLists files of the pinned checkout.
# If you move the pin, re-read those files and update these lists.
# Each entry is "<target>:<path relative to vendor/whisper.cpp>".
# ----------------------------------------------------------------------------------

SOURCES=(
    # ggml/src/CMakeLists.txt: add_library(ggml-base ...)
    ggml-base:ggml/src/ggml.c
    ggml-base:ggml/src/ggml.cpp
    ggml-base:ggml/src/ggml-alloc.c
    ggml-base:ggml/src/ggml-backend.cpp
    ggml-base:ggml/src/ggml-backend-meta.cpp
    ggml-base:ggml/src/ggml-opt.cpp
    ggml-base:ggml/src/ggml-threading.cpp
    ggml-base:ggml/src/ggml-quants.c
    ggml-base:ggml/src/gguf.cpp

    # ggml/src/CMakeLists.txt: add_library(ggml ...)
    ggml:ggml/src/ggml-backend-dl.cpp
    ggml:ggml/src/ggml-backend-reg.cpp

    # ggml/src/ggml-cpu/CMakeLists.txt: GGML_CPU_SOURCES (+ the ARM files).
    # hbm, amx and tiled are listed unconditionally by cmake; they compile to
    # (nearly) nothing on arm64.
    ggml-cpu:ggml/src/ggml-cpu/ggml-cpu.c
    ggml-cpu:ggml/src/ggml-cpu/ggml-cpu.cpp
    ggml-cpu:ggml/src/ggml-cpu/repack.cpp
    ggml-cpu:ggml/src/ggml-cpu/hbm.cpp
    ggml-cpu:ggml/src/ggml-cpu/quants.c
    ggml-cpu:ggml/src/ggml-cpu/traits.cpp
    ggml-cpu:ggml/src/ggml-cpu/amx/amx.cpp
    ggml-cpu:ggml/src/ggml-cpu/amx/mmq.cpp
    ggml-cpu:ggml/src/ggml-cpu/tiled/tiled.cpp
    ggml-cpu:ggml/src/ggml-cpu/tiled/tiled-kernel.cpp
    ggml-cpu:ggml/src/ggml-cpu/binary-ops.cpp
    ggml-cpu:ggml/src/ggml-cpu/unary-ops.cpp
    ggml-cpu:ggml/src/ggml-cpu/vec.cpp
    ggml-cpu:ggml/src/ggml-cpu/ops.cpp
    ggml-cpu:ggml/src/ggml-cpu/arch/arm/quants.c
    ggml-cpu:ggml/src/ggml-cpu/arch/arm/repack.cpp

    # ggml/src/ggml-blas/CMakeLists.txt (GGML_BLAS_VENDOR=Apple -> Accelerate)
    ggml-blas:ggml/src/ggml-blas/ggml-blas.cpp

    # ggml/src/ggml-metal/CMakeLists.txt: ggml_add_backend_library(ggml-metal ...)
    ggml-metal:ggml/src/ggml-metal/ggml-metal.cpp
    ggml-metal:ggml/src/ggml-metal/ggml-metal-device.m
    ggml-metal:ggml/src/ggml-metal/ggml-metal-device.cpp
    ggml-metal:ggml/src/ggml-metal/ggml-metal-common.cpp
    ggml-metal:ggml/src/ggml-metal/ggml-metal-context.m
    ggml-metal:ggml/src/ggml-metal/ggml-metal-fusion.cpp
    ggml-metal:ggml/src/ggml-metal/ggml-metal-ops.cpp
    ggml-metal:ggml/src/ggml-metal/ggml-metal-tuning.cpp

    # src/CMakeLists.txt: add_library(whisper ...)
    whisper:src/whisper.cpp
    whisper:src/aneforge/whisper-aneforge.cpp

    # src/CMakeLists.txt: add_library(parakeet ...), the second speech engine
    parakeet:src/parakeet.cpp
)

# ggml/src/ggml-metal/CMakeLists.txt: METALLIB_KERNEL_SOURCES.
# Every kernel becomes one embedded Metal source, compiled by the Metal framework at
# run time (there is no offline "metal" compiler without Xcode).
METAL_KERNELS=(
    fa_aux fa_f16 fa_f32 fa_q4_0 fa_q4_1 fa_q5_0 fa_q5_1 fa_q8_0 fa_tensor
    fa_vec_f16 fa_vec_f32 fa_vec_q4_0 fa_vec_q4_1 fa_vec_q5_0 fa_vec_q5_1 fa_vec_q8_0
    mul_mv mul_mv_mma mul_mm quantize softmax norm unary binbcast reduce tri ssm wkv
    gated_delta_net solve_tri rope conv upscale argsort pool misc
)

# The only symbols the dylib exports.
EXPORTS=(
    _hark_whisper_init
    _hark_whisper_transcribe
    _hark_whisper_free
    _hark_whisper_system_info
    _hark_parakeet_init
    _hark_parakeet_transcribe
    _hark_parakeet_free
    _hark_warm
)

# ----------------------------------------------------------------------------------
# Compiler flags
# ----------------------------------------------------------------------------------

# cmake Release: -O3 -DNDEBUG. -fPIC because everything ends up in a dylib.
# Hidden visibility + an export list: the dylib exposes the hark_* functions listed
# above and nothing else, so it cannot clash with another ggml in the process.
# -ffile-prefix-map keeps the home directory out of the binary (__FILE__ in asserts).
F_COMMON=(-O3 -DNDEBUG -fPIC -fvisibility=hidden "-ffile-prefix-map=$HERE/=")

# Language standards: ggml/CMakeLists.txt sets C 11 and C++ 17 (gnu dialects, cmake's
# default). The whisper target only asks for cxx_std_11, which cmake satisfies with
# the compiler default; Apple clang 21 defaults to gnu++14.
F_C=(-std=gnu11)
F_CXX_GGML=(-std=gnu++17 -fvisibility-inlines-hidden)
F_CXX_WHISPER=(-std=gnu++14 -fvisibility-inlines-hidden)
F_CXX_SHIM=(-std=gnu++17 -fvisibility-inlines-hidden -Wall -Wextra)

# ggml/src/CMakeLists.txt, directory scope (applies to ggml-base, ggml and all backends):
#   GGML_SCHED_MAX_COPIES=4 (the option's default), _XOPEN_SOURCE=600, and
#   _DARWIN_C_SOURCE on Darwin.
# Not defined, on purpose:
#   GGML_USE_OPENMP         Apple clang ships no OpenMP; ggml uses its own thread pool.
#   HAVE_BUGGY_APPLE_LINKER only for the Xcode 15.0 linker (dyld-1015.7).
#   GGML_SHARED / GGML_BUILD / GGML_BACKEND_SHARED / WHISPER_SHARED
#                           this is the static configuration linked into one dylib.
F_GGML_DIR=(-DGGML_SCHED_MAX_COPIES=4 -D_XOPEN_SOURCE=600 -D_DARWIN_C_SOURCE)

# ggml/src/ggml-cpu/CMakeLists.txt, ARM branch with GGML_NATIVE=ON.
# cmake compiles and *runs* probes for dotprod, i8mm, sve and sme and then builds
# with -mcpu=native+dotprod+i8mm+nosve+sme on an M4/M5. This script runs nothing it
# builds, and the probes are not needed: Apple clang's -mcpu=native already reports exactly
# that set on Apple Silicon (dotprod, i8mm, sme where the chip has them; never sve).
# -mfp16-format=ieee is a GCC-only flag that cmake drops for clang.
# Consequence of -mcpu=native: the dylib is tuned for the CPU it was built on. Run this
# script again when moving to a different Mac instead of copying the dylib.
F_CPU_ARCH=(-mcpu=native)

# Preprocessor definitions per cmake target.
D_GGML=(-DGGML_USE_CPU -DGGML_USE_BLAS -DGGML_USE_METAL)
D_CPU=(-DGGML_USE_ACCELERATE -DACCELERATE_NEW_LAPACK -DACCELERATE_LAPACK_ILP64 -DGGML_USE_CPU_REPACK)
D_BLAS=(-DACCELERATE_NEW_LAPACK -DACCELERATE_LAPACK_ILP64 -DGGML_BLAS_USE_ACCELERATE)
D_METAL=(-DGGML_METAL_EMBED_LIBRARY)

# Frameworks: Accelerate (ggml-cpu, ggml-blas) and Foundation/Metal/MetalKit
# (ggml-metal), as in the cmake files, plus CoreFoundation for the shim.
# -dead_strip_dylibs drops the ones no code references (MetalKit, as of this pin).
LINK_FRAMEWORKS=(-framework Accelerate -framework Foundation -framework Metal -framework MetalKit
                 -framework CoreFoundation)

# ----------------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------------

sha256_of() { shasum -a 256 "$1" | awk '{print $1}'; }
size_of()   { stat -f %z "$1"; }

# vendor-relative source path -> object file
obj_for() { printf '%s/%s.o' "$OBJ" "$(printf '%s' "$1" | sed 's|/|__|g')"; }

# Read "set(<NAME> <value>)" from a CMakeLists file.
cmake_var() {
    local value
    value="$(sed -n "s/^set($2 \\([^) ]*\\)).*/\\1/p" "$1" | head -n 1)"
    [ -n "$value" ] || die "could not read $2 from $1"
    printf '%s' "$value"
}

# ----------------------------------------------------------------------------------
# fetch: shallow clone of the pinned tag; refuse anything but the pinned commit
# ----------------------------------------------------------------------------------

fetch_vendor() {
    if [ -e "$VENDOR" ] && [ ! -d "$VENDOR/.git" ]; then
        die "$VENDOR exists but is not a git checkout. Remove it and re-run."
    fi

    if [ ! -d "$VENDOR/.git" ]; then
        info "fetch: cloning whisper.cpp $PIN_TAG (shallow)"
        local tmp="$VENDOR.tmp.$$"
        rm -rf "$tmp"
        mkdir -p "$(dirname "$VENDOR")"
        # git's stderr is shown only on failure: on success it holds nothing but a
        # harmless "is not a commit" warning (v1.9.6 is an annotated tag).
        if ! git -c advice.detachedHead=false clone --quiet --depth 1 --branch "$PIN_TAG" \
                "$REPO_URL" "$tmp" 2> "$tmp.log"; then
            cat "$tmp.log" >&2
            rm -rf "$tmp" "$tmp.log"
            die "git clone of $REPO_URL failed"
        fi
        rm -f "$tmp.log"
        local cloned
        cloned="$(git -C "$tmp" rev-parse HEAD)"
        if [ "$cloned" != "$PIN_COMMIT" ]; then
            rm -rf "$tmp"
            die "tag $PIN_TAG resolved to $cloned, expected $PIN_COMMIT. Refusing to build."
        fi
        mv "$tmp" "$VENDOR"
    fi

    local head
    head="$(git -C "$VENDOR" rev-parse HEAD)"
    [ "$head" = "$PIN_COMMIT" ] || die "vendor/whisper.cpp is at $head, expected $PIN_COMMIT ($PIN_TAG). Refusing to build. Remove $VENDOR and re-run."
    info "fetch: whisper.cpp $PIN_TAG @ $PIN_COMMIT"
}

# ----------------------------------------------------------------------------------
# generated files
# ----------------------------------------------------------------------------------

# ggml/src/ggml-version.h.in -> ggml-version.h (cmake: configure_file)
gen_ggml_version() {
    local out="$GEN/ggml-version.h"
    [ -f "$out" ] && return 0
    local v
    v="$(cmake_var "$GGML/CMakeLists.txt" GGML_VERSION_MAJOR).$(cmake_var "$GGML/CMakeLists.txt" GGML_VERSION_MINOR).$(cmake_var "$GGML/CMakeLists.txt" GGML_VERSION_PATCH)"
    sed -e "s/@GGML_VERSION@/$v/" -e "s/@GGML_BUILD_COMMIT@/$GGML_BUILD_COMMIT/" \
        "$GGML/src/ggml-version.h.in" > "$out.tmp"
    mv "$out.tmp" "$out"
    info "gen: ggml-version.h (ggml $v, commit $GGML_BUILD_COMMIT)"
}

# ggml/src/ggml-metal/CMakeLists.txt, GGML_METAL_EMBED_LIBRARY branch.
# For every kernel: prepend the headers it includes, strip the local #includes,
# inline ggml-common.h and ggml-metal-impl.h (same sed steps as cmake), then wrap
# the result in an assembler file that .incbin's it between two global symbols.
# cmake writes one .s per kernel; one .s with all of them is equivalent.
gen_metal_embed() {
    local asm="$GEN/ggml-metal-embed.s"
    [ -f "$asm" ] && return 0

    local metal="$GGML/src/ggml-metal"
    local kernels="$metal/kernels"
    mkdir -p "$GEN/metal"
    : > "$asm.tmp"

    local kind src embed sym
    for kind in "${METAL_KERNELS[@]}"; do
        src="$kernels/$kind.metal"
        embed="$GEN/metal/ggml-metal-embed-$kind.metal"
        [ -f "$src" ] || die "missing Metal kernel source: $src"

        # Step 1: shared headers this kernel actually includes + the kernel itself
        local parts=("$kernels/common.h")
        if grep -q '#include "dequantize\.h"'       "$src"; then parts+=("$kernels/dequantize.h");        fi
        if grep -q '#include "quantize\.h"'         "$src"; then parts+=("$kernels/quantize.h");          fi
        if grep -q '#include "fa_common\.metal"'    "$src"; then parts+=("$kernels/fa_common.metal");     fi
        if grep -q '#include "fa_vec_common\.metal"' "$src"; then parts+=("$kernels/fa_vec_common.metal"); fi
        cat "${parts[@]}" "$src" > "$embed.tmp1"

        # Step 2: remove the local #includes and #pragma once
        sed -e '/#include "common.h"/d' \
            -e '/#include "dequantize.h"/d' \
            -e '/#include "quantize.h"/d' \
            -e '/#include "fa_common.metal"/d' \
            -e '/#include "fa_vec_common.metal"/d' \
            -e '/#pragma once/d' < "$embed.tmp1" > "$embed.tmp2"

        # Step 3: inline ggml-common.h at the __embed_ggml-common.h__ marker
        sed -e "/__embed_ggml-common.h__/r $metal/../ggml-common.h" \
            -e '/__embed_ggml-common.h__/d' < "$embed.tmp2" > "$embed.tmp3"

        # Step 4: inline ggml-metal-impl.h
        sed -e "/#include \"ggml-metal-impl.h\"/r $metal/ggml-metal-impl.h" \
            -e '/#include "ggml-metal-impl.h"/d' < "$embed.tmp3" > "$embed"

        rm -f "$embed.tmp1" "$embed.tmp2" "$embed.tmp3"

        # Step 5: assembler chunk; symbol names must be C identifiers
        sym="$(printf '%s' "$kind" | tr '-' '_')"
        {
            printf '.section __DATA,__ggml_metallib\n'
            printf '.globl _ggml_metallib_%s_start\n' "$sym"
            printf '_ggml_metallib_%s_start:\n' "$sym"
            printf '.incbin "%s"\n' "$embed"
            printf '.globl _ggml_metallib_%s_end\n' "$sym"
            printf '_ggml_metallib_%s_end:\n' "$sym"
        } >> "$asm.tmp"
    done

    mv "$asm.tmp" "$asm"
    info "gen: embedded ${#METAL_KERNELS[@]} Metal kernel sources"
}

# The VAD model goes into the dylib as read-only data between two symbols that
# shim.cpp declares (hark_vad_model_start / hark_vad_model_end).
gen_vad_embed() {
    local asm="$GEN/hark-vad-embed.s"
    [ -f "$asm" ] && return 0

    local model="$VENDOR/$VAD_MODEL_REL"
    [ -f "$model" ] || die "missing VAD model in the checkout: $model"
    [ "$(sha256_of "$model")" = "$VAD_MODEL_SHA256" ] || die "sha256 mismatch for $model"
    {
        printf '.section __TEXT,__const\n'
        printf '.p2align 4\n'
        printf '.globl _hark_vad_model_start\n'
        printf '_hark_vad_model_start:\n'
        printf '.incbin "%s"\n' "$model"
        printf '.globl _hark_vad_model_end\n'
        printf '_hark_vad_model_end:\n'
        printf '.byte 0\n'
    } > "$asm.tmp"
    mv "$asm.tmp" "$asm"
    info "gen: embedded Silero VAD model ($(size_of "$model") bytes)"
}

# ----------------------------------------------------------------------------------
# compile: one translation unit. Called in parallel through "xargs ... $0 __cc".
#   $1 = "<target>:<source>"   (source relative to vendor/whisper.cpp, or absolute)
# ----------------------------------------------------------------------------------

compile_one() {
    local target="${1%%:*}" rel="${1#*:}"
    local src obj
    case "$rel" in
        /*) src="$rel"; obj="$OBJ/$(basename "$rel").o" ;;
        *)  src="$VENDOR/$rel"; obj="$(obj_for "$rel")" ;;
    esac
    [ -f "$src" ] || die "missing source: $src"

    # up to date? (flag changes are handled by the build signature, see cmd_lib)
    if [ -f "$obj" ] && [ "$obj" -nt "$src" ]; then
        return 0
    fi

    # include paths and definitions per cmake target
    local flags=()
    case "$target" in
        ggml-base)
            # PRIVATE . ${CMAKE_CURRENT_BINARY_DIR} (ggml-version.h); PUBLIC ../include
            flags=("${F_GGML_DIR[@]}" "-I$GGML/src" "-I$GEN" "-I$GGML/include") ;;
        ggml)
            # PUBLIC GGML_USE_<backend> for every enabled backend
            flags=("${F_GGML_DIR[@]}" "${D_GGML[@]}" "-I$GGML/include") ;;
        ggml-cpu)
            # PRIVATE .. (from ggml_add_backend_library, relative to ggml/src), . and ggml-cpu
            flags=("${F_GGML_DIR[@]}" "${D_CPU[@]}" "${F_CPU_ARCH[@]}" \
                   "-I$GGML" "-I$GGML/src" "-I$GGML/src/ggml-cpu" "-I$GGML/include") ;;
        ggml-blas)
            flags=("${F_GGML_DIR[@]}" "${D_BLAS[@]}" "-I$GGML/src" "-I$GGML/include") ;;
        ggml-metal)
            flags=("${F_GGML_DIR[@]}" "${D_METAL[@]}" "-I$GGML/src" "-I$GGML/include") ;;
        whisper)
            # PUBLIC . ../include, + ggml's public include dir and GGML_USE_* definitions.
            # WHISPER_VERSION: the non-dev string, i.e. cmake -DWHISPER_BUILD_IS_DEV=OFF,
            # which is what upstream prescribes for a build from a release tag.
            flags=("${D_GGML[@]}" "-DWHISPER_VERSION=\"$WHISPER_VERSION\"" \
                   "-I$VENDOR/src" "-I$VENDOR/include" "-I$GGML/include") ;;
        parakeet)
            # Same include dirs and GGML_USE_* definitions as whisper (PUBLIC . ../include,
            # links ggml). CMakeLists.txt sets PARAKEET_VERSION to WHISPER_VERSION.
            flags=("${D_GGML[@]}" "-DPARAKEET_VERSION=\"$WHISPER_VERSION\"" \
                   "-I$VENDOR/src" "-I$VENDOR/include" "-I$GGML/include") ;;
        shim)
            flags=("-I$VENDOR/include" "-I$GGML/include") ;;
        *)
            die "unknown target '$target'" ;;
    esac

    mkdir -p "$(dirname "$obj")"
    printf '  cc  %s\n' "${rel#"$HERE"/}"

    case "$src" in
        *.c|*.m)  # .m is Objective-C without ARC, compiled with the C flags like cmake does
            "$CC" "${F_COMMON[@]}" "${F_C[@]}" "${flags[@]}" -c "$src" -o "$obj.tmp" ;;
        *.cpp)
            case "$target" in
                whisper|parakeet) "$CXX" "${F_COMMON[@]}" "${F_CXX_WHISPER[@]}" "${flags[@]}" -c "$src" -o "$obj.tmp" ;;
                shim)    "$CXX" "${F_COMMON[@]}" "${F_CXX_SHIM[@]}"    "${flags[@]}" -c "$src" -o "$obj.tmp" ;;
                *)       "$CXX" "${F_COMMON[@]}" "${F_CXX_GGML[@]}"    "${flags[@]}" -c "$src" -o "$obj.tmp" ;;
            esac ;;
        *.s)
            "$CC" -c "$src" -o "$obj.tmp" ;;
        *)
            die "do not know how to compile $src" ;;
    esac
    mv "$obj.tmp" "$obj"
}

# ----------------------------------------------------------------------------------
# lib
# ----------------------------------------------------------------------------------

cmd_lib() {
    local t0=$SECONDS

    for tool in "$CC" "$CXX" /usr/bin/git /usr/bin/xargs /usr/bin/shasum; do
        [ -x "$tool" ] || die "$tool not found (install the Xcode Command Line Tools: xcode-select --install)"
    done
    [ "$(uname -m)" = "arm64" ] || die "this script only knows how to build for Apple Silicon (arm64)"
    [ -f "$SHIM" ] || die "missing $SHIM"

    fetch_vendor

    # cmake: GGML_BUILD_COMMIT = short hash (+ "-dirty" when the tree is modified)
    GGML_BUILD_COMMIT="$(git -C "$VENDOR" rev-parse --short HEAD)"
    if [ -n "$(git -C "$VENDOR" status --porcelain --untracked-files=no)" ]; then
        GGML_BUILD_COMMIT="$GGML_BUILD_COMMIT-dirty"
        info "WARNING: vendor/whisper.cpp has local modifications"
    fi
    WHISPER_VERSION="$(cmake_var "$VENDOR/CMakeLists.txt" WHISPER_VERSION_MAJOR).$(cmake_var "$VENDOR/CMakeLists.txt" WHISPER_VERSION_MINOR).$(cmake_var "$VENDOR/CMakeLists.txt" WHISPER_VERSION_PATCH)"
    export GGML_BUILD_COMMIT WHISPER_VERSION

    # Build signature: this script (all flags live here), the compiler and the vendor
    # state. If any of them changed, start from scratch.
    local signature
    signature="$( { shasum -a 256 < "$SELF"; "$CC" --version; printf '%s\n' "$GGML_BUILD_COMMIT"; } | shasum -a 256 | awk '{print $1}')"
    if [ ! -f "$BUILD/.signature" ] || [ "$(cat "$BUILD/.signature")" != "$signature" ]; then
        if [ -d "$BUILD" ]; then info "build: flags, compiler or sources changed - rebuilding from scratch"; fi
        rm -rf "$OBJ" "$GEN" "$BUILD/.signature"
    fi
    mkdir -p "$OBJ" "$GEN"
    printf '%s\n' "$signature" > "$BUILD/.signature"

    gen_ggml_version
    gen_metal_embed
    gen_vad_embed
    printf '%s\n' "${EXPORTS[@]}" > "$GEN/exports.txt"

    # Compile in parallel. Every job is "<target>:<source>"; up-to-date objects are skipped.
    local jobs
    jobs="$(sysctl -n hw.ncpu)"
    info "build: compiling what is out of date, $jobs jobs in parallel ($("$CC" --version | head -n 1))"
    {
        printf '%s\0' "${SOURCES[@]}"
        printf 'ggml-metal:%s\0' "$GEN/ggml-metal-embed.s"
        printf 'shim:%s\0' "$GEN/hark-vad-embed.s"
        printf 'shim:%s\0' "$SHIM"
    } | xargs -0 -P "$jobs" -n 1 /bin/bash "$SELF" __cc || die "compilation failed"

    # Link when the dylib is missing or any object is newer.
    local objects=()
    local job rel
    for job in "${SOURCES[@]}"; do
        rel="${job#*:}"
        objects+=("$(obj_for "$rel")")
    done
    objects+=("$OBJ/ggml-metal-embed.s.o" "$OBJ/hark-vad-embed.s.o" "$OBJ/$(basename "$SHIM").o")

    local o need_link=0
    [ -f "$DYLIB" ] || need_link=1
    for o in "${objects[@]}"; do
        [ -f "$o" ] || die "missing object file: $o"
        if [ "$need_link" = 0 ] && ! [ "$DYLIB" -nt "$o" ]; then need_link=1; fi  # not newer: same second counts
    done

    if [ "$need_link" = 1 ]; then
        info "build: linking $(basename "$DYLIB")"
        # Link to a temporary name and rename: a running Hark keeps its mapped copy.
        # The export list goes to the linker word by word (-Xlinker): -Wl,... splits at
        # every comma, so a folder with a comma in its name would break the path in two.
        "$CXX" -dynamiclib -o "$DYLIB.tmp" "${objects[@]}" \
            "${LINK_FRAMEWORKS[@]}" \
            -install_name "@rpath/$(basename "$DYLIB")" \
            -Xlinker -exported_symbols_list -Xlinker "$GEN/exports.txt" \
            -Wl,-dead_strip -Wl,-dead_strip_dylibs \
            || { rm -f "$DYLIB.tmp"; die "link failed"; }
        mv -f "$DYLIB.tmp" "$DYLIB"
    else
        info "build: $(basename "$DYLIB") is up to date"
    fi

    # Check the result without running it: the exported functions must be there.
    local exported sym
    exported="$(nm -gU "$DYLIB" | awk '{print $NF}')"
    for sym in "${EXPORTS[@]}"; do
        printf '%s\n' "$exported" | grep -qx "$sym" || die "$DYLIB does not export $sym"
    done

    info "build: ok  $DYLIB ($(size_of "$DYLIB") bytes, whisper.cpp $WHISPER_VERSION, $((SECONDS - t0)) s)"
}

# ----------------------------------------------------------------------------------
# model
# ----------------------------------------------------------------------------------

# fetch_model NAME URL SIZE SHA256: download into $MODEL_DIR (resumable), accept only the pinned bytes.
fetch_model() {
    local name="$1" url="$2" size="$3" sha256="$4"
    [ -x /usr/bin/curl ] || die "/usr/bin/curl not found"
    mkdir -p "$MODEL_DIR"
    local dest="$MODEL_DIR/$name"
    local part="$dest.part"

    if [ -f "$dest" ]; then
        info "model: verifying $dest"
        if [ "$(size_of "$dest")" = "$size" ] && [ "$(sha256_of "$dest")" = "$sha256" ]; then
            info "model: ok (already present, sha256 verified)"
            return 0
        fi
        info "model: WARNING: existing file does not match the expected size/sha256, downloading again"
    fi

    # A partial file that is too big cannot be resumed.
    if [ -f "$part" ] && [ "$(size_of "$part")" -gt "$size" ]; then
        rm -f "$part"
    fi

    if [ ! -f "$part" ] || [ "$(size_of "$part")" -lt "$size" ]; then
        if [ -f "$part" ]; then
            info "model: resuming download at $(size_of "$part") of $size bytes"
        else
            info "model: downloading $name ($size bytes)"
        fi
        local progress=(--silent --show-error)
        if [ -t 2 ]; then progress=(--progress-bar); fi
        # Without --retry: with it, the curl of macOS 27 ends with exit code 0 after a failure
        # that it does not try again, and a download that was cut off would pass for a complete
        # answer of the wrong length and be deleted below. Running this again continues it.
        curl --fail --location --continue-at - --connect-timeout 30 \
            "${progress[@]}" --output "$part" "$url" \
            || die "download failed; re-run '$0 model' to resume (or delete $part to start over)"
    fi

    local got
    got="$(size_of "$part")"
    if [ "$got" != "$size" ]; then
        rm -f "$part"   # curl succeeded, so this is a complete answer of the wrong length (a proxy's sign-in page?), not a prefix
        die "download is $got bytes, expected $size (is a proxy or sign-in page answering?); re-run '$0 model'"
    fi

    info "model: verifying sha256"
    local sum
    sum="$(sha256_of "$part")"
    if [ "$sum" != "$sha256" ]; then
        rm -f "$part"
        die "sha256 mismatch (got $sum, expected $sha256); the download was deleted"
    fi

    mv -f "$part" "$dest"
    info "model: ok  $dest"
}

cmd_model() {
    fetch_model "$PARAKEET_NAME" "$PARAKEET_URL" "$PARAKEET_SIZE" "$PARAKEET_SHA256"
    fetch_model "$MODEL_NAME" "$MODEL_URL" "$MODEL_SIZE" "$MODEL_SHA256"
}

# ----------------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------------

case "${1:-all}" in
    lib)    cmd_lib ;;
    model)  cmd_model ;;
    all)    cmd_lib; cmd_model ;;
    clean)  rm -rf "$BUILD"; info "clean: removed $BUILD" ;;
    __cc)   compile_one "$2" ;;   # internal: one compile job
    help|-h|--help) sed -n '3,8p' "$SELF" | sed 's/^# \{0,1\}//' ;;
    *)      die "usage: $0 [lib|model|all|clean]" ;;
esac
