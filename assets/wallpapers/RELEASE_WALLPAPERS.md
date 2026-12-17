# Release wallpaper artwork

For current delivery hashes see [the 4K inventory](quality.csv).
The export methods and delivery hashes below describe earlier versions.

The first collection was generated on 2026-12-01 with OpenAI's built-in image
generation tool. The tool did not report the model version. Base images
used text only. Each lighting edit used only the base generated in this
task as its direct image input, as requested in the art brief. Existing
wallpaper files were not submitted as references.

The unchanged 1672 × 941 PNG masters are retained in the local
`release-wallpapers/native/` artifact directory outside the checkout.
The gallery files are 3840 × 2160 RGB PNGs. Each was center-cropped to
1664 × 936 for exact 16:9 and resized with Pillow's Lanczos filter.
A 4K file contains the resampled native detail. The hashes below identify
the gallery image and its corresponding master.

The intended display ratio is 16:9. In review, 16:10 preserved the main
subject of each pair. The outer chrome ring and some Sea Glass stones
were clipped at 4:3, and 21:9 cut off much of the Flex ribbon and the
lowest Tidal stones. Both Flex lines fit at 4:3. Thumbnail, grayscale
and native-detail review showed distinct stone textures and readable
glass silhouettes. The updated Sea Glass pair leaves more space for
desktop windows above its curved arrangement.

In the Hyprland lab, theme switching selected the intended image in both
modes for Sea Glass and all three Catppuccin variants. The Flex Settings
button installed the starter pair, which followed appearance changes.
The Sea Glass day and night images were also reviewed behind Settings.

