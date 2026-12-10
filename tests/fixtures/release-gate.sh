LINTMAX_FAILED="${HOME}/Library/Logs/mslite-release/FAILED"
if ! (
  current=$(git branch --show-current) || exit 1
  if [ "${current}" != lite ]; then
    echo "lintmax-cpp: expected lite branch after rebase" >&2 || exit 1
    exit 1
  fi
  printf '%s\n' "${LEAN} -DMUSE_ENABLE_UNIT_TESTS=ON" | xargs cmake -S . -B build.release -G Ninja \
    -DCMAKE_BUILD_TYPE=Release -DCMAKE_OSX_ARCHITECTURES=arm64 \
    -DCMAKE_EXPORT_COMPILE_COMMANDS=ON -DCMAKE_AUTOGEN_ORIGIN_DEPENDS=OFF -DMUSE_COMPILE_USE_UNITY=OFF \
    -DMUE_COMPILE_MACOS_PRECOMPILED_DEPS_PATH="${DEPS}" \
    -DMUSE_APP_BUILD_MODE=release -DMUE_DOWNLOAD_SOUNDFONT=OFF \
    -DMUSE_MODULE_UPDATE=OFF || exit 1
  LINTMAX_BIN=$(uv tool dir --bin) || exit 1
  "${LINTMAX_BIN}/lintmax-cpp" check "${SRC}" --base "${HEAD_SHA}" --head lite --build "${SRC}/build.release" || exit 1
); then
  failed_dir=$(dirname -- "${LINTMAX_FAILED}")
  mkdir -p "${failed_dir}"
  now=$(date +%Y-%m-%dT%H:%M)
  printf '%s %s at %s: lintmax-cpp failed\n' "${now}" "${BRANCH}" "${SHORT}" >> "${LINTMAX_FAILED}"
  exit 1
fi
