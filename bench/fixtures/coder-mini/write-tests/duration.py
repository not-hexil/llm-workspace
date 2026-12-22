import re

_UNITS = {"d": 86400, "h": 3600, "m": 60, "s": 1}


def parse_duration(text):
    """Seconds in a duration such as "1h30m", "2d", "45s" or "-1m30s".

    - Units d, h, m, s, each at most once and only in that order. Lower case only.
    - A leading "-" negates the whole value: "-1m30s" is -90. "+" is not allowed.
    - Numbers are whole; a unit's number may be larger than the next unit ("90m" is 5400).
    - Whitespace around the text is ignored, but not inside it.
    - Anything else, including "", "-", "5" and "1m1h", raises ValueError.
    """
    s = text.strip()
    m = re.fullmatch(r"(-)?(?=\d)(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", s, re.ASCII)
    if not m:
        raise ValueError(f"bad duration: {text!r}")
    total = sum(int(n) * _UNITS[u] for n, u in zip(m.groups()[1:], "dhms") if n)
    return -total if m.group(1) else total
