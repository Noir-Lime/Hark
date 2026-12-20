#!/bin/bash
# Builds MTPLX's native engine (the Python extension module mtplx._engine) with Apple's clang++ only.
# MTPLX's own build uses cmake; Hark's setup uses no build tool beyond Apple's compiler (README.md,
# "Why it is built this way"), so this script follows native/CMakeLists.txt
# and nanobind's recipe (C++20, -O3, nanobind compiled in, linked to the MLX wheel's libmlx).
# The result is an extension module that the Python of mtplx/venv imports; no program is built or run.
#
#     bash build_engine.sh          (about 10 seconds)
set -u
W="$(cd "$(dirname "$0")" && pwd)"
SRC="$W/src/native"
PY="$W/venv/bin/python"
SP="$("$PY" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
NB="$SP/nanobind"
MLX="$SP/mlx"
PYINC="$("$PY" -c 'import sysconfig; print(sysconfig.get_paths()["include"])')"
SOABI="$("$PY" -c 'import sysconfig; print(sysconfig.get_config_var("SOABI"))')"
EXT="$("$PY" -c 'import sysconfig; print(sysconfig.get_config_var("EXT_SUFFIX"))')"
SDK="$(xcrun --show-sdk-path)"
OBJ="$W/build/obj"
OUT="$SRC/build/$SOABI"
mkdir -p "$OBJ" "$OUT"
ENGINE_VERSION="$(head -1 "$SRC/VERSION")"
MLX_VERSION="$("$PY" -c 'import importlib.metadata as m; print(m.version("mlx"))')"
NB_VERSION="$("$PY" -c 'import importlib.metadata as m; print(m.version("nanobind"))')"
echo "engine $ENGINE_VERSION, mlx $MLX_VERSION, nanobind $NB_VERSION"

COMMON=(-arch arm64 -isysroot "$SDK" -mmacosx-version-min=14.0 -std=c++20 -O3 -DNDEBUG -fPIC -fvisibility=hidden)
INC=(-I"$NB/include" -I"$NB/ext/robin_map/include" -I"$PYINC")
MODFLAGS=(-fobjc-arc -Wall -Wextra -Wno-unused-parameter
  -DNB_DOMAIN=mlx
  "-DMTPLX_ENGINE_VERSION=\"$ENGINE_VERSION\""
  "-DMTPLX_ENGINE_MLX_VERSION=\"$MLX_VERSION\""
  "-DMTPLX_ENGINE_NANOBIND_VERSION=\"$NB_VERSION\""
  -DACCELERATE_NEW_LAPACK -D_METAL_
  -I"$MLX/include" -I"$MLX/include/metal_cpp" -I"$MLX/include/mlx/backend/metal/kernels/metal_3_1")

names=()
( xcrun clang++ "${COMMON[@]}" -fno-strict-aliasing -DNB_COMPACT_ASSERTIONS "${INC[@]}" \
    -c "$NB/src/nb_combined.cpp" -o "$OBJ/nb_combined.o" > "$OBJ/nb_combined.log" 2>&1; echo $? > "$OBJ/nb_combined.rc" ) &
names+=(nb_combined)
for f in bindings/module.mm engine/history_rows.cpp engine/kernels.mm engine/recorder.mm engine/executor.mm \
         engine/limits.mm engine/ple_ssd.mm engine/v3_metal_registry.mm engine/v3_round_builder.mm; do
  n="$(basename "$f")"; n="${n%.*}"
  ( xcrun clang++ "${COMMON[@]}" "${MODFLAGS[@]}" "${INC[@]}" -c "$SRC/$f" -o "$OBJ/$n.o" > "$OBJ/$n.log" 2>&1; echo $? > "$OBJ/$n.rc" ) &
  names+=("$n")
done
wait
fail=0
for n in "${names[@]}"; do
  rc="$(cat "$OBJ/$n.rc" 2>/dev/null || echo missing)"
  [ "$rc" = "0" ] || { echo "compile $n failed (see $OBJ/$n.log)"; fail=1; }
done
[ $fail -eq 0 ] || exit 1

MODULE="$OUT/_engine$EXT"
xcrun clang++ -arch arm64 -isysroot "$SDK" -mmacosx-version-min=14.0 -bundle \
  -Wl,-undefined,dynamic_lookup -Wl,-dead_strip -Wl,-x -Wl,-S \
  "$OBJ"/nb_combined.o "$OBJ"/module.o "$OBJ"/history_rows.o "$OBJ"/kernels.o "$OBJ"/recorder.o \
  "$OBJ"/executor.o "$OBJ"/limits.o "$OBJ"/ple_ssd.o "$OBJ"/v3_metal_registry.o "$OBJ"/v3_round_builder.o \
  -L"$MLX/lib" -lmlx -Wl,-rpath,@loader_path/../mlx/lib \
  -framework Metal -framework Foundation -framework IOKit -framework CoreFoundation \
  -o "$MODULE" > "$OBJ/link.log" 2>&1 || { echo "link failed"; tail -30 "$OBJ/link.log"; exit 1; }
cat "$SRC/VERSION" > "$OUT/VERSION"
echo "built $MODULE"
