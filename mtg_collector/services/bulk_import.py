"""Scryfall bulk import client — used only by cache/setup commands to populate the local DB."""

import json
import time
from typing import Dict, List, Optional

import requests

from mtg_collector.db.models import Card, Printing, Set
from mtg_collector.db.set_backfill import clean_size
from mtg_collector.landing import Replay, current_run


def resolve_reversible_oracle_id(card_data: Dict) -> bool:
    """Promote oracle_id from card_faces[0] if missing at the top level.

    Reversible cards (e.g. ECL shocklands) store oracle_id on each face
    instead of at the top level. Returns True if oracle_id was resolved
    from faces, False otherwise.
    """
    if "oracle_id" in card_data:
        return False
    faces = card_data.get("card_faces")
    if faces and "oracle_id" in faces[0]:
        card_data["oracle_id"] = faces[0]["oracle_id"]
        return True
    return False


def _is_not_found(response) -> bool:
    """Scryfall's answer to a search matching no cards: 404, object=error, code=not_found."""
    if response.status_code != 404:
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    return (
        isinstance(body, dict)
        and body.get("object") == "error"
        and body.get("code") == "not_found"
    )


class ScryfallBulkClient:
    """Scryfall API client for bulk data import only.

    This class should only be used by CLI cache commands (mtg setup, mtg cache,
    mtg db recache/refresh) to populate the local SQLite database. All runtime
    card lookups must use the local database directly.
    """

    BASE_URL = "https://api.scryfall.com"

    def __init__(self):
        run = current_run()
        self.session = run.session() if isinstance(run, Replay) else requests.Session()
        self.session.headers.update({"User-Agent": "MTGCollectionTool/2.0"})
        self.last_request = 0
        self.empty_sets: set = set()

    def _rate_limit(self):
        """Respect Scryfall's rate limit (100ms between requests)."""
        elapsed = time.time() - self.last_request
        if elapsed < 0.1:
            time.sleep(0.1 - elapsed)
        self.last_request = time.time()

    def _request_with_retry(self, method: str, url: str, max_retries: int = 6, **kwargs) -> requests.Response:
        """Make an HTTP request with backoff on 429 rate limit errors."""
        for attempt in range(max_retries + 1):
            self._rate_limit()
            response = self.session.request(method, url, **kwargs)
            if not kwargs.get("stream") and (
                response.status_code == 200 or _is_not_found(response)
            ):
                current_run().land_bytes(
                    source="scryfall", dataset="api", url=response.url,
                    data=response.content,
                )
            if response.status_code == 429:
                wait = max(0.5 * (2 ** attempt), float(response.headers.get("Retry-After", 0)))
                print(f"    Scryfall rate limited ({url}), retrying in {wait:.1f}s...")
                time.sleep(wait)
                continue
            return response
        return response  # Return last response even if still 429

    def get_all_sets(self) -> List[Dict]:
        """Fetch all sets from Scryfall. Results cached in memory for the session."""
        if not hasattr(self, "_all_sets_cache"):
            try:
                response = self._request_with_retry("GET", f"{self.BASE_URL}/sets")
                response.raise_for_status()
                data = response.json()
                self._all_sets_cache = data.get("data", [])
            except requests.exceptions.RequestException as e:
                print(f"    Error fetching sets: {e}")
                self._all_sets_cache = []

        return self._all_sets_cache

    def get_set_cards(self, set_code: str) -> List[Dict]:
        """Fetch all cards in a set from Scryfall with pagination."""
        if not hasattr(self, "_set_cache"):
            self._set_cache = {}

        set_code = set_code.lower()
        if set_code in self._set_cache:
            return self._set_cache[set_code]

        cards = []
        url = f"{self.BASE_URL}/cards/search"
        params = {"q": f"set:{set_code} lang:en", "unique": "prints", "order": "collector_number"}

        while url:
            try:
                response = self._request_with_retry("GET", url, params=params)
                if _is_not_found(response):
                    print(f"    Set {set_code}: no English prints (Scryfall not_found)")
                    self.empty_sets.add(set_code)
                    break
                response.raise_for_status()
                data = response.json()

                if data.get("object") == "list":
                    cards.extend(data.get("data", []))

                if data.get("has_more"):
                    url = data.get("next_page")
                    params = {}
                else:
                    url = None

            except requests.exceptions.RequestException as e:
                raise RuntimeError(f"fetching set {set_code} page {url}: {e}") from e

        self._set_cache[set_code] = cards
        return cards

    def get_set_cards_all_langs(self, set_code: str) -> List[Dict]:
        """Fetch all cards in a set from Scryfall across all languages."""
        set_code = set_code.lower()
        cache_key = f"{set_code}:all"
        if not hasattr(self, "_set_cache"):
            self._set_cache = {}
        if cache_key in self._set_cache:
            return self._set_cache[cache_key]

        cards = []
        url = f"{self.BASE_URL}/cards/search"
        params = {"q": f"set:{set_code}", "unique": "prints", "order": "collector_number"}

        while url:
            try:
                response = self._request_with_retry("GET", url, params=params)
                response.raise_for_status()
                data = response.json()

                if data.get("object") == "list":
                    cards.extend(data.get("data", []))

                if data.get("has_more"):
                    url = data.get("next_page")
                    params = {}
                else:
                    url = None

            except requests.exceptions.RequestException as e:
                raise RuntimeError(f"fetching set {set_code} (all langs) page {url}: {e}") from e

        self._set_cache[cache_key] = cards
        return cards

    def get_card_by_id(self, scryfall_id: str) -> Optional[Dict]:
        """Get a specific card by Scryfall ID (for cache refresh)."""
        url = f"{self.BASE_URL}/cards/{scryfall_id}"

        try:
            response = self._request_with_retry("GET", url)
            response.raise_for_status()
            return response.json()
        except requests.exceptions.RequestException:
            return None

    def get_card_by_set_cn(
        self, set_code: str, collector_number: str
    ) -> Optional[Dict]:
        """Get a specific card by set code and collector number (for cache maintenance)."""
        url = f"{self.BASE_URL}/cards/{set_code.lower()}/{collector_number}"

        try:
            response = self._request_with_retry("GET", url)
            response.raise_for_status()
            return response.json()
        except requests.exceptions.RequestException:
            return None

    def get_set(self, set_code: str) -> Optional[Dict]:
        """Get set information from Scryfall."""
        url = f"{self.BASE_URL}/sets/{set_code.lower()}"

        try:
            response = self._request_with_retry("GET", url)
            response.raise_for_status()
            return response.json()
        except requests.exceptions.RequestException:
            return None

    # Conversion methods for database storage

    def to_card_model(self, data: Dict) -> Card:
        """Convert Scryfall API response to Card model.

        For DFC/reversible cards, top-level fields (name, type_line, etc.)
        may be null or combined ("Front // Back").  Fall back to
        card_faces[0] for any missing field so every printing of a card
        produces the same correct Card row.
        """
        faces = data.get("card_faces", [])
        face0 = faces[0] if faces else {}

        def _field(key, default=None):
            """Top-level first, then face[0]."""
            val = data.get(key)
            if val is not None:
                return val
            return face0.get(key, default)

        name = data.get("name", "")
        # Reversible cards duplicate the same name ("Death Baron // Death Baron");
        # collapse to a single face name.  True DFC cards keep the combined name
        # ("Front // Back") so the JS flip feature can split on " // ".
        if "//" in name and face0.get("name"):
            face_names = [f.get("name", "") for f in faces]
            if len(set(face_names)) == 1:
                name = face0["name"]

        # Mana cost: combine faces with " // " (existing behavior)
        mana_cost = data.get("mana_cost")
        if not mana_cost and faces:
            face_manas = [f.get("mana_cost", "") for f in faces]
            mana_cost = " // ".join(m for m in face_manas if m) or None

        return Card(
            oracle_id=data["oracle_id"],
            name=name,
            type_line=_field("type_line"),
            mana_cost=mana_cost,
            cmc=_field("cmc"),
            oracle_text=_field("oracle_text"),
            colors=_field("colors", []),
            color_identity=_field("color_identity", []),
            keywords=data.get("keywords", []),
            legalities=data.get("legalities"),
        )

    def to_set_model(self, data: Dict) -> Set:
        """Convert Scryfall API set response to Set model."""
        return Set(
            set_code=data["code"],
            set_name=data["name"],
            set_type=data.get("set_type"),
            released_at=data.get("released_at"),
            digital=1 if data.get("digital") else 0,
            # card_count is the whole reason `mtg cache all` can tell a set is
            # under-populated; it was read and thrown away.  Kept now, so the
            # binder's "all printings" meter costs nothing at request time.
            total_set_size=clean_size(data.get("card_count")),
        )

    def to_printing_model(self, data: Dict) -> Printing:
        """Convert Scryfall API response to Printing model."""
        image_uri = None
        if "image_uris" in data:
            image_uri = data["image_uris"].get("normal") or data["image_uris"].get(
                "small"
            )
        elif "card_faces" in data and data["card_faces"]:
            face = data["card_faces"][0]
            if "image_uris" in face:
                image_uri = face["image_uris"].get("normal") or face["image_uris"].get(
                    "small"
                )

        raw_json = json.dumps(data)

        faces = data.get("card_faces", [])
        face0 = faces[0] if faces else {}

        face1 = faces[1] if len(faces) > 1 else {}

        def _pfield(key, default=None):
            val = data.get(key)
            if val is not None:
                return val
            return face0.get(key, default)

        return Printing(
            printing_id=data["id"],
            oracle_id=data["oracle_id"],
            set_code=data["set"],
            collector_number=data["collector_number"],
            rarity=data.get("rarity"),
            frame_effects=data.get("frame_effects", []),
            border_color=data.get("border_color"),
            full_art=data.get("full_art", False),
            promo=data.get("promo", False),
            promo_types=data.get("promo_types", []),
            finishes=data.get("finishes", []),
            artist=data.get("artist"),
            image_uri=image_uri,
            raw_json=raw_json,
            power=_pfield("power"),
            toughness=_pfield("toughness"),
            loyalty=_pfield("loyalty"),
            layout=data.get("layout"),
            flavor_text=_pfield("flavor_text"),
            flavor_name=data.get("flavor_name") or face0.get("flavor_name"),
            watermark=_pfield("watermark"),
            digital=data.get("digital", False),
            reserved=data.get("reserved", False),
            reprint=data.get("reprint", False),
            produced_mana=data.get("produced_mana", []),
            games=data.get("games", []),
            face0_mana_cost=faces[0].get("mana_cost") if faces else None,
            face1_mana_cost=faces[1].get("mana_cost") if len(faces) > 1 else None,
            defense=_pfield("defense"),
            face1_power=face1.get("power"),
            face1_toughness=face1.get("toughness"),
            face1_loyalty=face1.get("loyalty"),
            face1_defense=face1.get("defense"),
        )


