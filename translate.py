#!/usr/bin/env python3
"""
Cantonese Romanization Translation Tool

Translates between Jyutping and an anglicized Cantonese romanization system.
Uses mappings from `mapping.json` (or another path passed to RomanizationTranslator) to convert initials and finals.

Recommended entries in mapping JSON are objects with romanization plus optional
``approx_english_rhyme_zone``, ``english_rhymes``, and ``notes``.
Legacy alias lists still load, as do dict-only multi-choice payloads that expose an inner ``options`` list (see ``crude-mapping.json``).
"""

import json
import re
import os
from copy import deepcopy
from typing import Tuple, Optional, Dict, List, Any, Union

# Raw JSON accepts string, legacy list[str], recommended-entry {'romanization', ...}, or legacy {'options': [...]}.
RawMappingPart = Union[str, Dict[str, Any], List[Any]]


def normalize_mapping_part(raw: RawMappingPart) -> Tuple[List[str], List[Dict[str, Any]]]:
    """
    Turn a JSON initials/finals value into (romanization_strings, api_option_dicts).

    Supported shapes:
      - Legacy string → one option
      - Legacy list[str] → one option per string
      - Recommended-entry dict: {'romanization', 'approx_english_rhyme_zone'?, 'english_rhymes'?, 'notes'?}
      - List of dicts → each dict is an option with 'romanization' (required)
      - Legacy multi-choice {"options": [<string or dict>, ...]}
    Each API dict includes romanization, english_rhymes, notes, approx_english_rhyme_zone (passthrough),
    recommended, preference_index filled by the loader. Deprecated keys like cantonese_examples are ignored.
    """
    if isinstance(raw, str):
        s = raw
        d = {
            "romanization": s,
            "approx_english_rhyme_zone": "",
            "english_rhymes": [],
            "notes": "",
            "recommended": True,
            "preference_index": 1,
        }
        return [s], [d]

    if isinstance(raw, dict):
        if "romanization" in raw and "options" not in raw:
            d = deepcopy(raw)
            d.pop("cantonese_examples", None)
            r = d.get("romanization")
            if r is None:
                raise ValueError(
                    "Mapping entry has 'romanization' key but value is missing (use \"\" when empty)."
                )
            d.setdefault("english_rhymes", [])
            d.setdefault("notes", "")
            d.setdefault("approx_english_rhyme_zone", "")
            if not isinstance(d.get("english_rhymes"), list):
                d["english_rhymes"] = []
            if d.get("notes") is None:
                d["notes"] = ""
            d["preference_index"] = 1
            d["recommended"] = True
            return [r], [d]
        opts = raw.get("options")
        if opts is None:
            raise ValueError(
                "Mapping object must use the recommended-entry shape with 'romanization', "
                "or legacy multi-choice {'options': [...]}."
            )
        raw = opts

    if not isinstance(raw, list):
        raise TypeError(
            f"Mapping value must be str, recommended-entry dict, list, or object with 'options'; got {type(raw)}"
        )

    romanizations: List[str] = []
    details: List[Dict[str, Any]] = []

    for item in raw:
        if isinstance(item, str):
            r = item
            d = {
                "romanization": r,
                "approx_english_rhyme_zone": "",
                "english_rhymes": [],
                "notes": "",
            }
        elif isinstance(item, dict):
            r = item.get("romanization")
            if r is None:
                raise ValueError(
                    "Each mapping option dict must include a 'romanization' field (use \"\" when empty)"
                )
            d = deepcopy(item)
            d.pop("cantonese_examples", None)
            d.setdefault("english_rhymes", [])
            d.setdefault("notes", "")
            d.setdefault("approx_english_rhyme_zone", "")
            if not isinstance(d.get("english_rhymes"), list):
                d["english_rhymes"] = []
            if d.get("notes") is None:
                d["notes"] = ""
        else:
            raise TypeError(f"Invalid option entry type inside mapping list: {type(item)}")
        romanizations.append(r)
        details.append(d)

    # Assign stable preference indices for API consumers
    for i, d in enumerate(details):
        d["preference_index"] = i + 1

    # Exactly one canonical "recommended" option per group for UI/API.
    picks = [i for i, d in enumerate(details) if d.get("recommended") is True]
    keeper = picks[0] if picks else 0
    for i, d in enumerate(details):
        d["recommended"] = i == keeper

    return romanizations, details


