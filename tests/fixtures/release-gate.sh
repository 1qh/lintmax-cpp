#!/bin/sh
LINTMAX_FAILED="${HOME}/Library/Logs/mslite-release/FAILED"
if ! (
  export LINTMAX_CPP_WORK="${HOME}/lintmax-cpp/.work"
  current=$(git branch --show-current) || exit 1
  if [ "${current}" != lite ]; then
    echo "lintmax-cpp: expected lite branch after rebase" >&2 || exit 1
    exit 1
  fi
  MSCORE_UNCRUSTIFY_REAL=$(command -v uncrustify) || exit 1
  export MSCORE_UNCRUSTIFY_REAL
  LINTMAX_FORMATTERS="${LINTMAX_CPP_WORK}/release-formatters"
  mkdir -p "${LINTMAX_FORMATTERS}" || exit 1
  ln -sfn "${HERE:?}/tools/uncrustify-compat.py" "${LINTMAX_FORMATTERS}/uncrustify" || exit 1
  PATH="${LINTMAX_FORMATTERS}:${PATH}"
  export PATH
  LINTMAX_BIN=$(uv tool dir --bin) || exit 1
  LINTMAX_CMAKE=$("${LINTMAX_BIN}/lintmax-cpp" rules --cmake-include) || exit 1
  for lintmax_profile in release enabled stubs; do
    case "${lintmax_profile}" in
      release)
        lintmax_build=build.release
        lintmax_options=""
        ;;
      enabled)
        lintmax_build=build.release/lintmax-variants/enabled
        lintmax_options="-DMUSE_MODULE_NETWORK=ON -DMUSE_MODULE_NETWORK_API=ON -DMUSE_MODULE_TOURS=ON -DMUSE_MODULE_TOURS_API=ON -DMUSE_MODULE_TOURS_QML=ON -DMUSE_MODULE_DIAGNOSTICS_CRASHPAD_CLIENT=ON"
        ;;
      stubs)
        lintmax_build=build.release/lintmax-variants/stubs
        lintmax_options="-DMUSE_MODULE_AUDIO=OFF -DMUSE_MODULE_AUDIO_API=OFF -DMUSE_MODULE_AUDIO_QML=OFF -DMUSE_MODULE_AUDIO_TESTS=OFF -DMUSE_MODULE_AUDIO_EXPORT=OFF -DMUE_BUILD_ENGRAVING_PLAYBACK=OFF -DMUE_BUILD_PLAYBACK_MODULE=OFF -DMUE_BUILD_PLAYBACK_QML=OFF -DMUE_BUILD_PLAYBACK_TESTS=OFF -DMUE_BUILD_APPSHELL_QML=OFF -DMUE_BUILD_PROJECT_QML=OFF -DMUE_BUILD_NOTATIONSCENE_QML=OFF"
        ;;
      *)
        printf '%s\n' "lintmax-cpp: unknown configure profile ${lintmax_profile}" >&2
        exit 1
        ;;
    esac
    printf '%s\n' "${LEAN?} -DMUSE_ENABLE_UNIT_TESTS=ON ${lintmax_options}" | xargs cmake -S . -B "${lintmax_build}" -G Ninja \
      "-DCMAKE_PROJECT_MuseScore_INCLUDE=${LINTMAX_CMAKE}" \
      -DCMAKE_BUILD_TYPE=Release -DCMAKE_OSX_ARCHITECTURES=arm64 \
      -DCMAKE_EXPORT_COMPILE_COMMANDS=ON -DCMAKE_AUTOGEN_ORIGIN_DEPENDS=OFF -DMUSE_COMPILE_USE_UNITY=OFF \
      -DMUE_COMPILE_MACOS_PRECOMPILED_DEPS_PATH="${DEPS:?}" \
      -DMUSE_APP_BUILD_MODE=release -DMUE_DOWNLOAD_SOUNDFONT=OFF \
      -DMUSE_MODULE_UPDATE=OFF || exit 1
  done
  "${LINTMAX_BIN}/lintmax-cpp" check "${SRC:?}" --base "${HEAD_SHA:?}" --head lite --build "${SRC}/build.release" || exit 1
); then
  failed_dir=$(dirname -- "${LINTMAX_FAILED}")
  mkdir -p "${failed_dir}"
  now=$(date +%Y-%m-%dT%H:%M)
  printf '%s %s at %s: lintmax-cpp failed\n' "${now}" "${BRANCH:?}" "${SHORT:?}" >> "${LINTMAX_FAILED}"
  exit 1
fi
