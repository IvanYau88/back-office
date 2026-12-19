"""Hugo drawn small: the same wire lantern with two eyes that board.js draws on Ask Hugo, as
inline SVG for the rail and the desks' headers. Python projects the same sphere board.js does
(its latitudes, longitudes, tilt, turn, and perspective), with fewer lines so it reads at this
size; front lines are bright, back ones faint, and each eye sits in a soft light.

Its state comes from code, as a class: `idle` (blue eyes, a blink now and then), `working`
(the eyes look along), or `waiting` (amber eyes, on the owner). The motion is board.css's, off
under reduced motion. No ids inside: a page can hold many; the eyes' light is the sprite's
shared gradients (`LIGHTS`).
"""

import math

MOODS = ("idle", "working", "waiting")
SIZE = 48  # the viewBox, in user units
_LAT, _LON = 5, 10  # board.js draws 6 by 12; fewer lines read better this small
_TURN, _TILT, _DEPTH = 0.6, 0.35, 3.2  # board.js's resting pose and perspective
_RADIUS = 19.0


def _project() -> tuple[str, str]:
    """The wire's front and back lines, as two SVG paths."""
    points = []
    ct, st, cl, sl = math.cos(_TURN), math.sin(_TURN), math.cos(_TILT), math.sin(_TILT)
    for i in range(1, _LAT):
        t = math.pi * i / _LAT
        for j in range(_LON):
            p = 2 * math.pi * j / _LON
            x, y, z = math.sin(t) * math.cos(p), math.cos(t), math.sin(t) * math.sin(p)
            x, z = x * ct + z * st, -x * st + z * ct
            y, z = y * cl - z * sl, y * sl + z * cl
            f = _DEPTH / (_DEPTH + z)
            points.append((SIZE / 2 + x * _RADIUS * f, SIZE / 2 + y * _RADIUS * f, z))
    edges = []
    for i in range(_LAT - 1):
        for j in range(_LON):
            a = i * _LON + j
            edges.append((a, i * _LON + (j + 1) % _LON))
            if i < _LAT - 2:
                edges.append((a, a + _LON))
    front: list[str] = []
    back: list[str] = []
    for a, b in edges:
        (x1, y1, z1), (x2, y2, z2) = points[a], points[b]
        (front if (z1 + z2) / 2 < 0.1 else back).append(f"M{x1:.2f} {y1:.2f}L{x2:.2f} {y2:.2f}")
    return "".join(front), "".join(back)


_FRONT, _BACK = _project()
# The eyes, at board.js's spacing and shape for this radius.
_EYE_X = 34 / 230 * _RADIUS * 1.15
_EYE_W, _EYE_H = 18 / 230 * _RADIUS * 1.7, 48 / 230 * _RADIUS * 1.5  # bolder when small
_EYES = "".join(
    f'<circle class="hm-light" cx="{SIZE / 2 + d:.2f}" cy="{SIZE / 2}" r="{_EYE_X * 2.1:.2f}"/>'
    for d in (-_EYE_X, _EYE_X)
) + "".join(
    f'<rect class="hm-eye" x="{SIZE / 2 + d - _EYE_W / 2:.2f}" y="{SIZE / 2 - _EYE_H / 2:.2f}" '
    f'width="{_EYE_W:.2f}" height="{_EYE_H:.2f}" rx="{_EYE_W / 2:.2f}"/>'
    for d in (-_EYE_X, _EYE_X)
)

# The eyes' light, once per page in the sprite: Hugo's blue, and amber while it waits on you.
LIGHTS = (
    '<radialGradient id="hm-blue"><stop offset="0" stop-color="#e1f5ff" stop-opacity=".9"/>'
    '<stop offset=".35" stop-color="#7cc4ef" stop-opacity=".45"/>'
    '<stop offset="1" stop-color="#7cc4ef" stop-opacity="0"/></radialGradient>'
    '<radialGradient id="hm-amber"><stop offset="0" stop-color="#fff0dc" stop-opacity=".9"/>'
    '<stop offset=".35" stop-color="#e5b383" stop-opacity=".5"/>'
    '<stop offset="1" stop-color="#e5b383" stop-opacity="0"/></radialGradient>'
)


def hugo_mark(mood: str = "idle", *, cls: str = "") -> str:
    """Hugo small, in a state code chose. `cls` sizes it where it stands."""
    if mood not in MOODS:
        raise ValueError(f"unknown mood {mood!r}")
    extra = f" {cls}" if cls else ""
    return (
        f'<svg class="hm {mood}{extra}" viewBox="0 0 {SIZE} {SIZE}" aria-hidden="true">'
        f'<path class="hm-back" d="{_BACK}"/><path class="hm-front" d="{_FRONT}"/>'
        f'<g class="hm-eyes">{_EYES}</g></svg>'
    )


__all__ = ["LIGHTS", "MOODS", "hugo_mark"]