class RomanizationTranslator:
    def __init__(self, mapping_file="mapping.json"):
        """Initialize the translator with mappings from JSON file."""
        self.mapping_file = mapping_file
        self.initials_map: Dict[str, List[str]] = {}
        self.finals_map: Dict[str, List[str]] = {}
        self.initials_options: Dict[str, List[Dict[str, Any]]] = {}
        self.finals_options: Dict[str, List[Dict[str, Any]]] = {}
        # Reverse mappings for anglicized -> Jyutping conversion
        # Maps all possible anglicized forms to their Jyutping equivalents
        self.initials_reverse: Dict[str, str] = {}
        self.finals_reverse: Dict[str, str] = {}
        self.load_mappings()

    def load_mappings(self):
        """Load mappings from JSON file."""
        if not os.path.exists(self.mapping_file):
            raise FileNotFoundError(f"Mapping file '{self.mapping_file}' not found")

        with open(self.mapping_file, "r", encoding="utf-8") as f:
            data = json.load(f)

        # Load initials: normalize rich or legacy shapes
        initials_raw = data.get("initials", {})
        self.initials_map = {}
        self.initials_options = {}
        for k, v in initials_raw.items():
            romanizations, opts = normalize_mapping_part(v)
            self.initials_map[k] = romanizations
            self.initials_options[k] = opts

        # Create reverse mapping (anglicized -> Jyutping)
        self.initials_reverse = {}
        for jyutping, variants in self.initials_map.items():
            for variant in variants:
                if variant:
                    if variant not in self.initials_reverse:
                        self.initials_reverse[variant] = jyutping

        finals_raw = data.get("finals", {})
        self.finals_map = {}
        self.finals_options = {}
        for k, v in finals_raw.items():
            romanizations, opts = normalize_mapping_part(v)
            self.finals_map[k] = romanizations
            self.finals_options[k] = opts

        self.finals_reverse = {}
        for jyutping, variants in self.finals_map.items():
            for variant in variants:
                if variant:
                    if variant not in self.finals_reverse:
                        self.finals_reverse[variant] = jyutping

    def _get_mapping_value(self, mapping_list: List[str], preference: int = 1) -> str:
        """
        Get a mapping value from a list based on preference, with fallback.

        Args:
            mapping_list: List of mapping values
            preference: Preferred index (1, 2, or 3), where 1 is the first option

        Returns:
            The selected mapping value, or empty string if all are empty
        """
        if not mapping_list:
            return ""

        # Filter out empty strings
        non_empty = [v for v in mapping_list if v]

        if not non_empty:
            return ""

        # Convert preference to 0-based index
        # preference 1 -> index 0, preference 2 -> index 1, preference 3 -> index 2
        idx = preference - 1

        # Fallback logic: if preferred index doesn't exist, use the highest available index
        if idx < len(non_empty):
            return non_empty[idx]
        else:
            # Fall back to the last available option
            return non_empty[-1]

    @staticmethod
    def _list_position_to_nth_nonempty_preference(mapping_list: List[str], preference_index_full: int) -> int:
        """
        Map a 1-based index into mapping_list into the positional rank passed to _get_mapping_value.

        preference_index_full counts positions in mapping_list itself (matching option.preference_index).

        `_get_mapping_value` indexes into NON-EMPTY romanizations only, so blanks are skipped here too.
        """
        if not mapping_list:
            return 1
        end = max(1, min(preference_index_full, len(mapping_list)))
        count = sum(1 for i in range(end) if mapping_list[i])
        return max(1, count)

    def _auto_fragment_preference(self, jp_key: str, *, is_final: bool) -> int:
        """Preference integer for _get_mapping_value when caller omits preference (recommended slot)."""
        opts_map = self.finals_options if is_final else self.initials_options
        roman_map = self.finals_map if is_final else self.initials_map
        fallback = [jp_key]
        lst = roman_map.get(jp_key)
        mapping_list = fallback if lst is None else lst
        opts = opts_map.get(jp_key)
        if not opts:
            return 1
        for od in opts:
            if od.get("recommended"):
                return self._list_position_to_nth_nonempty_preference(mapping_list, od["preference_index"])
        return 1

    def parse_jyutping(self, jyutping: str) -> Tuple[str, str, Optional[str]]:
        """
        Parse Jyutping syllable into initial, final, and tone.

        Args:
            jyutping: Jyutping syllable (e.g., "baa1", "faa2", "maa3")

        Returns:
            Tuple of (initial, final, tone) where tone can be None
        """
        # Remove whitespace and convert to lowercase
        jyutping = jyutping.strip().lower()

        # Extract tone (1-6) if present
        tone_match = re.search(r"([1-6])$", jyutping)
        tone = tone_match.group(1) if tone_match else None
        base = re.sub(r"[1-6]$", "", jyutping)

        # List of all possible initials (longest first to match "gw", "kw", "ng" before single letters)
        initials = [
            "gw",
            "kw",
            "ng",
            "b",
            "p",
            "m",
            "f",
            "d",
            "t",
            "n",
            "l",
            "g",
            "k",
            "h",
            "w",
            "z",
            "c",
            "s",
            "j",
        ]

        # Try to match initial
        initial = ""
        final = base

        for init in initials:
            if base.startswith(init):
                initial = init
                final = base[len(init) :]
                break

        return (initial, final, tone)

    def parse_anglicized(self, anglicized: str) -> Tuple[str, str, Optional[str]]:
        """
        Parse anglicized syllable into initial, final, and tone.

        This is more complex because we need to match against the reverse mappings.
        We try longest matches first.

        Args:
            anglicized: Anglicized syllable

        Returns:
            Tuple of (initial, final, tone) where tone can be None
        """
        # Remove whitespace and convert to lowercase
        anglicized = anglicized.strip().lower()

        # Extract tone if present
        tone_match = re.search(r"([1-6])$", anglicized)
        tone = tone_match.group(1) if tone_match else None
        base = re.sub(r"[1-6]$", "", anglicized)

        # Get all possible initials and finals from reverse mappings
        # Sort by length (longest first) to match longest possible sequences
        possible_initials = sorted(self.initials_reverse.keys(), key=len, reverse=True)
        possible_finals = sorted(self.finals_reverse.keys(), key=len, reverse=True)

        # Try to match initial first
        initial_ang = ""
        final_ang = base

        for init_ang in possible_initials:
            if init_ang and base.startswith(init_ang):
                initial_ang = init_ang
                remainder = base[len(init_ang) :]
                # Now try to match final
                for fin_ang in possible_finals:
                    if fin_ang and remainder == fin_ang:
                        final_ang = fin_ang
                        break
                if final_ang != base:
                    break

        # If no initial matched, try matching just the final
        if initial_ang == "":
            for fin_ang in possible_finals:
                if fin_ang and base == fin_ang:
                    final_ang = fin_ang
                    break

        return (initial_ang, final_ang, tone)

    def jyutping_to_anglicized(self, jyutping: str, preference: Optional[int] = None) -> str:
        """
        Convert Jyutping to anglicized romanization.

        Args:
            jyutping: Jyutping syllable (e.g., "baa1", "faa2")
            preference: 1-based index into non-empty romanization fragments for BOTH initial and final.
                       Pass None or omit this argument so each fragment uses its recommended option.
                       (defaults to first option when none is flagged in JSON).

        Returns:
            Anglicized romanization
        """
        initial, final, tone = self.parse_jyutping(jyutping)

        pi = preference if preference is not None else self._auto_fragment_preference(initial, is_final=False)
        pf = preference if preference is not None else self._auto_fragment_preference(final, is_final=True)

        # Convert initial using preference
        initial_list = self.initials_map.get(initial, [initial])
        initial_ang = self._get_mapping_value(initial_list, pi)
        if not initial_ang:  # If mapping is empty string, use original
            initial_ang = initial

        # Convert final using preference
        final_list = self.finals_map.get(final, [final])
        final_ang = self._get_mapping_value(final_list, pf)
        if not final_ang:  # If mapping is empty string, use original
            final_ang = final

        # Combine and add tone if present
        result = initial_ang + final_ang
        if tone:
            result += tone

        return result

    def anglicized_to_jyutping(self, anglicized: str) -> str:
        """
        Convert anglicized romanization to Jyutping.

        Args:
            anglicized: Anglicized syllable

        Returns:
            Jyutping romanization
        """
        initial_ang, final_ang, tone = self.parse_anglicized(anglicized)

        # Convert initial back to Jyutping
        initial_jp = self.initials_reverse.get(initial_ang, initial_ang)
        # Convert final back to Jyutping
        final_jp = self.finals_reverse.get(final_ang, final_ang)

        # Combine and add tone if present
        result = initial_jp + final_jp
        if tone:
            result += tone

        return result

    def translate_text(
        self, text: str, to_anglicized: bool = True, preference: Optional[int] = None
    ) -> str:
        """
        Translate a text containing multiple syllables.

        Syllables are separated by spaces or other whitespace.

        Args:
            text: Text containing Jyutping or anglicized syllables
            to_anglicized: If True, convert Jyutping to anglicized; if False, reverse
            preference: Same semantics as ``jyutping_to_anglicized``; ``None`` uses recommended fragments.

        Returns:
            Translated text
        """
        # Split by whitespace and process each token
        tokens = re.split(r"(\s+)", text)
        result_tokens = []

        for token in tokens:
            if re.match(r"^\s+$", token):
                # Preserve whitespace
                result_tokens.append(token)
            else:
                # This is a word/syllable - try to translate
                if to_anglicized:
                    result_tokens.append(self.jyutping_to_anglicized(token, preference))
                else:
                    result_tokens.append(self.anglicized_to_jyutping(token))

        return "".join(result_tokens)

    def _default_variant_options(self, fallback_romanization: str) -> List[Dict[str, Any]]:
        """When a Jyutping fragment has no mapping entry, expose a single passthrough."""
        rom = fallback_romanization or ""
        d: Dict[str, Any] = {
            "romanization": rom,
            "english_rhymes": [],
            "notes": "",
            "recommended": True,
            "preference_index": 1,
        }
        return [d]

    def get_initial_variants(self, jyutping_initial: str) -> List[Dict[str, Any]]:
        """
        Choices for one Jyutping initial key (possibly '' for vowel-led syllables), for API/UI.

        Fields per option: romanization, approx_english_rhyme_zone, english_rhymes, notes, preference_index,
        recommended (exactly one True per mapped group when multiple aliases exist).
        """
        opts = self.initials_options.get(jyutping_initial)
        if opts is None:
            return deepcopy(self._default_variant_options(jyutping_initial))
        return deepcopy(opts)

    def get_final_variants(self, jyutping_final: str) -> List[Dict[str, Any]]:
        """Choices for one Jyutping final, for API/UI."""
        opts = self.finals_options.get(jyutping_final)
        if opts is None:
            return deepcopy(self._default_variant_options(jyutping_final))
        return deepcopy(opts)

    def jyutping_syllable_choice_info(self, jyutping: str) -> Dict[str, Any]:
        """
        JSON-serializable bundle for a single syllable: parsed pieces plus all documented variants.

        Suitable for a future HTTP API or interactive picker.
        """
        initial, final, tone = self.parse_jyutping(jyutping)

        return {
            "jyutping": jyutping.strip(),
            "initial_key": initial,
            "final_key": final,
            "tone": tone,
            "auto_fragment_preferences": {
                "initial": self._auto_fragment_preference(initial, is_final=False),
                "final": self._auto_fragment_preference(final, is_final=True),
            },
            "initial_variants": self.get_initial_variants(initial),
            "final_variants": self.get_final_variants(final),
        }


