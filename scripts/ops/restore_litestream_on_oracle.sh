#!/usr/bin/env bash
# ==============================================================================
# Restauration de la base SQLite depuis la réplique Litestream locale sur Oracle
# ==============================================================================
set -euo pipefail

REPLICA_DIR="/home/ubuntu/livresenclasse/litestream_replica"
DB_TARGET="/home/ubuntu/livresenclasse/instance/db.sqlite"

if [ ! -d "$REPLICA_DIR" ]; then
    echo "Répertoire de réplique introuvable à $REPLICA_DIR. Abandon."
    exit 1
fi

TMP_RESTORE="/tmp/restore_litestream_manual.sqlite"
rm -f "$TMP_RESTORE"

echo "Restauration de la base SQLite depuis $REPLICA_DIR vers $TMP_RESTORE..."
/usr/local/bin/litestream restore -if-replica-exists -o "$TMP_RESTORE" "file://$REPLICA_DIR"

if [ -f "$TMP_RESTORE" ]; then
    echo "Vérification d'intégrité SQLite..."
    sqlite3 "$TMP_RESTORE" "REINDEX;" 2>/dev/null || true
    INTEGRITY=$(sqlite3 "$TMP_RESTORE" "PRAGMA integrity_check;")
    if [ "$INTEGRITY" = "ok" ]; then
        echo "Intégrité OK. Arrêt de biblio, purge WAL/SHM et remplacement propre..."
        cd /home/ubuntu/livresenclasse
        docker compose stop biblio >/dev/null 2>&1 || docker stop biblio >/dev/null 2>&1 || true
        rm -f "${DB_TARGET}-wal" "${DB_TARGET}-shm"
        mv "$TMP_RESTORE" "$DB_TARGET"
        chmod 644 "$DB_TARGET"
        sqlite3 "$DB_TARGET" "PRAGMA journal_mode = WAL;" >/dev/null 2>&1 || true
        docker compose start biblio >/dev/null 2>&1 || docker start biblio >/dev/null 2>&1 || true
        echo "Base prête et active sur Oracle !"
    else
        echo "ERREUR d'intégrité SQLite: $INTEGRITY"
        rm -f "$TMP_RESTORE"
        exit 1
    fi
fi
