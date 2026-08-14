"""Canned LLM responses for `--dry-run`.

Lets you click through Gate 1 -> Gate 2 and judge the UI without an API key or
any spend. The scripts here are plausible-shaped filler, not good writing --
their job is to make the review surface real, not to demo quality.
"""

from __future__ import annotations

import json

from engine.llm import FakeLLM

_TOPICS = [
    ("The gear that shouldn't exist", "object_as_lens",
     "A 2,000-year-old Greek device computes eclipses with differential gearing "
     "that doesn't reappear in the record for 1,400 years."),
    ("The ship rations that redrew a border", "ledger",
     "Preserving cod let Basque fishermen stay at sea for months, which put them "
     "on the Grand Banks before Columbus sailed."),
    ("The clerk who priced a famine", "person_pov",
     "One day in a Calcutta grain office in 1943, following the paperwork rather "
     "than the politics."),
    ("Why Baghdad had paper and Paris didn't", "two_things",
     "A captured Chinese papermaker and a Damascus mill, connected to why European "
     "literacy lagged three centuries."),
    ("The stone that navigated without stars", "mystery_reveal",
     "Norse sagas mention a 'sunstone'. Calcite polarises light and works through "
     "overcast — the sagas were describing optics."),
    ("The vote that didn't happen", "counterfactual",
     "A single procedural delay in the Roman senate, and the road not taken."),
    ("Salt, debt, and the Tibetan plateau", "ledger",
     "Caravan salt as currency, and the credit system that outlived the trade."),
    ("The dye that cost more than gold", "object_as_lens",
     "Tyrian purple: 250,000 molluscs per ounce, and what that did to who could "
     "legally wear it."),
    ("The monsoon as infrastructure", "two_things",
     "Swahili coast trade ran on a wind schedule, which fixed the calendar of an "
     "entire economy."),
    ("The type that was invented twice", "mystery_reveal",
     "Korean movable metal type predates Gutenberg by two centuries and went "
     "nowhere. Why the second invention stuck."),
]

_SCRIPT = {
    "hook": "In 1901, sponge divers pulled a lump of corroded bronze off a shipwreck.",
    "beats": [
        "the object, described plainly",
        "what it turned out to compute",
        "the 1,400-year gap it opens",
    ],
    "script": (
        "In 1901, sponge divers pulled a lump of corroded bronze off a shipwreck "
        "near Antikythera. It sat in a museum drawer for fifty years, catalogued as "
        "debris.\n\n"
        "It is a calculator. Thirty bronze gears, cut by hand, tracking the sun and "
        "moon against the Greek calendar. Turn the crank and it tells you where the "
        "planets will be. One dial counts down to the next eclipse. Another tracks "
        "the four-year cycle of the games at Olympia.\n\n"
        "The gearing includes a pin-and-slot mechanism that models the moon's "
        "uneven orbit — it speeds up and slows down, correctly.\n\n"
        "Nothing of comparable complexity appears in the surviving record for "
        "another fourteen hundred years. Not a simpler version. Not a fragment. "
        "The drawer it sat in was not the first time it was lost."
    ),
}

_CLAIMS = [
    {"claim": "The Antikythera mechanism was recovered in 1901.",
     "verdict": "supported", "confidence": 0.95,
     "evidence": "Sponge divers recovered the wreck material off Antikythera in 1900-1901.",
     "sources": ["https://en.wikipedia.org/wiki/Antikythera_mechanism"]},
    {"claim": "It contains thirty bronze gears.",
     "verdict": "disputed", "confidence": 0.5,
     "evidence": "30 gears survive; reconstructions estimate the original had more. "
                 "Stating 30 as the design figure overstates what is known.",
     "sources": ["https://www.nature.com/articles/nature05357"]},
    {"claim": "Nothing of comparable complexity appears for 1,400 years.",
     "verdict": "unsupported", "confidence": 0.35,
     "evidence": "Widely repeated, but Islamic-world geared astrolabes (c. 1000 CE) "
                 "narrow the gap considerably. The round number is rhetorical.",
     "sources": []},
    {"claim": "A pin-and-slot mechanism models lunar anomaly.",
     "verdict": "supported", "confidence": 0.9,
     "evidence": "Freeth et al. identified the pin-and-slot device modelling the "
                 "first lunar anomaly.",
     "sources": ["https://www.nature.com/articles/nature05357"]},
]


def llm() -> FakeLLM:
    return FakeLLM(responses={
        "Propose": json.dumps({"topics": [
            {"title": t, "angle": a, "why_now": None, "form_key": f, "score": 0.6}
            for t, f, a in _TOPICS
        ]}),
        "Write a narration script": json.dumps(_SCRIPT),
        "Revise this narration": json.dumps(
            _SCRIPT | {"script": "[revised] " + _SCRIPT["script"]}
        ),
        "fact-checking": json.dumps({"claims": _CLAIMS}),
    })


def embed(text: str) -> list[float]:
    """Hashed bag-of-words. Real enough to exercise the dedupe path offline."""
    import zlib

    v = [0.0] * 256
    for tok in text.lower().split():
        v[zlib.crc32(tok.encode()) % 256] += 1.0
    return v


# Placeholder few-shot examples. LOUD WARNING: these are filler. The whole
# premise of DESIGN.md is that this pool should be YOUR writing. They exist so
# a dry run isn't generating from an empty pool.
PLACEHOLDER_EXAMPLES = [
    ("object_as_lens", _SCRIPT["script"]),
    ("mystery_reveal",
     "The sagas call it a sunstone. For a long time that was filed under myth.\n\n"
     "Calcite splits light by polarisation. Hold a crystal up on an overcast day, "
     "rotate it until the two images match in brightness, and the direction you are "
     "facing points at the sun you cannot see.\n\n"
     "A crystal of Iceland spar was found in the wreck of an Elizabethan warship, "
     "next to the navigator's dividers.\n\n"
     "The sagas were not describing magic. They were describing an instrument, and "
     "we had stopped recognising the word."),
    ("counterfactual",
     "In 1943 the Bengal administration had grain. What it did not have was a "
     "decision to move it.\n\n"
     "Boat requisition had already stripped the delta of its transport. Provincial "
     "export bans meant a surplus in Punjab could not legally cross into a deficit "
     "in Bengal. Each rule was defensible on its own.\n\n"
     "Three million people died in a territory with a food surplus.\n\n"
     "The famine commission found no single decision to reverse. That is the part "
     "that should worry you."),
]
