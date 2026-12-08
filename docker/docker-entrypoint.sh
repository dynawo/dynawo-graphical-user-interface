#!/bin/sh
#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#
# Publishes the Dynawo and DynaFlow Launcher releases baked into the image (see
# the releases stage in Dockerfile.backend) into the directories the app scans
# for downloaded versions, then hands over to the real command.
#
# Both routers treat a version as available when its directory exists and is
# not empty (_is_downloaded in api/routers/dynawo_version.py and
# api/routers/dynaflow_launcher.py), so a symlink is enough and no application
# code needs to know about preinstallation.
#
# Symlinks rather than copies: the targets live in the dynawo-data volume, and
# copying ~1 GB into it on every start would be slow and would pin a stale copy
# there after an image update. Links are re-pointed at the current image
# content on each start instead.
#
# A release with OpenModelica can compile models into its ddb: there, only the
# folders down to ddb are real folders of the volume, holding links to the image
# files, so that the models compiled are kept and the image ones still updated.

set -e

CONFIG_BASE="${HOME}/.config/dynawo_ihm"
MARK=.from-image  # in a release made of links to the image

# link_content <source-dir> <destination-dir>: links in a real folder to the
# entries of the source; the real files and folders there are kept.
link_content() {
    mkdir -p "$2"
    for lc_link in "$2"/* "$2"/.[!.]*; do
        [ -L "$lc_link" ] && rm -f "$lc_link"
    done
    for lc_entry in "$1"/* "$1"/.[!.]*; do
        [ -e "$lc_entry" ] || continue
        [ -e "$2/$(basename "$lc_entry")" ] || ln -s "$lc_entry" "$2/$(basename "$lc_entry")"
    done
}

# link_releases <source-dir> <destination-dir>
link_releases() {
    src_base="$1"
    dest="$2"

    [ -d "$src_base" ] || return 0
    mkdir -p "$dest"

    # Links to versions an older image held.
    for link in "$dest"/*; do
        [ -L "$link" ] && [ ! -e "$link" ] && rm -f "$link"
    done

    for src in "$src_base"/*; do
        [ -d "$src" ] || continue
        name=$(basename "$src")
        target="$dest/$name"

        # Leave a real directory alone: the user downloaded that version
        # through the UI and it takes precedence over the baked copy.
        if [ -d "$target" ] && [ ! -L "$target" ] && [ ! -e "$target/$MARK" ]; then
            continue
        fi

        if [ -d "$src/dynawo/OpenModelica" ]; then
            [ -L "$target" ] && rm -f "$target"
            mkdir -p "$target/dynawo/ddb"
            touch "$target/$MARK"
            link_content "$src" "$target"
            link_content "$src/dynawo" "$target/dynawo"
            link_content "$src/dynawo/ddb" "$target/dynawo/ddb"
            continue
        fi

        # Refresh the link so it follows the image, not whatever an older
        # image version pointed at.
        [ -L "$target" ] && rm -f "$target"
        ln -s "$src" "$target"
    done
}

link_releases /opt/dynawo-preinstalled   "$CONFIG_BASE/dynawo_versions/Linux"
link_releases /opt/dynaflow-preinstalled "$CONFIG_BASE/dynaflow_versions/Linux"

# OpenModelica refuses to run as a server under root: the app runs as the owner
# of the work folder, so the files it writes there are the user's. When that
# owner is root (Docker Desktop shows bind mounts so), uid 1000 is used.
if [ "$(id -u)" = 0 ]; then
    uid=$(stat -c %u "$HOME/work" 2>/dev/null || echo 0)
    gid=$(stat -c %g "$HOME/work" 2>/dev/null || echo 0)
    if [ "$uid" = 0 ]; then
        uid=1000
        gid=1000
    fi
    # The data volume, made by root or for another user, without the work folder.
    find "$HOME" -path "$HOME/work" -prune -o ! -user "$uid" -exec chown -h "$uid:$gid" {} +
    exec setpriv --reuid="$uid" --regid="$gid" --clear-groups env USER=dynawo "$@"
fi

exec "$@"
