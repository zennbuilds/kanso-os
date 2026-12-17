"""Small, in-memory matching for Settings pages and control labels."""
from difflib import get_close_matches
import re
import unicodedata


def tokens(value):
    normalized = unicodedata.normalize('NFKD', value.casefold())
    normalized = ''.join(char for char in normalized if not unicodedata.combining(char))
    return re.findall(r'[^\W_]+', normalized)


def matches(words, text, *, fuzzy=False):
    candidates = set(tokens(text))
    return all(
        word in candidates
        or any(candidate.startswith(word) for candidate in candidates)
        or (fuzzy and len(word) >= 5 and get_close_matches(word, candidates, n=1, cutoff=.84))
        for word in words
    )
