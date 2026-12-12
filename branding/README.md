# Branding

Source of truth for the Nomina mark. Every other copy (web UI, docs
site, README) is generated from or copied out of this directory.

| File | Use |
| --- | --- |
| `icon.svg` | App icon / logo mark, 64×64 viewBox |
| `favicon.svg` | Browser tab icon (same artwork as the icon) |
| `favicon.ico` | 16/32/48 px fallback for browsers without SVG favicons |
| `apple-touch-icon.png` | 180×180 home-screen icon |
| `logo-wordmark-light.svg` / `logo-wordmark-dark.svg` | Mark + name, for light and dark backgrounds |
| `social-preview.png` | 1280×640 GitHub social preview (upload under *Settings → General*) |

## Palette

| Token | Hex | Use |
| --- | --- | --- |
| Primary | `#3D348B` | Buttons, links, active navigation |
| Accent | `#7678ED` | Lighter indigo, gradient start, dark-mode links |
| Highlight | `#F7B801` | Status dot in the mark, highlights |
| Ink | `#1B1B3A` | Sidebar, dark surfaces, text on light |
| Warning | `#F59E0B` | Warnings |
| Danger | `#E11D48` | Destructive actions, errors |

Dark mode uses `#7678ED` as the primary so links clear AA contrast on `#15152E`.

## Type

- **Inter** for interface text (400/500/600/700)
- **JetBrains Mono** for record names, record content and keys

Both are SIL Open Font License and vendored into the image; nothing loads from a CDN.

## Rendering the PNG/ICO files

No local toolchain needed — run `./render.sh`, which uses a throwaway container.
