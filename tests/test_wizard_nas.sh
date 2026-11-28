#!/usr/bin/env bash
# Runs the wizard's NAS section non-interactively against tests/fixtures/fake-smbclient.
set -Eeuo pipefail
cd "$(dirname "$0")/.."
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin" && cp tests/fixtures/fake-smbclient "$T/bin/smbclient"
export PATH="$T/bin:$PATH" NEBULA_SRC="$PWD" NEBULA_ETC="$T" NEBULA_SECRETS="$T/secrets.env" NONINTERACTIVE=1
source lib/common.sh; source lib/wizard.sh
fail=0
check() { if [[ $2 == "$3" ]]; then echo "ok   $1"; else echo "FAIL $1: got '$2' want '$3'"; fail=1; fi; }

NAS_HOST=nas; SMB_USERNAME=me; SMB_PASSWORD=right; NAS_SHARES=""; MEDIA_ROOT=/mnt/nas/media
wizard_nas >/dev/null 2>&1
check "picks the media share by default" "$NAS_SHARES" "media=/mnt/nas/media"
check "media root" "$MEDIA_ROOT" "/mnt/nas/media"
check "movies found one level down" "$LIB_MOVIES" "Library/Movies"
check "tv found one level down" "$LIB_TV" "Library/TV Shows"
check "music not found -> default" "$LIB_MUSIC" "media/music"
check "torrents under Downloads" "$DL_TORRENTS" "Downloads/torrents"
check "usenet under Downloads" "$DL_USENET" "Downloads/usenet"
check "photos share not mounted -> no guess" "$NAS_PHOTOS_GUESS" ""
check "probe credentials file removed" "$(find "$T" -name '.smbprobe.*' | wc -l)" "0"

# re-run with both shares already configured: both stay picked, photos share is suggested
NAS_HOST=nas; SMB_USERNAME=me; SMB_PASSWORD=right; NAS_SHARES="media=/mnt/nas/media photos=/srv/pics"
wizard_nas >/dev/null 2>&1
check "re-run keeps both shares and their mountpoints" "$NAS_SHARES" "media=/mnt/nas/media photos=/srv/pics"
check "photos share guessed" "$NAS_PHOTOS_GUESS" "/srv/pics"

NAS_HOST=nas; SMB_USERNAME=me; SMB_PASSWORD=wrong; NAS_SHARES="old=/mnt/old"
wizard_nas >/dev/null 2>&1 || true
check "bad login falls back to manual entry" "$NAS_SHARES" "old=/mnt/old"
exit $fail
