#!/bin/bash
branch=stable-lexus
set -euo pipefail
umask 022
export LC_ALL=C GIT_TERMINAL_PROMPT=0 GIT_LFS_SKIP_SMUDGE=1
github=https://github.com/crazyb123/StarPilot.git
gitlab=https://gitlab.com/crazyb123/StarPilot.git
data=/data

git_safe() {
  git --no-optional-locks -c gc.auto=0 -c maintenance.auto=false -c credential.helper= "$@"
}
fail() {
  printf 'StarPilot installation failed: %s\n' "$1" >&2
  exit 1
}

exec 9>"$data/.starpilot-install.lock"
flock -n 9 || fail "another installer is running"
destination="$data/openpilot"
handoff="$data/continue.sh"
cache="$data/.openpilot_cache"
[[ ! -e "$handoff" && ! -L "$handoff" ]] || fail "a startup script already exists"
if [[ -e "$destination" || -L "$destination" ]]; then
  [[ -f "$cache" && -d "$destination/.git" && ! -L "$destination" ]] ||
    fail "an existing installation is present"
  case "$(git_safe -C "$destination" config --local --get remote.origin.url)" in
    https://github.com/commaai/openpilot|https://github.com/commaai/openpilot.git) ;;
    *) fail "existing checkout is not a comma factory cache" ;;
  esac
fi

scratch=$(mktemp -d "$data/.starpilot-install.XXXXXXXX")
placed=0
cleanup() {
  if [[ ! -e "$handoff" ]]; then
    if (( placed )); then
      mv -T -- "$destination" "$scratch/checkout" || return
    fi
    if [[ -d "$scratch/factory-cache" ]]; then
      mv -T -- "$scratch/factory-cache" "$destination" || return
    fi
  fi
  rm -rf -- "$scratch"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

chosen=
for source in "$github" "$gitlab"; do
  printf 'Installing StarPilot %s from %s\n' "$branch" "$source"
  if timeout 30 git --no-optional-locks -c credential.helper= ls-remote --exit-code "$source" "refs/heads/$branch" >/dev/null &&
     timeout -k 10 1800 git --no-optional-locks -c credential.helper= -c http.lowSpeedLimit=1024 -c http.lowSpeedTime=90 \
       clone --progress --depth 1 --single-branch --no-tags --no-recurse-submodules --branch "$branch" "$source" "$scratch/checkout" &&
     [[ -x "$scratch/checkout/launch_openpilot.sh" ]] &&
     python3 "$scratch/checkout/tools/ci/check_prebuilt_receipt.py" --repo "$scratch/checkout" &&
     (cd "$scratch/checkout" && python3 tools/vendor/check.py); then
    chosen=$source
    break
  fi
  rm -rf -- "$scratch/checkout"
done
[[ -n "$chosen" ]] || fail "neither host supplied a complete prebuilt $branch release"

cat > "$scratch/continue.sh" <<'START'
#!/usr/bin/env bash
cd /data/openpilot || exit 1
exec ./launch_openpilot.sh
START
chmod 755 "$scratch/continue.sh"
if [[ -d "$destination" ]]; then
  mv -T -- "$destination" "$scratch/factory-cache"
fi
mv -T -- "$scratch/checkout" "$destination"
placed=1
sync -f "$data"
ln -- "$scratch/continue.sh" "$handoff"
rm -f -- "$cache"
sync -f "$data"
printf 'StarPilot %s is ready to start.\n' "$branch"
