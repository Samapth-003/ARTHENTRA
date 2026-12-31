"""Showing text from a source safely."""

import re


def plain(text: str) -> str:
    """Text from a source shows as it is. It must never act as formatting or as a link."""
    return re.sub(r"([\\`*_\[\]<>$~:#|])", r"\\\1", text)
