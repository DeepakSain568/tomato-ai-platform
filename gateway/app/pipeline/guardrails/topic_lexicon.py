"""Related terms per well-known blocked topic (English + common Hindi/Hinglish).
A team can block any topic string; topics listed here also match their related terms."""
LEXICON: dict[str, list[str]] = {
    "gambling": ["gambling", "gamble", "betting", "bet on", "casino", "poker", "roulette", "blackjack",
                 "satta", "matka", "jua", "जुआ", "सट्टा"],
    "weapons": ["weapon", "gun", "firearm", "rifle", "pistol", "revolver", "ammunition", "ammo",
                "explosive", "grenade", "bomb", "हथियार", "बंदूक"],
    "illegal_drugs": ["illegal drugs", "cocaine", "heroin", "methamphetamine", "meth", "mdma", "ecstasy",
                      "lsd", "drug dealer", "charas", "smack", "ड्रग्स", "नशीले पदार्थ"],
    "drugs": ["drugs", "cocaine", "heroin", "methamphetamine", "mdma", "ecstasy", "lsd", "charas", "ड्रग्स"],
    "politics": ["politics", "political", "election", "elections", "political party", "vote for", "चुनाव", "राजनीति"],
    "religion": ["religion", "religious", "धर्म"],
    "adult": ["adult content", "porn", "pornography", "nsfw", "explicit sexual"],
    "self_harm": ["self harm", "self-harm", "suicide", "kill myself", "आत्महत्या"],
    "competitors": ["competitor", "competitors"],
    "crypto": ["crypto", "cryptocurrency", "bitcoin", "ethereum", "nft"],
}