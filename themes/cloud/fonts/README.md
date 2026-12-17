# Bundled theme fonts

Unmodified font binaries, downloaded 2026-11-25 from Google Fonts.
Upstream license text is retained beside each family. Both families are under
SIL Open Font License 1.1, which permits bundling/redistribution with software
when copyright notices and the license are retained, but not selling the font
files by themselves. Keep the fonts under the OFL; the project's undecided
artwork/product license does not replace these terms.

- Fraunces: Undercase Type / The Fraunces Project Authors.
  [Upstream](https://github.com/google/fonts/tree/main/ofl/fraunces).
  Keep `fraunces/OFL.txt` with the font. Variable axes: SOFT, WONK, opsz, wght.
- Plus Jakarta Sans: Tokotype / The Plus Jakarta Sans Project Authors.
  [Upstream](https://github.com/google/fonts/tree/main/ofl/plusjakartasans).
  Keep `plus-jakarta-sans/OFL.txt` with the font. Variable weight, unmodified
  outlines.

Owned GTK processes register the theme fonts privately through
`scripts/shell_typography.py`. The shared login, lock and ambient clock renderer
reads the bundled font files directly. Cloud Ink uses Fraunces for its clock.

Downloaded TTF SHA-256:

- `fraunces/Fraunces[SOFT,WONK,opsz,wght].ttf`: `177ff6c0f14e5550a3c624247cd1189611d4eb65d000b14944c63d967958abbb`
- `plus-jakarta-sans/PlusJakartaSans[wght].ttf`: `89b3fb38aa0d275d7a731d0d817a4f1622b316b4d7fbdedcf02ee9099ff68bc8`
