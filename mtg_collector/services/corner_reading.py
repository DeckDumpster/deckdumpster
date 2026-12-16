"""What a corner reader returns, shared by the Claude reader and the fake one."""


def split_corners(corners: list) -> tuple[list[dict], list[dict]]:
    """Split a reader's reply into (detections, skipped).

    Every entry carries corner_idx (its 0-based place in the reply), box (the corner's
    place in the photo's pixels, or None) and raw (the reading's own fields, as read).
    A detection adds rarity, collector_number, set and foil, normalised; a reading
    with no collector number or set is skipped.
    """
    detections, skipped = [], []
    for corner_idx, corner in enumerate(corners):
        if not isinstance(corner, dict):
            continue
        raw = dict(corner)
        entry = {"corner_idx": corner_idx, "box": raw.pop("box", None), "raw": raw}
        collector_number = (raw.get("collector_number") or "").strip()
        set_code = (raw.get("set") or "").strip()
        if not collector_number or not set_code:
            skipped.append(entry)
            continue
        detections.append({
            **entry,
            "rarity": (raw.get("rarity") or "").strip().upper(),
            "collector_number": collector_number,
            "set": set_code,
            "foil": bool(raw.get("foil", False)),
        })
    return detections, skipped
