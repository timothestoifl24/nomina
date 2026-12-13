# Branding

Source of truth for the Nomina brand. Every other copy (web UI, docs
site, README) is generated from or copied out of this directory.

| File | Use |
| --- | --- |
| `icon.svg` | App icon: the n arch with the amber root node on an indigo tile, 64×64 viewBox |
| `favicon.svg` | Browser tab icon (same artwork as the icon) |
| `favicon.ico` | 16/32/48 px fallback for browsers without SVG favicons |
| `apple-touch-icon.png` | 180×180 home-screen icon |
| `logo-wordmark-light.svg` / `logo-wordmark-dark.svg` | The logo, for light and dark backgrounds: the arch is the first letter, then `omina`, then the amber dot |
| `logo-wordmark-mono.svg` / `logo-wordmark-mono-white.svg` | One-colour logo (ink, white) for badges and print |
| `icon-512.png` | 512×512 icon for registries and stores |
| `social-preview.png` | 1280×640 GitHub social preview (upload under *Settings → General*) |

## The mark

The `n` is an arch with flat feet and the stem weight of the lettering. The
amber dot is the DNS root: the trailing dot of `nomina.`. The icon puts it
at the arch's foot, the logo puts it after the last letter. Amber is used
once per mark and nowhere else in it. The letters in the logo are outlined
paths (Inter at weight 650, SIL Open Font License), so the files render the
same everywhere without the font installed. Below about 14 px use the icon,
not the logo.

## Palette

| Token | Hex | Use |
| --- | --- | --- |
| Primary | `#3D348B` | Buttons, links, active navigation |
| Accent | `#7678ED` | Lighter indigo, the arch on dark backgrounds, dark-mode links |
| Highlight | `#F7B801` | Status dot in the mark, highlights |
| Ink | `#1B1B3A` | Sidebar, dark surfaces, text on light |
| Warning | `#F59E0B` | Warnings |
| Danger | `#E11D48` | Destructive actions, errors |

Dark mode uses `#7678ED` as the primary so links clear AA contrast on `#15152E`.

## Type

- **Inter** for interface text (400/500/600/700)
- **JetBrains Mono** for record names, record content and keys

Both are SIL Open Font License and vendored into the image; nothing loads from a CDN.

## Regenerating everything

`python branding/build.py <repo root> <Inter variable font>` rebuilds the SVGs, PNGs
and ICO from code and refreshes the copies in `docs/public/brand` and
`webui/app/static/img` (dependencies are listed at the top of the script).

## Rendering the PNG/ICO files

No local toolchain needed — run `./render.sh`, which uses a throwaway container.
