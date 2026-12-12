"""Regenerates every brand file from code: the outlined wordmark, icon, hero, social preview, PNGs and ICO,
and copies them into docs/public/brand and webui/app/static/img.

Usage: python branding/build.py <repo root> <Inter variable font .woff2/.ttf>
Needs: pip install fonttools brotli pillow resvg-py   (Inter is SIL OFL; the font file is not vendored here).
"""
import io, sys
from pathlib import Path
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.pens.boundsPen import BoundsPen
import resvg_py
from PIL import Image

ROOT = Path(sys.argv[1]); FONT = sys.argv[2]
INDIGO, LAV, AMBER, INK, NIGHT, PAPER, DEEP = "#3D348B", "#7678ED", "#F7B801", "#1B1B3A", "#15152E", "#F5F3FF", "#241F5C"

def num(v): return ("%.2f" % v).rstrip("0").rstrip(".")
def load(wght):
    f = TTFont(FONT)
    return instancer.instantiateVariableFont(f, {"wght": wght, "opsz": 32})
class Face:
    def __init__(s, wght):
        s.f = load(wght); s.gs = s.f.getGlyphSet(); s.cm = s.f.getBestCmap(); s.upm = s.f["head"].unitsPerEm
        s.adv = s.f["hmtx"]
    def g(s, ch): return s.cm[ord(ch)]
    def bounds(s, ch):
        p = BoundsPen(s.gs); s.gs[s.g(ch)].draw(p); return p.bounds
    def advance(s, ch): return s.adv[s.g(ch)][0]
    def path(s, ch, size, x, base):
        k = size / s.upm
        p = SVGPathPen(s.gs, ntos=num)
        s.gs[s.g(ch)].draw(TransformPen(p, (k, 0, 0, -k, x, base)))
        return p.getCommands()
    def text(s, txt, size, x, base, track=0.0):
        k = size / s.upm; d = []; cx = x
        for ch in txt:
            if ch != " ": d.append(s.path(ch, size, cx, base))
            cx += s.advance(ch) * k + track
        return " ".join(d), cx

# ---- wordmark geometry (font-size 100, baseline y=BASE) -------------------
bold = Face(650); K = 100 / bold.upm; BASE = 100.0; TRACK = -2.0
w = (bold.bounds("l")[2] - bold.bounds("l")[0]) * K            # stem width
nx0, nx1 = bold.bounds("n")[0] * K, bold.bounds("n")[2] * K
xh = bold.bounds("x")[3] * K; ov = (bold.bounds("o")[3] - bold.bounds("x")[3]) * K
r = (nx1 - nx0 - w) / 2; xl = nx0 + w / 2; xr = xl + 2 * r
cy = BASE - ((xh + ov) - w / 2 - r)
arch = f"M{num(xl)} {num(BASE)}V{num(cy)}A{num(r)} {num(r)} 0 0 1 {num(xr)} {num(cy)}V{num(BASE)}"
cx = bold.advance("n") * K + TRACK
letters, cx = bold.text("omina", 100, cx, BASE, TRACK)
rd = 0.66 * w; dot_cx = cx - TRACK + 0.035 * 100 + rd; dot_cy = BASE - rd
top = BASE - max(bold.bounds(c)[3] for c in "omina") * K - 1
vb = (nx0 - 1, top, dot_cx + rd - nx0 + 2, BASE + 2 - top)

def wm_inner(arch_c, text_c, dot_c=AMBER):
    return (f'<path d="{arch}" fill="none" stroke="{arch_c}" stroke-width="{num(w)}"/>'
            f'<path d="{letters}" fill="{text_c}"/><circle cx="{num(dot_cx)}" cy="{num(dot_cy)}" r="{num(rd)}" fill="{dot_c}"/>')
def wordmark(arch_c, text_c, dot_c=AMBER):
    v = " ".join(num(x) for x in vb)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{v}" role="img" aria-label="Nomina"><title>Nomina</title>'
            f'{wm_inner(arch_c, text_c, dot_c)}</svg>\n')

# ---- icon (64 box): arch + node, optically centred -------------------------
def icon_inner(rx=15, tile=INDIGO):
    return (f'<rect width="64" height="64" rx="{rx}" fill="{tile}"/>'
            '<path d="M18 44V30a13 13 0 0 1 26 0v14" fill="none" stroke="#fff" stroke-width="6.5" stroke-linecap="round"/>'
            f'<circle cx="44" cy="44" r="5.5" fill="{AMBER}"/>')