Release license is undecided. The provider terms were checked on
2026-12-01. The terms applicable to release depend on the account
agreement. [OpenAI Europe Terms of Use](https://openai.com/policies/eu-terms-of-use/)

## Images and exact prompts

### catppuccin-ceramic-dark

- Delivery [`catppuccin-ceramic-dark.png`](catppuccin-ceramic-dark.png) with SHA-256 `a4e935f37418dd81490d710c7c26931b2ed51261ea8f0372bc39f83f2a207a4b`.
- Master `native/catppuccin-ceramic-dark.png` with SHA-256 `aca0d59ccf235ff5f0f4f6aab212bd9406746ea9912612b5094501574247a40f`.
- Text-only generation.

```text
Create an original 16:9 4K (3840x2160) desktop wallpaper for a Catppuccin Linux
desktop theme. Minimalist fine-art 3D still life of smooth matte-ceramic
architectural waves and two softly frosted translucent glass spheres resting on
a velvety deep indigo-plum plane (#1e1e2e / #24273a). Soft studio rim lighting
washes across the lower-right sculptural curves in gentle Catppuccin pastels:
luminous mauve (#cba6f7), warm peach (#fab387), soft lavender (#b4befe), and a
whisper of cool sky blue (#89b4fa). Keep the upper third and left side calm,
spacious, and dark (#1e1e2e fading softly into #181825) so desktop windows and
the top bar read cleanly. Tactile velvet-matte finishes, clean gradients, quiet
and refined, zero clutter. No cats, animals, people, faces, plants, text,
logos, watermarks, or UI. Output the finished wallpaper only.

Use the widest native landscape canvas and compose for a vertically centered 16:9 crop. Deliver one full-bleed wallpaper image, no side-by-side panels, frames, or letterboxing.
```

### catppuccin-ceramic-light

- Delivery [`catppuccin-ceramic-light.png`](catppuccin-ceramic-light.png) with SHA-256 `ac6dadf3842a207743a3e4bdc68f90d05c5e749157deb972660b49e77483dd5e`.
- Master `native/catppuccin-ceramic-light.png` with SHA-256 `edccb42954a41bbce407a39a0d77450705a2cb48cad107b25f5499257c4aa75e`.
- Edit input `native/catppuccin-ceramic-dark.png` with SHA-256 `aca0d59ccf235ff5f0f4f6aab212bd9406746ea9912612b5094501574247a40f`.

```text
Edit the generated Catppuccin wallpaper into its matching bright daylight
Catppuccin Latte variant. Preserve the exact same ceramic wave geometry, frosted
spheres, camera angle, and framing. Shift the entire lighting and atmosphere to
soft warm morning daylight: airy cream-porcelain backdrop (#eff1f5 fading to
#e6e9ef), matte alabaster ceramic curves with subtle lavender-violet (#8839ef),
soft sapphire blue (#1e66f5), and warm apricot-rosewater (#dc8a78) refracted
caustics along the lower-right glass spheres. Keep the upper third and left
calm, bright, and clean for dark text. No living beings, text, logos, or UI.

Use the widest native landscape canvas and compose for a vertically centered 16:9 crop. Deliver one full-bleed wallpaper image, no side-by-side panels, frames, or letterboxing.
```

### flex-onboarding-dark

- Delivery [`flex-onboarding-dark.png`](flex-onboarding-dark.png) with SHA-256 `39fd381e67dd922496dcc1dfc2d70e9fc4ffcaabdd52b1e91859f1775f67db67`.
- Master `native/flex-onboarding-dark.png` with SHA-256 `0ed8c31092ef5a1e5fd8bd50f6f29c3b4ca1101ef098ab40257b6bdf92458767`.
- Text-only generation.

```text
Create an original 16:9 4K (3840x2160) minimalist editorial desktop wallpaper
for "Flex", a theme that automatically adapts all OS colors to the user's
wallpaper. Deep matte obsidian-charcoal studio canvas (#121318) with a single
graceful, out-of-focus soft prismatic light ribbon curving gently along the
bottom edge (subtle glass-refraction hues of cyan, violet, amber, and rose,
restrained and atmospheric). Centered cleanly in the middle third with generous
negative space around it, render crisp, minimalist geometric sans-serif
typography in soft off-white (#f0f2f6):
  Line 1 (medium weight, clean, uncrowded):  Press Super + W to choose your wallpaper
  Line 2 (smaller, muted light grey, subtle): Flex adapts your desktop colors to any image.
No extra icons, buttons, mockups, borders, logos, or clutter. Crisp legible
spelling, clean kerning, ultra-refined modern OS aesthetic.

Set the headline on one line and the subtitle on the next. Keep both lines accurately spelled, centered and far from the bottom ribbon. The ribbon is a soft, wide sweep of refracted light confined to the lowest fifth.

Use the widest native landscape canvas and compose for a vertically centered 16:9 crop. Deliver one full-bleed wallpaper image, no side-by-side panels, frames, or letterboxing.
```

### flex-onboarding-light

- Delivery [`flex-onboarding-light.png`](flex-onboarding-light.png) with SHA-256 `44078b769b0913e0c44f7e8c96bb9afdaa5614c4eb9d8ad983c14df844846fa9`.
- Master `native/flex-onboarding-light.png` with SHA-256 `a67bace54cb7a94f5df3002723772fecb795f17195be27f4942856ead9188672`.
- Edit input `native/flex-onboarding-dark.png` with SHA-256 `0ed8c31092ef5a1e5fd8bd50f6f29c3b4ca1101ef098ab40257b6bdf92458767`.

```text
Edit the generated Flex wallpaper into its matching Light Mode variant. Preserve
the exact layout, subtle bottom prismatic glass-refraction ribbon, and exact
typography placement and spelling:
  Line 1:  Press Super + W to choose your wallpaper
  Line 2:  Flex adapts your desktop colors to any image.
Change the backdrop to a calm, warm matte alabaster paper canvas (#f2f3f7),
soften the bottom prismatic light ribbon into delicate pastel refraction, and
render the typography in crisp deep charcoal (#181a20) with muted slate grey
for Line 2. Clean, airy, high contrast, no extra UI or logos.

Set the headline on one line and the subtitle on the next. Keep both lines accurately spelled, centered and far from the bottom ribbon. The ribbon is a soft, wide sweep of refracted light confined to the lowest fifth.

Use the widest native landscape canvas and compose for a vertically centered 16:9 crop. Deliver one full-bleed wallpaper image, no side-by-side panels, frames, or letterboxing.
```

### y2k-orbital-v2-dark

- Delivery [`y2k-orbital-v2-dark.png`](y2k-orbital-v2-dark.png) with SHA-256 `ccd4d45599ea2b790ebc11a3ae238909bcba3932dbbc5b6024d4a1971a171b4d`.
- Master `native/y2k-orbital-v2-dark.png` with SHA-256 `950ebf4b2d1ce3bd9f975ccd16750fbaa499b61720fd4af21bc3533dbf4ad422`.
- Text-only generation.

```text
Create an original 16:9 4K (3840x2160) Y2K futurism abstract desktop wallpaper.
Early-2000s digital-future sculpture: a polished liquid-chrome elliptical
orbital ring intersecting translucent icy-cyan acrylic arcs with delicate
violet iridescence, floating over a deep midnight-navy-to-cobalt atmosphere
with a subtle luminous horizon line. Concentrate the sculptural forms across
the lower and right-center area, leaving generous calm dark negative space
across the upper third and left side for desktop windows. Cool luminous studio
highlights, crisp silver specular edges, clean high-end 3D render gradients, no
visual clutter. No living beings, people, animals, plants, faces, text, logos,
watermarks, star fields, dense grids, or UI mockups.

Use the widest native landscape canvas and compose for a vertically centered 16:9 crop. Deliver one full-bleed wallpaper image, no side-by-side panels, frames, or letterboxing.
```

### y2k-orbital-v2-light

- Delivery [`y2k-orbital-v2-light.png`](y2k-orbital-v2-light.png) with SHA-256 `59cf5a5ab66a934093e97ba4c7b6c4d1bbeee382dc81cd3a017256bc8fa45314`.
- Master `native/y2k-orbital-v2-light.png` with SHA-256 `b786ba0ac392c649214b46ca0fa240ff009cce87477c397a7f26d68229f49539`.
- Edit input `native/y2k-orbital-v2-dark.png` with SHA-256 `950ebf4b2d1ce3bd9f975ccd16750fbaa499b61720fd4af21bc3533dbf4ad422`.

```text
Edit the generated Y2K orbital wallpaper into a bright daylight variant while
preserving the exact orbital sculpture, camera angle, silhouettes, and
placement. Transform the sky and reflections to pearl-white and pale icy sky
blue with a soft luminous daylight horizon, mirror-polished bright silver
chrome, crystal-clear cyan acrylic arcs, and faint lavender iridescence. Keep
calm airy negative space across the upper third and left. No sun disk, no
living beings, no text, logos, watermarks, or UI.

Use the widest native landscape canvas and compose for a vertically centered 16:9 crop. Deliver one full-bleed wallpaper image, no side-by-side panels, frames, or letterboxing.
```

### sea-glass-coastal-dark

- Delivery [`sea-glass-coastal-dark.png`](sea-glass-coastal-dark.png) with SHA-256 `7f2734a15f5195fbfea1047e57024f9a8147ce83ed5465878e413d44d22661a1`.
- Master `native/sea-glass-coastal-dark.png` with SHA-256 `fdbb0d959eba8e586566f0c564a8c8b14ed65c35cf11cd15ac656bb2eb89e3ad`.
- Edit input `native/sea-glass-coastal-light.png` with SHA-256 `99211d6629157c9d23b5d15d4b1c5d4b649fc54b53ebeae99c47644082b7ac65`.

```text
Edit the generated Sea Glass wallpaper into its matching twilight/moonlit Dark
Mode variant while preserving the exact curved sea-glass pebble arrangement,
camera angle, and composition. Transform the pale limestone shore into smooth
deep-teal wet coastal slate (#0e2024 / #132c31) under cool silver moonlight and
soft underwater bioluminescent rim light from behind the pebbles. The frosted
sea-glass stones glow softly from within in deep luminous jade, aqua cyan,
cobalt, and muted warm amber, casting subtle colored caustic reflections onto
the dark wet stone. Keep the upper left calm, velvety dark sea-teal for crisp
white desktop typography. No living beings, text, logos, watermarks, or UI.

Use the widest native landscape canvas and compose for a vertically centered 16:9 crop. Deliver one full-bleed wallpaper image, no side-by-side panels, frames, or letterboxing.
```

### sea-glass-coastal-light

- Delivery [`sea-glass-coastal-light.png`](sea-glass-coastal-light.png) with SHA-256 `3594ba84c9fb3b2540f31e72143d9ccf2ef3bbd8fdc46d4820fcd3042a202639`.
- Master `native/sea-glass-coastal-light.png` with SHA-256 `99211d6629157c9d23b5d15d4b1c5d4b649fc54b53ebeae99c47644082b7ac65`.
- Text-only generation.

```text
Create an original photorealistic 16:9 4K (3840x2160) desktop wallpaper for a
Sea Glass desktop theme using a sweeping low-angle macro horizon composition
(NOT a flat top-down grid). Along a graceful diagonal drift across the lower
right foreground, arrange a natural curved cluster of smooth, frosted tumbled
sea-glass pebbles in luminous aqua cyan, jade mint green, deep cobalt blue,
warm honey amber, and frosted milky clear resting on fine pale ivory-limestone
sand. Warm low late-afternoon sunlight shines through the frosted translucent
pebbles from the upper left, casting brilliant colored caustic light pools and
soft long teal-grey shadows across the smooth pale surface. Shallow depth of
field gently softens the far edge into a wide, serene sunlit ivory-and-mist
upper-left negative space ideal for desktop windows and the top bar. Tactile
matte frosted glass texture with tiny micro-pitting and softened organic edges.
No sharp manufactured glass, no people, animals, plants, text, logos, or UI.

Use the widest native landscape canvas and compose for a vertically centered 16:9 crop. Deliver one full-bleed wallpaper image, no side-by-side panels, frames, or letterboxing.
```

### sea-glass-tidal-dark

- Delivery [`sea-glass-tidal-dark.png`](sea-glass-tidal-dark.png) with SHA-256 `9251992ffc58f7ae19805e57ed156fe6643733fe2e18a7b2dc7064dc859c5c34`.
- Master `native/sea-glass-tidal-dark.png` with SHA-256 `1e2bd6cf1efffb5ec4091b4379e69844197adb9bc9564d089a0715a78a3ac4ef`.
- Edit input `native/sea-glass-tidal-light.png` with SHA-256 `752e0acd6ea60e5c710a7f8466d356c497254d036fbe681b4102ac89d2fc524e`.

```text
Relight the attached near-overhead Sea Glass wallpaper into its matching twilight mode, one full-bleed 16:9 landscape image at the highest native resolution. Preserve the exact camera, framing, shape and placement of every pebble, and the negative space. Change only surface appearance, atmosphere and light. Transform the pale surface into fine-grained dark sea-teal slate with a soft damp sheen. Let gentle cool silver light skim from the upper left and reveal the same realistic frost and micro-pitting. Retain the distinct jade and aqua, cobalt, muted honey amber and milky-clear stones. Concentrate subtle color and light in small caustics immediately next to each pebble. Keep the forms readable without loud neon or long streaks. Keep the upper half and left third velvety, continuous and quiet for a top bar and windows. Keep the frame free of text, logos, living beings or UI. Do not add a horizon, objects or change the composition.
```

### sea-glass-tidal-light

- Delivery [`sea-glass-tidal-light.png`](sea-glass-tidal-light.png) with SHA-256 `3ce391189116f8f95ff4af8ccd914a06b3d82a35d5bfa082ee2510ebd41bc8e4`.
- Master `native/sea-glass-tidal-light.png` with SHA-256 `752e0acd6ea60e5c710a7f8466d356c497254d036fbe681b4102ac89d2fc524e`.
- Text-only generation.

```text
Create a photoreal original 16:9 desktop wallpaper, requested 3840×2160 or the highest native widescreen size, full bleed. This is a new top-down composition based on the idea of frosted sea glass. Use a near-overhead camera (about 80 degrees down, with no visible horizon). Frame a large, pale, finely grained ivory limestone or firmly packed sand surface. Place one loose crescent of seven or eight tumbled sea-glass pieces across the lower-right half, in the rhythm of a small receding tide deposit. Use distinct smooth, asymmetrical, wave-worn silhouettes at a modest scale. Group the larger aqua and jade pieces with a small cobalt, a honey amber accent and a little milky clear glass. Keep all main pieces comfortably inside the frame. Let the upper half and left third breathe with a broad uninterrupted field of soft warm ivory and a delicate tonal drift. Low, raking late-afternoon light comes from upper left. It reveals tiny realistic pits and shallow scratches in the frosted glass, soft contact shadows and small luminous colored caustics on the sand. The upper area stays even and quiet under a desktop top bar. Make it feel like an intimate fine-art coastal photograph with believable translucency, quiet hierarchy and enough detail to reward a close look. No beach props, surf, shells, text, frame, branding, living beings or user interface. Deliver one wallpaper image.
```

## Sea Glass Platform

The new light and dark defaults were generated on 2026-12-05 using OpenAI's
built-in image generation tool. The tool did not report the model version.
The untouched masters are retained in the private image generation artifact
store. Each 1672 × 941 PNG master was center-cropped to 1664 × 936 and resized
to 3840 × 2160 with ImageMagick's Lanczos filter. The gallery delivers 8-bit RGB
PNGs. Both Platform edits use only the corresponding original Tidal wallpaper from
this collection, as requested by the project owner.

The release license is undecided. The [OpenAI Europe Terms of Use](https://openai.com/policies/eu-terms-of-use/)
were reviewed on 2026-12-05. The terms applicable to release depend on the
account agreement.

Thumbnail, grayscale, and center-cover review confirmed that both modes
retain the full stone arrangement at 16:9 and 16:10, with quiet space along the
upper edge and left side. A centered 21:9 crop cuts into the lowest stones.
These files are composed for standard landscape displays. GTK picker checks
and read-only theme switcher runs verified the defaults.

### sea-glass-platform-light

- Delivery [`sea-glass-platform-light.png`](sea-glass-platform-light.png) with SHA-256 `f2667109e7e1bd97b151a6c50b920d134ca6a117e38059f5304ba3131f3b3666`.
- Master `exec-f71072ff-00c1-418e-accc-6086ce2b6980.png` with SHA-256 `45655d8c951ad4839b7accbe10302f899e7b5f748cb1e8eb033b3b1d055065ec`.
- Edit target `sea-glass-tidal-light.png` with SHA-256 `3ce391189116f8f95ff4af8ccd914a06b3d82a35d5bfa082ee2510ebd41bc8e4`.

```text
Use case: precise-object-edit. Asset type: original full-bleed 16:9 desktop wallpaper. Image 1 is the only edit target. Replace only the rough sandy or slate tabletop in the reference with one broad, immaculate satin-glass platform. Preserve the crop, exact near-overhead camera, and every stone's identity, scale, shape, orientation and position. Keep the offset crescent composition and the exact colors, frosted micro-pitting, irregular tumbled shapes, translucent interiors and small colored caustics on the surface beside each stone. Preserve the broad quiet upper-left area. The glass platform extends beyond most edges of the frame. Make the surface unmistakably smooth with a very broad diffuse light reflection and a barely visible edge bevel confined to the far lower-right perimeter if needed. The surface has a subtle satin polish rather than mirror-like duplications. Remove sand grains, mottling, scratches, and rock texture from the platform entirely. The detailed textures belong on the sea glass stones. The stones must cast physically plausible contact shadows and remain the only objects. Output one clean widescreen wallpaper, no border, text, interface, or added props. In this daylight edit, use warm ivory opal glass with just a hint of pearl and a softly lit milk-white underlayer. Preserve the original warm raking sun from upper left, its soft charcoal-teal shadows and small luminous jade, honey and blue reflections beside the glass stones. Avoid a hard highlight stripe across the quiet field.
```

### sea-glass-platform-dark

- Delivery [`sea-glass-platform-dark.png`](sea-glass-platform-dark.png) with SHA-256 `9dbe958075204fd27cc528f4bc29b78717096133d878b0f9fa11ff88854e9ff0`.
- Master `exec-1b334563-eed8-4e37-9e5d-62d5e43f6545.png` with SHA-256 `e457649a8e1bdb051c1a1383845b144d3779c4179898ca5ad2cd8e46910d96b6`.
- Edit target `sea-glass-tidal-dark.png` with SHA-256 `9251992ffc58f7ae19805e57ed156fe6643733fe2e18a7b2dc7064dc859c5c34`.

```text
Use case: precise-object-edit. Asset type: original full-bleed 16:9 desktop wallpaper. Image 1 is the only edit target. Replace only the rough sandy or slate tabletop in the reference with one broad, immaculate satin-glass platform. Preserve the crop, exact near-overhead camera, and every stone's identity, scale, shape, orientation and position. Keep the offset crescent composition and the exact colors, frosted micro-pitting, irregular tumbled shapes, translucent interiors and small colored caustics on the surface beside each stone. Preserve the broad quiet upper-left area. The glass platform extends beyond most edges of the frame. Make the surface unmistakably smooth with a very broad diffuse light reflection and a barely visible edge bevel confined to the far lower-right perimeter if needed. The surface has a subtle satin polish rather than mirror-like duplications. Remove sand grains, mottling, scratches, and rock texture from the platform entirely. The detailed textures belong on the sea glass stones. The stones must cast physically plausible contact shadows and remain the only objects. Output one clean widescreen wallpaper, no border, text, interface, or added props. In this twilight edit, use dark smoked petrol-blue glass over a softly lit sea-teal underlayer. Preserve the original cool silver illumination from upper left and the quiet deep blue shadow values. Keep the colors readable in the stones and in the small colored caustics. Avoid a hard highlight stripe across the quiet field.
```


## Catppuccin Terraces and Balcony

The three light and dark pairs were developed on 2026-12-05 using OpenAI's built-in
image generation tool. The tool did not report the model version. The original
masters are retained in the private image generation artifact store.

The attached architecture image informed the written description of the pink
clouds, blue-hour atmosphere, and sparse architecture. The initial Terraces and
Balcony prompts were text-only. Each surface or lighting edit took only its
listed generated master as an explicit image input. The first Balcony drafts
included flower pots. The final gallery assets in both modes of all three variants
use only inanimate subjects and materials.

The gallery files are 3840 × 2160 RGB PNGs. Each master, 1671 or 1672 × 941, was
center-cropped to 1664 × 936 for exact 16:9 and resized using ImageMagick's
Lanczos filter. The release license is undecided. The
[OpenAI Europe Terms of Use](https://openai.com/policies/eu-terms-of-use/) were
reviewed on 2026-12-05. The terms applicable to release depend on the account
agreement.

### Original scene prompts

#### terraces-dark base

Text-only generation. Master `exec-02229f94-6ca8-4de8-a3e6-10ba745e4f42.png` with SHA-256 `4554a6890fa27bdf9158bfe197b70ca9a50b8723df24686815ad02cf503895a3`.

Neutral brief SHA-256 `93b43e014754e98c004642331d13f6aa3faa5a96088a73c676ed5451e0a9b106`.

```text
Use case: stylized-concept. Asset type: original architectural landscape for a 16:9 Catppuccin desktop wallpaper.
Create a minimalist, cinematic cityscape at blue hour. The main subject is a low cluster of interlocking warm-gray concrete terraces, with one tall slim volume pierced by three deep vertical slots. View the cluster from a slightly elevated, oblique viewpoint so its staggered terraces recede diagonally from the lower right into the lower center. Use real-looking heavy concrete, elegantly sparse openings, straight lines and broad planes. Keep the structures within the lower two-fifths with some air between the tallest volume and the edges. Give the left two-thirds of the sky generous quiet space, progressing from velvety indigo-plum at the upper left to slate blue and a thin band of soft apricot-violet haze near the far-right horizon. Low off-frame rosy light grazes selected faces. Retain the readable separation of shadowed blue volumes and a few small muted amber window glows. The mood is still and atmospheric with precise architectural geometry. Keep the composition uncluttered at thumbnail size and use very fine restrained surface grain. Straight horizons, coherent perpendiculars, one distinct silhouette. No letters, signs, logos, UI or border. Deliver one full-bleed widescreen image at the highest native landscape resolution, framed for 3840 × 2160 delivery.


Image constraint:
Exclude all living organisms and their recognizable depictions: people, animals, plants, fungi and microorganisms. This includes bodies, faces, silhouettes, reflections, illustrations and sculptures of them. Use only nonliving subjects and materials.
```

#### balcony-light base

Text-only generation. Master `exec-9fcf0dd3-3eaf-4df0-b272-822ee29267f7.png` with SHA-256 `961047f92cf14ca8f0e8c1ca645d1039d4d5e689a0b8ab571ae7e68e72f1fe6c`.

Neutral brief SHA-256 `fd500bc8f24509965281295e323fddfd9ca36796717581beae9019682fbf913b`.

```text
Use case: illustration-story. Asset type: original full-bleed Catppuccin desktop wallpaper in 16:9 landscape.
Paint a colorful pastel neighborhood from the point of view of someone looking out from a high apartment balcony. An empty lavender-painted balcony rail clips the lower-left foreground diagonally, with a thin strip of sill at the edge for perspective. Beyond it an intimate street bends between compact four- and five-story townhouses. Layer varied but plausible facades with peach and mauve plaster, mint-green shutters, periwinkle cornices, soft butter-yellow window trim and muted coral or terracotta roofs. A distinctive sky-blue corner building with curved balconies anchors the center-right. Use gentle aerial perspective, clear hand-drawn contour lines, matte gouache color fills, and confident slightly exaggerated cartoon shapes. Short broad shadows and creamy late-morning sunlight give the architecture solid depth. The palette is varied and colorful at thumbnail scale, with no one giant white highlight. Keep the upper third and upper-left relatively quiet, with a soft pale apricot-to-lilac sky and a few abstract wisps. Group fine building detail mostly in middle and lower bands so the wallpaper still reads behind windows. Bare rail, unoccupied balconies and an empty street. Blank facade surfaces and shopfronts. No text, numbers, logos, border, UI, watermark or other graphic overlay. Deliver one clean widescreen image at the highest native landscape resolution, composed for 3840 × 2160 delivery.


Image constraint:
Exclude all living organisms and their recognizable depictions: people, animals, plants, fungi and microorganisms. This includes bodies, faces, silhouettes, reflections, illustrations and sculptures of them. Use only nonliving subjects and materials.
```

### First-pass edit masters and prompts

#### catppuccin-terraces-dark

- Master `exec-12d75184-4095-4248-b0b9-c8c9cbf84098.png`, SHA-256 `ab346975b1d93ce6007dc307b19399eea82961bc3d07a8d9d93741310dfb62b5`.
- Edit target `exec-02229f94-6ca8-4de8-a3e6-10ba745e4f42.png`, SHA-256 `4554a6890fa27bdf9158bfe197b70ca9a50b8723df24686815ad02cf503895a3`.

Neutral brief SHA-256 `6e72ed5f9a492b16490b2f7dd381ceb2bac1cf6c4d227a4c66d66cf134962613`.

```text
Use case: precise-object-edit. Asset type: original full-bleed Catppuccin Terraces desktop wallpaper, widescreen 16:9.
Image 1 is the only edit target. Keep the concrete buildings, single tall volume with three slots, terraces, oblique composition, crop, windows and their lighting as close as possible to the original. Edit only the blue-hour sky. Add a broad, cinematic bank of soft illuminated dusk clouds sweeping into the upper-right quadrant and curling toward the upper-middle. Give it original billowing geometry with torn, diffuse feathered edges and a graceful taper. A strong but natural salmon-pink rim and dusty rose body catch the last low sun, with subtle lavender-purple shadow layers that blend into the existing dusk blue. A few faint violet wisps below ease the transition. Make it feel like a real bank of richly colored storm clouds viewed from a city at sunset. Leave much of the upper-left and center-left calm deep slate-blue. Keep the large tower silhouette crisp and the full scene unadorned. No text, graphics, interface, frame or watermark. One widescreen wallpaper at the highest native landscape resolution, framed for 3840 × 2160 delivery.


Image constraint:
Exclude all living organisms and their recognizable depictions: people, animals, plants, fungi and microorganisms. This includes bodies, faces, silhouettes, reflections, illustrations and sculptures of them. Use only nonliving subjects and materials.
```

#### catppuccin-terraces-light

- Master `exec-145d0379-eec6-4e76-9134-1c0940e1e1a4.png`, SHA-256 `6c10f454d64ae748171db5b740a8b04fddefb61f71d6d03861c6c038da57dba2`.
- Edit target `exec-12d75184-4095-4248-b0b9-c8c9cbf84098.png`, SHA-256 `ab346975b1d93ce6007dc307b19399eea82961bc3d07a8d9d93741310dfb62b5`.

Neutral brief SHA-256 `fc76b10f67a8de7037d2bff7963091d8d688bc35ba92deead00a968af5c956d2`.

```text
Use case: lighting-weather. Asset type: original full-bleed Catppuccin Terraces light-mode desktop wallpaper, widescreen 16:9.
Image 1 is the only edit target. Relight the revised architectural scene into a clear luminous morning. Lock its composition and keep the exact building and cloud geometry: the three narrow tower slots, every concrete plane and opening, the diagonal terraces, and the large billowing cloud bank sweeping in from the upper-right to the upper-middle with its trailing wisps. Change only sun, surface color and atmospheric exposure. Make the large quiet upper-left sky a pale satin blue-lilac. Give the same cloud bank a full pearl-white body with blush-peach sunlit edges and airy lilac shading beneath. Keep enough contrast between the cloud and sky to read the beautiful feathered cloud shape. Use warm pearl-gray concrete, relaxed slate-lilac shadows and a gentle apricot reflection from the right. Small warm window accents may remain faint. Preserve restrained photographic architectural realism, the original material detail and the full-bleed exact widescreen framing. No new subjects, lettering, signage, logos, border, vignette or interface. One clean widescreen wallpaper at the highest native landscape resolution, framed for 3840 × 2160 delivery.


Image constraint:
Exclude all living organisms and their recognizable depictions: people, animals, plants, fungi and microorganisms. This includes bodies, faces, silhouettes, reflections, illustrations and sculptures of them. Use only nonliving subjects and materials.
```

#### catppuccin-balcony-light

- Master `exec-2639ad7b-e36f-43f5-a41f-f7ab72ca89f5.png`, SHA-256 `8f48faaf9e691b7a0140f9cbd9738644bcce8f8e6fc6ce3583e1cfcb4f2bf30c`.
- Edit target `exec-9fcf0dd3-3eaf-4df0-b272-822ee29267f7.png`, SHA-256 `961047f92cf14ca8f0e8c1ca645d1039d4d5e689a0b8ab571ae7e68e72f1fe6c`.

Neutral brief SHA-256 `cfaff913d95db09cf6d98ca71e89f5d937301892f97a40b98687dee3a433e62d`.

```text
Use case: precise-object-edit. Asset type: original full-bleed Catppuccin Balcony wallpaper in 16:9 landscape.
Image 1 is the only edit target. Keep the lavender foreground balcony rail, viewpoint, quiet sky, street curve and all the colorful townhouse architecture and rooftops. Bring signs of everyday life to the setting through furnishings and a few small potted flowers. Turn the blank ground-floor windows directly beneath the rounded blue corner building into a welcoming coffee shop in the same architectural openings. Add two short lilac-and-cream striped awnings, warm glazing with a visible simple espresso machine and a neat counter stacked with cups, and a tiny hanging sign with a hand-painted cup symbol. Put two small round tables with folded pastel chairs on the pavement against the facade, leaving the street clear. On two existing balconies and at the café doorway, place modest terracotta or painted pots with small coral and lilac flowers. Keep these accents clustered and preserve the original playful hand-drawn, matte gouache style, pale morning sky, and varied pastel facades. To keep the image calm as a wallpaper, leave other shops and the broad layout simple. The cafe and outdoor tables are empty. Organic details are limited to the requested potted flowers and their own leaves. Avoid readable lettering, graphic overlays, interface, border or watermark. Deliver one clean widescreen wallpaper at the highest native landscape resolution.


Image constraint:
Exclude people and animals, including partial bodies, faces, silhouettes, reflections, drawings, sculptures and other recognizable depictions of them. Do not add incidental birds, insects, fish or distant figures.
```

#### catppuccin-balcony-dark

- Master `exec-46056ad5-e273-4c90-bce9-0d3160a00aee.png`, SHA-256 `3a96b937ae826d4b92c24cb9901dee150dafa04b5293c82b5a25864f7fc0fb24`.
- Edit target `exec-2639ad7b-e36f-43f5-a41f-f7ab72ca89f5.png`, SHA-256 `8f48faaf9e691b7a0140f9cbd9738644bcce8f8e6fc6ce3583e1cfcb4f2bf30c`.

Neutral brief SHA-256 `5df636f2c029e8325598c912bd49d0657953c3ddb19a9c11c3aa2ee3c27f7e29`.

```text
Use case: lighting-weather. Asset type: original full-bleed Catppuccin Balcony dark-mode desktop wallpaper, widescreen 16:9.
Image 1 is the only edit target. Relight this exact image just after dusk without altering geometry or the pastel color identities. Keep the high balcony point of view, purple foreground rail, street bend, rounded blue corner facade, every shutter and roof, the striped coffee shop awnings, cup sign, two outdoor tables with folding chairs, all planters and every potted flower in place. The dusk sky is soft deep indigo-plum with a low muted lavender and peach band. We want clear and dramatic evening separation while still feeling colorful. Preserve rich shadowed coral, muted blue, lilac, sage, and golden-cream facade accents. Put warm buttery glow inside the existing coffee shop doors and windows, with restrained light visible on the awnings and a small pool of it on the terrace pavement. Keep the espresso machine, cups, café lighting, chairs and blooming pots readable. A few preexisting apartment windows can glow warmly. The café and balconies are quiet and empty with reflected lamps and architecture only in the glass. Keep the foreground rail and street subdued for dark mode. Preserve the expressive matte hand-painted illustration and the full exact framing. Existing organic detail stays limited to the small potted flowers and their own leaves. Retain the cup symbol with no lettering. No newly added objects, text, overlay, frame or watermark. One widescreen wallpaper at the highest native landscape resolution, framed for 3840 × 2160 delivery.


Image constraint:
Exclude people and animals, including partial bodies, faces, silhouettes, reflections, drawings, sculptures and other recognizable depictions of them. Do not add incidental birds, insects, fish or distant figures.
```

### Previous Terraces and Balcony refinements

The Terraces cloud bank moved to the upper left and became a dense pink mass
with a softly billowing edge. The user-supplied cloud reference informed the
written atmosphere and placement instructions.
Balcony gained ceramic, book, and stationery displays along the remaining
street-level windows left of the café. Ceramic tableware replaced the former
flower pots. Each light and dark pair shares the same updated composition.

The revised masters use the output settings and licensing status described
above. The four gallery files below are the final deliveries. Both sets were
reviewed at 16:9 and with a 16:10 center crop, and the Balcony shopfronts were
checked at native size for incidental subjects. The package and theme dry
runs resolved the final files.

#### catppuccin-terraces-dark

- Master `exec-6ee32383-0c1a-46ff-aade-da4d015a11b9.png`, SHA-256 `ffdc2aada95493702026b93daa683a6dd0bbfcc4b81deb5ed9cc8f6891d59b52`.
- Edit target `exec-834c73ac-e316-4fed-a60c-85003e7c8877.png`, SHA-256 `7d38f3092770b284719b8e40f93053d64d8d9176691a7fd94b5575a5e9d08262`.
- Neutral brief SHA-256 `6785a3301be3087c41fa32eaad04ee4404d4c0f4a07acc9ede382d9f7f5b4fa7`.

```text
Use case: precise-object-edit. Asset type: original full-bleed Catppuccin Terraces wallpaper, landscape 16:9.
Image 1 is the only edit target. Keep the same architecture, windows, deep blue-violet dusk and oblique framing exactly. Rework only the upper-left cloud. It is the low underside of ONE continuous, optically dense blanket of cloud drifting into frame. It fills the entire upper-left corner, with uninterrupted saturated rosy pink touching the top edge across roughly sixty percent of the width and touching the left edge down roughly fifty-five percent of the height. The large interior is mostly the same warm strawberry/salmon pink (#da8298 to #ee98a8), with subtle broad variations and no visible blue gaps or transparent wisps in the body. Think of one thick soft cushion from a real sunset sky, rather than many streaks or several small floating clouds. The personality is in the LOWER EDGE: a natural diagonal transition rising from the left edge toward the top-center, with several broad joined, gently rounded cotton-candy billows. Give those few edge lobes realistic density, slight dusty lavender self-shadowing and a fine softly defocused boundary. Puffs are fused into the main cloud; the interior stays broad, matte, and almost wash-like. Keep the edge clearly legible against the blue-violet sky, with no long brushy wisps, no jagged curls, no intense orange lighting or rim highlights, and no little cloud objects added elsewhere. There is open clean sky to the right of that soft diagonal and over the tower. Preserve the existing pink horizon below it. The scene should look like a quiet realistic dusk photograph of a soft, very dense pink cloud filling the corner. No text, graphics, interface, border or watermark. One widescreen wallpaper at the highest native landscape resolution, framed for 3840 × 2160 delivery.


Image constraint:
Exclude all living organisms and their recognizable depictions: people, animals, plants, fungi and microorganisms. This includes bodies, faces, silhouettes, reflections, illustrations and sculptures of them. Use only nonliving subjects and materials.
```

#### catppuccin-terraces-light

- Master `exec-3e1193be-ccae-460b-b1d0-2d14275bb6d7.png`, SHA-256 `32777c397c3b9edfe13811003197778916de43647e8e52b117560f6fb4dda23c`.
- Edit target `exec-6ee32383-0c1a-46ff-aade-da4d015a11b9.png`, SHA-256 `ffdc2aada95493702026b93daa683a6dd0bbfcc4b81deb5ed9cc8f6891d59b52`.
- Neutral brief SHA-256 `fadd0ed357c895108be693d3e214be7be651de4a2e9d30e67e50a28f9c5b9781`.

```text
Use case: lighting-weather. Asset type: original full-bleed Catppuccin Terraces light-mode wallpaper, widescreen 16:9.
Image 1 is the only edit target. Produce the light companion to this exact architectural wallpaper. Preserve the crop, camera, entire tower and terrace geometry, and the exact large, opaque cloud outline and position. The dense pink cloud completely fills the top-left corner, maintaining the same continuous broad swath of color at the top and left edges, its broad realistic cotton-candy billows only along the low diagonal edge. It must not become wispy, smaller, fragmented, white, or transparent. The same soft diagonal boundary separates that mass from the open sky above the right-hand tower. Change only the light, atmospheric exposure and colors. Use a light, airy periwinkle-lilac morning sky in the OPEN sky area. Give the cloud an unmistakably pink warm strawberry body with subtle peach blush and dusty lilac self-shadowing on the soft cottony lower edge. Keep its body dense and even with no transparent holes or long wisps. Light the geometric buildings in pale pearl concrete, a warm diffuse apricot key and subtle lilac shadows while keeping concrete seams and understated window glow legible. Preserve the realistic, understated photographic look and coherent widescreen layout. No text, graphics, interface, frame or watermark. One widescreen wallpaper at the highest native landscape resolution, framed for 3840 × 2160 delivery.


Image constraint:
Exclude all living organisms and their recognizable depictions: people, animals, plants, fungi and microorganisms. This includes bodies, faces, silhouettes, reflections, illustrations and sculptures of them. Use only nonliving subjects and materials.
```

#### catppuccin-balcony-light

- Master `exec-41d63fcb-020a-4fd1-a934-0fda912a05dd.png`, SHA-256 `e972e3a03e57ae061101a1b9e52004f6688ac1bb95cd8f8376039bdd5a25f651`.
- Edit target `exec-2639ad7b-e36f-43f5-a41f-f7ab72ca89f5.png`, SHA-256 `8f48faaf9e691b7a0140f9cbd9738644bcce8f8e6fc6ce3583e1cfcb4f2bf30c`.
- Neutral brief SHA-256 `fbd3731e73210fbabf4c286fd07bab633dc8750f899df303289e5f05e3dec31e`.

```text
Use case: precise-object-edit. Asset type: original full-bleed Catppuccin Balcony wallpaper, widescreen 16:9 landscape.
Image 1 is the only edit target. Preserve its pastel architecture, exact balcony viewpoint, violet rail, street bend, crisp illustrative linework, lighting and the existing coffee shop with lilac striped awnings, cup symbol, tables, chairs and espresso machine. Fill in the remaining blank STREET-LEVEL storefront windows immediately LEFT of the café, continuing along the inner curve and through the small windows farther down that side. Keep their original shapes and positions. Create a visually coherent row of small independent shops: the closest empty windows show a compact ceramics shop with stacked dishes and pitchers on shelves, the next show a book and stationery display with upright books, colored paper and small desk lamps. Farther left and in the distant storefronts, use simple display shelves, hanging lamps, rail curtains and a few geometric packages discernible through the glass. Use understated window frames and tasteful colored awnings if helpful. Keep the shopfronts visually varied and warm while the original coffee shop remains the brightest focal point. Remove all potted flowers and all foliage everywhere in the scene, including the two upper balconies, by the coffee shop door, and on both outside tables. Use an empty geometric ceramic vase or a neatly folded towel as minor accents in the same locations, with no branches, flowers or organic ornament. Keep every interior and the street unoccupied. Keep displays free of figures or imagery on packaging or book covers. Use blank shop signs or simple abstract geometric marks, with the original plain cup symbol retained. One full-bleed widescreen wallpaper at the highest native landscape resolution. No typography, frame, interface or watermark.


Image constraint:
Exclude all living organisms and their recognizable depictions: people, animals, plants, fungi and microorganisms. This includes bodies, faces, silhouettes, reflections, illustrations and sculptures of them. Use only nonliving subjects and materials.
```

#### catppuccin-balcony-dark

- Master `exec-9b7b5f00-f367-486b-b632-f2182b8c3a34.png`, SHA-256 `a47415220e1f1348de4408837be86d514f2d5572f29c78aa24d3d41d5d48c10b`.
- Edit target `exec-41d63fcb-020a-4fd1-a934-0fda912a05dd.png`, SHA-256 `e972e3a03e57ae061101a1b9e52004f6688ac1bb95cd8f8376039bdd5a25f651`.
- Neutral brief SHA-256 `442580d36b54ab2807ec88dc7843470f56a813d8f00aa32ff761e38fe7b865e1`.

```text
Use case: lighting-weather. Asset type: original full-bleed Catppuccin Balcony dark-mode wallpaper, widescreen 16:9.
Image 1 is the only edit target. Relight this exact revised illustration for a quiet evening. Lock the camera, crop, rail, rooftops, pastel buildings, street curve and all existing display details. Preserve the full continuous row of shop windows on the LEFT of the corner café, including the ceramics, book and stationery displays, shades, awnings, geometric emblems and contents on shelves. Preserve the original café with its striped awnings, cup sign, cups, espresso machine, two empty outdoor tables and unliving ceramic accents. No plants or flowers anywhere. Change illumination and colors only: a soft dark indigo-plum sky graded into muted violet and a low dusty peach strip on the horizon, deep violet street shadows and distinctly muted coral, periwinkle, yellow and lavender facades. Add warm gentle honey light only within existing street-level display windows and the café, with the café subtly brighter than its neighbors. Let a couple of existing apartment windows reflect warm room light. The empty interiors contain exactly the existing merchandise, inanimate objects and small lamps. Keep the same gentle gouache illustration, clean contours and exact 16:9 composition. Outdoor glass and reflections show only the architecture, merchandise and lighting. No added subject, lettering, interface, frame or watermark. One widescreen wallpaper at the highest native landscape resolution, framed for 3840 × 2160 delivery.


Image constraint:
Exclude all living organisms and their recognizable depictions: people, animals, plants, fungi and microorganisms. This includes bodies, faces, silhouettes, reflections, illustrations and sculptures of them. Use only nonliving subjects and materials.
```

### Terraces cloud placement study

The initial upper-left placement master `exec-834c73ac-e316-4fed-a60c-85003e7c8877.png` has SHA-256 `7d38f3092770b284719b8e40f93053d64d8d9176691a7fd94b5575a5e9d08262`. Its edit target was the first-pass Terraces dark master. It is the only explicit input to the final cloud-density edit.

```text
Use case: precise-object-edit. Asset type: original full-bleed Catppuccin Terraces desktop wallpaper, widescreen 16:9.
Image 1 is the only edit target. Preserve all original architecture, concrete details, tower, terraces, warm window placements, oblique camera, framing and building lighting with great fidelity. Change only the cloud placement, shape and shading. Clear the upper-right sky back to deep dusty blue-violet and subdued mauve dusk. Place one large soft cotton-candy pink cloud bank entering from the TOP LEFT corner, cropped across the top and left edges, its broad feathered underside gently sloping upward from the left edge toward the upper-middle. Let it taper and dissolve softly before it reaches the upper-right half. Fill it with softly blended rosy pink, salmon-pink and muted lilac shadow veils, with subtle slow-changing texture and diffused light spread through the cloud body. Aim for a wide, velvety, blown-out mass of warm pink sunset cotton, low in contrast within each lobe, with a lightly blurred, feathery silhouette and a few soft billows at its outer edge. No carved individual cauliflower turrets, defined gilded rims, bright white highlights, cinematic sunlight rays or separate dramatic cloud bank. Keep the sky above the right-hand concrete tower open and smoothly shaded. The look is like an atmospheric, understated dusk photograph. The pink comes from dusk light in the cloud. Render the scene full bleed, no frame, letters, text, interface or watermark. One widescreen image at the highest native landscape resolution, framed for 3840 × 2160 delivery.


Image constraint:
Exclude all living organisms and their recognizable depictions: people, animals, plants, fungi and microorganisms. This includes bodies, faces, silhouettes, reflections, illustrations and sculptures of them. Use only nonliving subjects and materials.
```

### Current gallery files

Terraces Clear reuses the original cloudless masters. Terraces Cloudy pulls
back the cloud bank on the right and adds variety along its edge. Balcony
gives the five neighboring storefronts distinct displays. The light Cloudy
and dark Balcony edits use the opposite mode as the composition anchor.

#### terraces-clear-light

- Delivery [`catppuccin-terraces-clear-light.png`](catppuccin-terraces-clear-light.png), SHA-256 `485d218afb40e13ac08f59b7efbfdd8373ff85ac7eed4f8f46781a00bdbccbc2`.
- Master `exec-6f7551c2-cd5e-4dcb-abf3-2f19a1104221.png`, SHA-256 `ec3f82fa9d3f6eb66ffff5a2035b1dc9b5848a1a0cee10efbd872d852ebf407b`.

#### terraces-clear-dark

- Delivery [`catppuccin-terraces-clear-dark.png`](catppuccin-terraces-clear-dark.png), SHA-256 `3567d8a5bb4f47fc26fb0d3ccd246ab77d459ba667c7bf9560e9117c039344eb`.
- Master `exec-02229f94-6ca8-4de8-a3e6-10ba745e4f42.png`, SHA-256 `4554a6890fa27bdf9158bfe197b70ca9a50b8723df24686815ad02cf503895a3`.

#### terraces-cloudy-light

- Delivery [`catppuccin-terraces-cloudy-light.png`](catppuccin-terraces-cloudy-light.png), SHA-256 `078b1906122afc7ac167018c494823108b14c810680b035f6541f82cedd3939e`.
- Master `exec-6e5e321d-fe0a-442a-8184-4d8e1d9ab56c.png`, SHA-256 `b7782209fa459de35c66accf9c75b5e669857356d316ae8ac733da108996f354`.
- Edit target `exec-380e6739-5ce0-4d77-9137-e3dea512031a.png`, SHA-256 `85d8232d72eef3ae7b847f419d621767ed87bd63d4d4c7211e203b6542caa618`.

```text
Use case: lighting-weather. Full-bleed Catppuccin Terraces Cloudy wallpaper, widescreen 16:9.
Image 1 is the only edit target. Relight the exact architecture and cloud into soft morning light, preserving the crop, tower slots, terraces and all contours. Lock the outline of the smaller upper-left pink cloud exactly: preserve its rounded sag at left, shallow notch, smaller irregular billows and the taper ending toward the upper middle. Leave the entire right half of sky open above the tower. Change only exposure and color. Soft periwinkle-lilac morning sky, dusty strawberry and pale peach in the dense cloud, gentle lavender shadows at the varied soft billowing edge, pearl-gray concrete and warm diffuse light. Keep the cloud opaque and pink, and keep the photographic realism. No additional subjects, lettering, interface, frame or watermark.


Image constraint:
Exclude all living organisms and their recognizable depictions: people, animals, plants, fungi and microorganisms. This includes bodies, faces, silhouettes, reflections, illustrations and sculptures of them. Use only nonliving subjects and materials.
```

#### terraces-cloudy-dark

- Delivery [`catppuccin-terraces-cloudy-dark.png`](catppuccin-terraces-cloudy-dark.png), SHA-256 `0451fd9676dd0c9942eef74d3afa4c587b4e8e819f60e9f8271d0a5e26302775`.
- Master `exec-380e6739-5ce0-4d77-9137-e3dea512031a.png`, SHA-256 `85d8232d72eef3ae7b847f419d621767ed87bd63d4d4c7211e203b6542caa618`.
- Edit target `exec-6ee32383-0c1a-46ff-aade-da4d015a11b9.png`, SHA-256 `ffdc2aada95493702026b93daa683a6dd0bbfcc4b81deb5ed9cc8f6891d59b52`.

```text
Use case: precise-object-edit. Full-bleed 16:9 desktop wallpaper.
Image 1 is the only edit target. Keep the existing dusk architecture and framing exactly. Revise only the dense pink cloud filling the top-left corner. Keep its continuous opaque cotton-candy body attached to the top and left edges, its dusty strawberry-pink color and realistic soft texture. Reduce its visible area by about 15 percent relative to the reference, mainly by pulling the rightmost reach noticeably back toward the upper left and raising that portion of its lower edge. Keep its coverage along the far left approximately intact. Give the boundary a more varied natural shape: a broad rounded sag near the left, a soft shallow notch, another smaller irregular billow near the middle, and a short feathered taper toward the top. Vary edge density and give the larger lobes understated lilac self-shadowing and softly layered edges. This is one continuous dense cloud, with an irregular gently defocused edge, in a real photographic sky. Keep ample open blue-violet sky to its right and above the tower. Preserve the existing horizon glow. No text, watermark, UI or border.


Image constraint:
Exclude all living organisms and their recognizable depictions: people, animals, plants, fungi and microorganisms. This includes bodies, faces, silhouettes, reflections, illustrations and sculptures of them. Use only nonliving subjects and materials.
```

#### balcony-light

- Delivery [`catppuccin-balcony-light.png`](catppuccin-balcony-light.png), SHA-256 `cba563db098ecf842ee3fe45588f2caa7e2f5a412f3ae20331747f94bcf63a5e`.
- Master `exec-f94cb7ab-4ada-4046-92f5-8226f3131326.png`, SHA-256 `87ac1803442b93cf2576fd431f334ccf483c701c2a068630318038d341485e1f`.
- Edit target `exec-41d63fcb-020a-4fd1-a934-0fda912a05dd.png`, SHA-256 `e972e3a03e57ae061101a1b9e52004f6688ac1bb95cd8f8376039bdd5a25f651`.

```text
Use case: precise-object-edit. Full-bleed 16:9 Catppuccin Balcony wallpaper.
Image 1 is the only edit target. Keep the exact perspective, pastel architecture, balcony rails, street curve, daylight and the blue corner café with its striped awnings. Redesign only the FIVE street-level storefronts immediately left of the café so they read as distinct businesses. From nearest to farthest left: a kebab counter with a vertical doner spit and a small metal service counter under a terracotta awning, a classic barber with a striped cylindrical barber pole and an empty vintage chair visible through the glass, a bookshop with asymmetrical staggered book shelves, a ceramics shop with large display pitchers and stacks of plates, and a lighting shop with distinct pendant lamps and desk lights. Vary window frames, awning widths, window layout, merchandise, and palette. Make each facade recognizable by its silhouette and objects rather than writing. Make the barber pole clearly an object, and keep the café separate from the other shops. Preserve the compact cartoon gouache style, empty pavement, realistic perspective and quiet sky. No people inside or outside and no human figures or pictures on the barber mirror or shop signs. No foliage, no plants, no animals, no letters, no watermark, no frame or interface.


Image constraint:
Exclude all living organisms and their recognizable depictions: people, animals, plants, fungi and microorganisms. This includes bodies, faces, silhouettes, reflections, illustrations and sculptures of them. Use only nonliving subjects and materials.
```

#### balcony-dark

- Delivery [`catppuccin-balcony-dark.png`](catppuccin-balcony-dark.png), SHA-256 `20376573b5ffb308658fbd1907aa4a0ca63b5c25edbf6a78bda23bda52a60e86`.
- Master `exec-cee5afe5-9e66-4322-ba75-81ec7dd9f4c0.png`, SHA-256 `d785ad3b6f74611ff38bcb51c69bcbd10f93c56857be8860aa4555c99dc6f6d0`.
- Edit target `exec-f94cb7ab-4ada-4046-92f5-8226f3131326.png`, SHA-256 `87ac1803442b93cf2576fd431f334ccf483c701c2a068630318038d341485e1f`.

```text
Use case: lighting-weather. Full-bleed Catppuccin Balcony wallpaper, widescreen 16:9.
Image 1 is the only edit target. Match the exact viewpoint, crop, geometry, objects and linework. Relight the revised scene in soft evening indigo-plum, with a dusky lavender-pink horizon, subtle warm window light and cool purple shadows. Preserve all five distinct shops to the left of the café, including the kebab spit and counter, the barber pole and empty chair, the bookshop shelves, the ceramics, and the pendant lamps. Keep the existing café and empty chairs. Help the storefronts remain legible through restrained pools of honey light and distinct original pastel trim. Keep the neighborhood, mirrors, windows and street unoccupied and preserve their existing objects. No plants, figures, added lettering, UI, border or watermark. Render one widescreen wallpaper.


Image constraint:
Exclude all living organisms and their recognizable depictions: people, animals, plants, fungi and microorganisms. This includes bodies, faces, silhouettes, reflections, illustrations and sculptures of them. Use only nonliving subjects and materials.
```
