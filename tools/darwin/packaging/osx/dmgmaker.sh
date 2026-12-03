#!/usr/bin/env bash

#  Copyright (C) 2022 Team Kodi
#  This file is part of Kodi - https://kodi.tv
#
#  SPDX-License-Identifier: GPL-2.0-or-later
#  See LICENSES/README.md for more information.

appPath="$1"
appName="$2"
dmgPath="$3"

if [[ ! -d "$appPath" ]]; then
  echo "app not found at $appPath"
  exit 1
fi

tempDir=$(mktemp -d -t "$appName")

# prepare DMG contents
ditto "$appPath" "$tempDir/$appName.app"
ditto VolumeIcon.icns "$tempDir/.VolumeIcon.icns"
cp VolumeDSStoreApp "$tempDir/.DS_Store"
ln -s /Applications "$tempDir/Applications"

destBackgroundPath="$tempDir/background"
ditto ../media/osx/background "$destBackgroundPath"
xcrun SetFile -a V "$destBackgroundPath"

# Prevent Spotlight from locking the staging folder during hdiutil create
touch "$tempDir/.metadata_never_index"

# volume icon attribute must be set on the mounted DMG
dmgFileTemp="$(mktemp -t "$appName").dmg"
rm -f "$dmgFileTemp"

retry_hdiutil() {
  local attempt=1
  local max_attempts=6
  while [ "$attempt" -le "$max_attempts" ]; do
    if "$@"; then
      return 0
    fi
    echo "hdiutil attempt $attempt/$max_attempts failed; retrying in 5s..."
    sleep 5
    attempt=$((attempt + 1))
  done
  echo "hdiutil failed after $max_attempts attempts: $*"
  return 1
}

retry_hdiutil hdiutil create -fs HFS+ -format UDRW -volname "$appName" -srcfolder "$tempDir" -ov "$dmgFileTemp"
sleep 2

# deviceHandle is /dev/disk<number>
deviceHandle=""
for attempt in 1 2 3 4 5 6; do
  attachOut=$(hdiutil attach -readwrite -noverify -noautoopen "$dmgFileTemp" 2>&1) && {
    deviceHandle=$(echo "$attachOut" | fgrep GUID_partition_scheme | awk -F '[[:space:]]' '{print $1}')
    if [ -n "$deviceHandle" ]; then
      break
    fi
  }
  echo "hdiutil attach attempt $attempt/6 failed ($attachOut); retrying in 5s..."
  sleep 5
done

if [ -z "$deviceHandle" ]; then
  echo "Failed to attach temporary DMG!"
  exit 1
fi

xcrun SetFile -a C "/Volumes/$appName"

# compress DMG
sync
sleep 2
diskutil eject "$deviceHandle" || hdiutil detach "$deviceHandle" -force
sleep 2
retry_hdiutil hdiutil convert "$dmgFileTemp" -format ULFO -ov -o "$dmgPath"

rm -rf "$dmgFileTemp" "$tempDir"
