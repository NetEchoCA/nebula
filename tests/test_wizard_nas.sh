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
check "music not found -> left out" "$LIB_MUSIC" ""
APPS="lidarr sonarr"; wizard_needed_folders >/dev/null 2>&1
check "music app picked later -> music folder asked (guess offered)" "$LIB_MUSIC" "media/music"
LIB_MUSIC=""; APPS="sonarr"; wizard_needed_folders >/dev/null 2>&1
check "no music app -> still left out" "$LIB_MUSIC" ""
check "torrents under Downloads" "$DL_TORRENTS" "Downloads/torrents"
check "usenet under Downloads" "$DL_USENET" "Downloads/usenet"
check "photos share not mounted -> no guess" "$NAS_PHOTOS_GUESS" ""
check "probe credentials file removed" "$(find "$T" -name '.smbprobe.*' | wc -l)" "0"

# re-run with both shares already configured: both stay picked, photos share is suggested
NAS_HOST=nas; SMB_USERNAME=me; SMB_PASSWORD=right; NAS_SHARES="media=/mnt/nas/media photos=/srv/pics"
wizard_nas >/dev/null 2>&1
check "re-run keeps both shares and their mountpoints" "$NAS_SHARES" "media=/mnt/nas/media photos=/srv/pics"
check "photos share guessed" "$NAS_PHOTOS_GUESS" "/srv/pics"

# backups: the NAS's own backup share is offered (and suggested), mounted apart from the media
NAS_HOST=nas; SMB_USERNAME=me; SMB_PASSWORD=right; NAS_SHARES="media=/mnt/nas/media"; BACKUP_SHARE=""
wizard_nas >/dev/null 2>&1
BACKUP=yes BACKUP_PASSWORD=pw wizard_backup >/dev/null 2>&1
check "backup share suggested and mounted for backups only" "$BACKUP_SHARE|$NAS_SHARES" "/mnt/backup|media=/mnt/nas/media backup=/mnt/backup"
BACKUP_SHARE=""

# media spread over a share each (like nova): their parent folder becomes /data
NAS_HOST=nas; SMB_USERNAME=me; SMB_PASSWORD=right; NAS_SHARES="movies=/mnt/nas/movies tv=/mnt/nas/tv downloads=/mnt/nas/downloads"
wizard_nas >/dev/null 2>&1
check "a share each: all three mounted" "$NAS_SHARES" "movies=/mnt/nas/movies tv=/mnt/nas/tv downloads=/mnt/nas/downloads"
check "a share each: media root is their parent" "$MEDIA_ROOT" "/mnt/nas"
check "a share each: movies = the movies share" "$LIB_MOVIES|$LIB_TV" "movies|tv"
check "a share each: downloads found inside the downloads share" "$DL_TORRENTS|$DL_USENET" "downloads/torrents|downloads/usenet"

# one media share again (subfolders): unchanged behaviour
NAS_HOST=nas; SMB_USERNAME=me; SMB_PASSWORD=right; NAS_SHARES="media=/mnt/nas/media"
wizard_nas >/dev/null 2>&1
check "one share with subfolders still works" "$MEDIA_ROOT|$LIB_MOVIES|$DL_TORRENTS" "/mnt/nas/media|Library/Movies|Downloads/torrents"

NAS_HOST=nas; SMB_USERNAME=me; SMB_PASSWORD=wrong; NAS_SHARES="old=/mnt/old"
wizard_nas >/dev/null 2>&1 || true
check "bad login falls back to manual entry" "$NAS_SHARES" "old=/mnt/old"

# Plex: the port-forward reminder keeps remote access on unless the answer is "n"
PLEX_REMOTE=""; STATIC_ADDRESS=192.168.1.50/24
check "plex reminder shows the server's IP" "$(wizard_plex_remote 2>&1 | grep -c '192.168.1.50:32400')" "1"
wizard_plex_remote >/dev/null 2>&1
check "plex remote access on by default" "$PLEX_REMOTE" "yes"
PLEX_REMOTE=no
check "home-only plex: no reminder" "$(wizard_plex_remote 2>&1)" ""
STATIC_ADDRESS=""
exit $fail
