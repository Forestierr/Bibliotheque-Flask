#!/usr/bin/env bash
# ==============================================================================
# Synchronisation des visuels PNG Pinterest (instance/pinterest_media)
# Serveur Local -> Serveur Oracle Cloud de secours
# Protection 1 : flock anti-chevauchement
# Protection 2 : vérification du verrou FAILOVER_ACTIVE sur Oracle
# ==============================================================================

set -euo pipefail

LOCKFILE="/tmp/sync_pinterest_media.lock"
exec 200>"$LOCKFILE"
flock -n 200 || exit 0

SRC_DIR="/home/rob1/server/rob1forest/apps/Bibliotheque-Flask/instance/pinterest_media/"
REMOTE_HOST="${REMOTE_HOST:-oracle-biblio}"
REMOTE_DIR="/home/ubuntu/livresenclasse/instance/pinterest_media/"
REMOTE_LOCK="/home/ubuntu/livresenclasse/FAILOVER_ACTIVE"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*"
}

if [ ! -d "$SRC_DIR" ]; then
    mkdir -p "$SRC_DIR"
fi

# Sécurité anti-split-brain : ne pas écraser les visuels Oracle si failover actif
if ssh -n -o BatchMode=yes -o ConnectTimeout=5 "$REMOTE_HOST" "test -f '$REMOTE_LOCK'" 2>/dev/null; then
    log "[FAILOVER ACTIF] Synchronisation Pinterest media ignorée."
    exit 0
fi

# S'assurer que le dossier distant existe
ssh -n -o BatchMode=yes -o ConnectTimeout=10 "$REMOTE_HOST" "mkdir -p '$REMOTE_DIR'"

# Synchronisation différentielle des visuels PNG/JPG
rsync -az --delete --chmod=Du=rwx,Dg=rwx,Do=rx,Fu=rw,Fg=rw,Fo=r \
    -e "ssh -o BatchMode=yes -o ConnectTimeout=10" \
    "$SRC_DIR" "${REMOTE_HOST}:${REMOTE_DIR}"