def icon_svg(rx=15):
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" role="img" aria-label="Nomina"><title>Nomina</title>'
            '<!-- The n arch with the DNS root node: flat indigo tile, one amber dot. -->'
            f'{icon_inner(rx)}</svg>\n')

def hero_svg():
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96" width="96" height="96" role="img" aria-label="Nomina"><title>Nomina</title>'
            f'<rect y="5" width="96" height="91" rx="24" fill="{DEEP}"/><rect width="96" height="90" rx="24" fill="{INDIGO}"/>'
            f'<path d="M30 69V47a19.5 19.5 0 0 1 39 0v22" transform="translate(3 4)" fill="none" stroke="{INK}" stroke-opacity=".28" stroke-width="9.75" stroke-linecap="round"/>'
            f'<circle cx="69" cy="69" r="8.25" transform="translate(3 4)" fill="{INK}" fill-opacity=".28"/>'
            '<path d="M27 66V45a19.5 19.5 0 0 1 39 0v21" fill="none" stroke="#fff" stroke-width="9.75" stroke-linecap="round"/>'
            f'<circle cx="66" cy="66" r="8.25" fill="{AMBER}"/></svg>\n')

def social_svg():
    med = Face(500)
    vw = vb[2]; k = 1.95; wm_w = vw * k
    out = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 640" width="1280" height="640">',
           f'<defs><radialGradient id="glow" cx=".5" cy=".5" r=".5"><stop offset="0" stop-color="{INDIGO}" stop-opacity=".7"/><stop offset="1" stop-color="{NIGHT}" stop-opacity="0"/></radialGradient></defs>',
           f'<rect width="1280" height="640" fill="{NIGHT}"/><circle cx="1000" cy="320" r="300" fill="url(#glow)"/>',
           f'<g transform="translate(860 180) scale(4.375)">{icon_inner()}</g>',
           f'<g transform="translate({num(96 - vb[0]*k)} {num(280 - BASE*k)}) scale({k})">{wm_inner(LAV, PAPER)}</g>']
    for txt, y, size, col in [("Authoritative DNS and forwarding", 372, 40, PAPER), ("with a friendly admin panel", 424, 40, PAPER),
                              ("docker compose up -d", 510, 28, "#8E8CB8"), ("nomina.timothestoifl24.dev", 568, 24, "#6F6D99")]:
        d, _ = med.text(txt, size, 96, y, -0.2 if size > 30 else 0)
        out.append(f'<path d="{d}" fill="{col}"/>')
    out.append("</svg>\n"); return "".join(out)

def png(svg, size=None, w=None, h=None):
    kw = {}
    if w: kw["width"] = w
    if h: kw["height"] = h
    return bytes(resvg_py.svg_to_bytes(svg_string=svg, skip_system_fonts=True, **kw))

B = ROOT / "branding"; D = ROOT / "docs/public/brand"; W = ROOT / "webui/app/static/img"
files = {
  B / "icon.svg": icon_svg(), B / "favicon.svg": icon_svg(),
  B / "logo-wordmark-light.svg": wordmark(INDIGO, INK), B / "logo-wordmark-dark.svg": wordmark(LAV, PAPER),
  B / "logo-wordmark-mono.svg": wordmark(INK, INK, INK), B / "logo-wordmark-mono-white.svg": wordmark("#fff", "#fff", "#fff"),
  B / "social-preview.svg": social_svg(), D / "hero.svg": hero_svg(),
}
for p, s in files.items(): p.write_text(s)
(B / "icon-512.png").write_bytes(png(icon_svg(), w=512, h=512))
(B / "apple-touch-icon.png").write_bytes(png(icon_svg(), w=180, h=180))
(B / "social-preview.png").write_bytes(png(social_svg(), w=1280, h=640))
big = Image.open(io.BytesIO(png(icon_svg(), w=256, h=256)))
big.save(B / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)])
# copies
import shutil
for n in ("icon.svg", "favicon.svg", "logo-wordmark-light.svg", "logo-wordmark-dark.svg", "apple-touch-icon.png", "favicon.ico"):
    shutil.copy(B / n, D / n)
shutil.copy(B / "social-preview.png", D / "og-image.png")
for n in ("favicon.svg", "apple-touch-icon.png", "favicon.ico"): shutil.copy(B / n, W / n)
shutil.copy(B / "icon.svg", W / "logo.svg")
print("stem", round(w,2), "xh", round(xh,2), "viewBox", [round(x,1) for x in vb])
