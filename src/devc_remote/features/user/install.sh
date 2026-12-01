#!/bin/sh
set -eu

USERNAME="${USERNAME:-vscode}"
REQUESTED_UID="${USER_UID:-auto}"
REQUESTED_GID="${USER_GID:-auto}"
REQUESTED_GROUP="${USER_GROUP:-}"
REQUESTED_SHELL="${USER_SHELL:-}"

log() {
    printf '[user-feature] %s\n' "$*"
}

fail() {
    printf '[user-feature] ERROR: %s\n' "$*" >&2
    exit 1
}

have() {
    command -v "$1" >/dev/null 2>&1
}

user_exists() {
    if have getent; then
        getent passwd "$1" >/dev/null 2>&1
    else
        grep -q "^$1:" /etc/passwd
    fi
}

group_exists() {
    if have getent; then
        getent group "$1" >/dev/null 2>&1
    else
        grep -q "^$1:" /etc/group
    fi
}

uid_taken() {
    if have getent; then
        getent passwd "$1" >/dev/null 2>&1
    else
        awk -F: -v id="$1" '$3 == id { found = 1 } END { exit found ? 0 : 1 }' /etc/passwd
    fi
}

gid_taken() {
    if have getent; then
        getent group "$1" >/dev/null 2>&1
    else
        awk -F: -v id="$1" '$3 == id { found = 1 } END { exit found ? 0 : 1 }' /etc/group
    fi
}

user_field() {
    if have getent; then
        getent passwd "$1" | cut -d: -f"$2"
    else
        awk -F: -v name="$1" -v field="$2" '$1 == name { print $field; exit }' /etc/passwd
    fi
}

group_field() {
    if have getent; then
        getent group "$1" | cut -d: -f"$2"
    else
        awk -F: -v name="$1" -v field="$2" '$1 == name { print $field; exit }' /etc/group
    fi
}

validate_name() {
    case "$1" in
        "")
            fail "$2 must not be empty"
            ;;
        [0-9]*)
            fail "$2 must not start with a digit: $1"
            ;;
        *[!a-z0-9_-]*)
            fail "$2 contains invalid characters (allowed: a-z 0-9 _ -): $1"
            ;;
    esac
}

validate_id() {
    case "$1" in
        auto)
            return 0
            ;;
        "")
            fail "$2 must be 'auto' or a positive integer"
            ;;
        *[!0-9]*)
            fail "$2 must be 'auto' or a positive integer: $1"
            ;;
    esac
    [ "$1" -gt 0 ] || fail "$2 must be greater than 0"
}

find_free_uid() {
    candidate=1000
    while [ "$candidate" -le 60000 ]; do
        if ! uid_taken "$candidate"; then
            printf '%s' "$candidate"
            return 0
        fi
        candidate=$((candidate + 1))
    done
    fail "could not find a free UID in 1000..60000"
}

find_free_gid() {
    candidate=1000
    while [ "$candidate" -le 60000 ]; do
        if ! gid_taken "$candidate"; then
            printf '%s' "$candidate"
            return 0
        fi
        candidate=$((candidate + 1))
    done
    fail "could not find a free GID in 1000..60000"
}

validate_name "$USERNAME" "username"
[ -n "$REQUESTED_GROUP" ] || REQUESTED_GROUP="$USERNAME"
validate_name "$REQUESTED_GROUP" "user_group"
validate_id "$REQUESTED_UID" "user_uid"
validate_id "$REQUESTED_GID" "user_gid"

if user_exists "$USERNAME"; then
    existing_uid=$(user_field "$USERNAME" 3)
    existing_gid=$(user_field "$USERNAME" 4)
    log "user '$USERNAME' already exists (uid=$existing_uid gid=$existing_gid); leaving it unchanged"
    if [ "$REQUESTED_UID" != auto ] && [ "$REQUESTED_UID" != "$existing_uid" ]; then
        log "warning: requested uid $REQUESTED_UID differs from existing uid $existing_uid; not changing it"
    fi
    if [ "$REQUESTED_GID" != auto ] && [ "$REQUESTED_GID" != "$existing_gid" ]; then
        log "warning: requested gid $REQUESTED_GID differs from existing gid $existing_gid; not changing it"
    fi
    exit 0
fi

if group_exists "$REQUESTED_GROUP"; then
    target_gid=$(group_field "$REQUESTED_GROUP" 3)
    if [ "$REQUESTED_GID" != auto ] && [ "$REQUESTED_GID" != "$target_gid" ]; then
        log "warning: group '$REQUESTED_GROUP' already exists with gid $target_gid; ignoring requested gid $REQUESTED_GID"
    fi
else
    if [ "$REQUESTED_GID" = auto ]; then
        REQUESTED_GID=$(find_free_gid)
    fi
    if gid_taken "$REQUESTED_GID"; then
        fail "gid $REQUESTED_GID is already in use"
    fi
    target_gid="$REQUESTED_GID"
fi

if [ "$REQUESTED_UID" = auto ]; then
    REQUESTED_UID=$(find_free_uid)
fi
if uid_taken "$REQUESTED_UID"; then
    fail "uid $REQUESTED_UID is already in use"
fi

if [ -z "$REQUESTED_SHELL" ]; then
    if [ -x /bin/bash ]; then
        REQUESTED_SHELL=/bin/bash
    else
        REQUESTED_SHELL=/bin/sh
    fi
fi
[ -x "$REQUESTED_SHELL" ] || log "warning: shell $REQUESTED_SHELL is not executable"

if have useradd && have groupadd; then
    if ! group_exists "$REQUESTED_GROUP"; then
        groupadd -g "$target_gid" "$REQUESTED_GROUP"
    fi
    useradd -m -u "$REQUESTED_UID" -g "$REQUESTED_GROUP" \
        -s "$REQUESTED_SHELL" "$USERNAME"
elif have adduser && have addgroup; then
    if ! group_exists "$REQUESTED_GROUP"; then
        addgroup -g "$target_gid" "$REQUESTED_GROUP"
    fi
    adduser -D -u "$REQUESTED_UID" -G "$REQUESTED_GROUP" \
        -s "$REQUESTED_SHELL" -h "/home/$USERNAME" "$USERNAME"
else
    fail "neither useradd/groupadd nor adduser/addgroup is available"
fi

home_dir="/home/$USERNAME"
if [ ! -d "$home_dir" ]; then
    mkdir -p "$home_dir"
fi
chown "$USERNAME:$REQUESTED_GROUP" "$home_dir" 2>/dev/null || true

log "created user '$USERNAME' (uid=$REQUESTED_UID, gid=$target_gid, group=$REQUESTED_GROUP, shell=$REQUESTED_SHELL)"
