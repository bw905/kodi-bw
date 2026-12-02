# -*- coding: utf-8 -*-
import sys
import xbmc

DEFAULTS = {
    1: 'recent_episodes',
    2: 'progress_shows',
    3: 'tvshows',
    4: 'discovertv',
    5: 'custom1',
    6: 'movies',
    7: 'jellyfin',
    8: 'custom2',
    9: 'addons'
}

DEFAULT_THUMBS = {
    'recent_episodes': 'landscape',
    'progress_shows': 'landscape',
    'tvshows': 'poster',
    'discovertv': 'poster',
    'custom1': 'poster',
    'movies': 'poster',
    'jellyfin': 'poster',
    'custom2': 'card',
    'addons': 'card'
}

def cycle_thumb(item):
    if not item:
        return
    curr = xbmc.getInfoLabel(f"Skin.String(ThumbType_{item})").lower()
    if not curr:
        curr = DEFAULT_THUMBS.get(item, 'poster')

    # cycle order: landscape -> poster -> card -> landscape
    cycle_map = {
        'landscape': 'poster',
        'poster': 'card',
        'card': 'landscape'
    }
    next_type = cycle_map.get(curr, 'poster')
    xbmc.executebuiltin(f"Skin.SetString(ThumbType_{item},{next_type})")

def reorder(direction, slot_num):
    if direction == 'up':
        target_slot = slot_num - 1
    elif direction == 'down':
        target_slot = slot_num + 1
    else:
        return

    if not (1 <= target_slot <= 9):
        return

    current_item = xbmc.getInfoLabel(f"Skin.String(HomeMenuSlot{slot_num})")
    if not current_item:
        current_item = DEFAULTS.get(slot_num, 'recent_episodes')

    target_item = xbmc.getInfoLabel(f"Skin.String(HomeMenuSlot{target_slot})")
    if not target_item:
        target_item = DEFAULTS.get(target_slot, 'recent_episodes')

    # Swap slots
    xbmc.executebuiltin(f"Skin.SetString(HomeMenuSlot{slot_num},{target_item})")
    xbmc.executebuiltin(f"Skin.SetString(HomeMenuSlot{target_slot},{current_item})")

    # Update active window properties so the dialog reflects the new slot
    xbmc.executebuiltin(f"SetProperty(SelectedSlotNum,{target_slot},Home)")
    xbmc.executebuiltin(f"SetProperty(SelectedSlotItem,{current_item},Home)")

def main():
    if len(sys.argv) < 3:
        return
    cmd = sys.argv[1].lower()

    if cmd in ('up', 'down'):
        try:
            slot_num = int(sys.argv[2])
            reorder(cmd, slot_num)
        except ValueError:
            return
    elif cmd == 'cycle_thumb':
        item = sys.argv[2]
        cycle_thumb(item)

if __name__ == '__main__':
    main()