def main():
    """Command line interface for the translator."""
    import sys

    if len(sys.argv) < 3:
        print("Usage:")
        print(
            "  python translate.py jyutping <syllable> [preference] [mapping.json]  - Jyutping → anglicized"
        )
        print(
            "  python translate.py anglicized <syllable> - Convert anglicized to Jyutping"
        )
        print(
            "  python translate.py choices <jyutping syllable> [mapping.json]  - Print variant metadata (JSON)"
        )
        print("\nArguments:")
        print(
            "  preference (jyutping only): 1-based index into non-empty fragment choices for BOTH"
        )
        print(
            "             initial and final. Omit this argument to follow each fragment's mapping"
        )
        print(
            "             entry flagged recommended (canonical default when JSON omits explicit flags)."
        )
        print("             Larger indices fall back to the last variant when unavailable.")
        print("\nExamples:")
        print("  python translate.py jyutping baa1        # recommended / auto defaults")
        print("  python translate.py jyutping baa1 2")
        print("  python translate.py jyutping baa1 3")
        print("  python translate.py anglicized paa1")
        print('  python translate.py jyutping "faa1 maa1" 2')
        print("  python translate.py jyutping gaai1 crude-mapping.json")
        print("  python translate.py choices gaai1 mapping.json")
        sys.exit(1)

    direction = sys.argv[1].lower()
    text = sys.argv[2]

    mapping_file = "mapping.json"

    preference: Optional[int] = None
    if direction == "choices":
        if len(sys.argv) >= 4:
            mapping_file = sys.argv[3]
    elif direction == "jyutping":
        extras = list(sys.argv[3:])
        json_candidates = [e for e in extras if e.lower().endswith(".json")]
        if json_candidates:
            mapping_file = json_candidates[-1]
        scalars = [e for e in extras if e not in json_candidates]
        if scalars:
            try:
                preference = int(scalars[0])
                if preference < 1:
                    print(
                        "Warning: Preference must be >= 1. Using recommended defaults."
                    )
                    preference = None
            except ValueError:
                print(
                    f"Warning: Invalid preference '{scalars[0]}'. Using recommended defaults."
                )
                preference = None

    translator = RomanizationTranslator(mapping_file)

    if direction == "choices":
        info = translator.jyutping_syllable_choice_info(text)
        print(json.dumps(info, indent=2, ensure_ascii=False))
    elif direction == "jyutping":
        result = translator.jyutping_to_anglicized(text, preference)
        print(f"Jyutping: {text}")
        if preference is None:
            ai, fi, _ = translator.parse_jyutping(text)
            ip = translator._auto_fragment_preference(ai, is_final=False)
            fp = translator._auto_fragment_preference(fi, is_final=True)
            print(f"Anglicized (recommended; initial pref {ip}, final pref {fp}): {result}")
        else:
            print(f"Anglicized (preference {preference}, both fragments): {result}")
    elif direction == "anglicized":
        result = translator.anglicized_to_jyutping(text)
        print(f"Anglicized: {text}")
        print(f"Jyutping: {result}")
    else:
        print(f"Error: Unknown direction '{direction}'")
        print("Use 'jyutping', 'anglicized', or 'choices'")
        sys.exit(1)


if __name__ == "__main__":
    main()