def cache_card_data(
    api: ScryfallBulkClient,
    card_repo,
    set_repo,
    printing_repo,
    card_data: Dict,
) -> None:
    """Cache card data from a Scryfall API response in the database."""
    card = api.to_card_model(card_data)
    card_repo.upsert(card)

    set_code = card_data["set"]
    if not set_repo.exists(set_code):
        set_data = api.get_set(set_code)
        if set_data:
            set_model = api.to_set_model(set_data)
            set_repo.upsert(set_model)

    printing = api.to_printing_model(card_data)
    printing_repo.upsert(printing)


def ensure_set_populated(
    api: ScryfallBulkClient,
    set_code: str,
    card_repo,
    set_repo,
    printing_repo,
    conn,
) -> bool:
    """Ensure a set's full card list is cached in the local database.

    Returns True if the set is cached, False if fetch failed.
    """
    set_code = set_code.lower()

    if set_repo.is_cards_cached(set_code):
        return True

    print(f"  Caching card list for set: {set_code.upper()}")

    if not set_repo.exists(set_code):
        set_data = api.get_set(set_code)
        if not set_data:
            print(f"    Set not found: {set_code}")
            return False
        set_model = api.to_set_model(set_data)
        set_repo.upsert(set_model)

    cards = api.get_set_cards(set_code)
    if not cards:
        print(f"    No cards found in set: {set_code}")
        return False

    print(f"    Fetched {len(cards)} cards")

    for card_data in cards:
        resolve_reversible_oracle_id(card_data)
        if "oracle_id" not in card_data:
            continue
        card = api.to_card_model(card_data)
        card_repo.upsert(card)

        cn = card_data["collector_number"]
        if not printing_repo.get_by_set_cn(set_code, cn):
            printing = api.to_printing_model(card_data)
            printing_repo.upsert(printing)

    set_repo.mark_cards_cached(set_code)
    conn.commit()

    return True
