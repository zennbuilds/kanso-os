# Kanso OS product roadmap

Build a cohesive, functional desktop (**Kanso OS**) for technical and nontechnical users.
Development remains private while the first public preview is prepared.
Eventual ISO distribution is planned separately. This is the product plan;
`RECOVERY.md` records local incidents and the VM guide records lab limitations.

## Established foundation

- A native Settings window with direct service controls for network, Bluetooth,
  sound, displays, appearance, keyboard/mouse, power, notifications, and default
  apps, plus device information.
- Tracked desktop preferences with a reverse-arrow restore action and explicit
  shared defaults. Passwords, network profiles, and location stay local.
- Timed display confirmation with independent crash recovery.
- Editable keyboard shortcuts derived from tracked Hyprland/Hyprshell config,
  with conflict checks and restore defaults.
- Shared login/startup palette, custom background color, animated system screens,
  password-first login and filtering of unavailable sessions.
- Hardware-aware charging controls with smart and user-selected limits.
- Preferred-mode fallback for displays without a named profile.
- Internal versions/release notes, a source map and shared development commands.
- An isolated strict check environment and hosted CI workflow prepared for a
  private repository; it has no publishing/deployment job.
- Versioned preferences with lossless legacy migration and original backups.
- Native Agent access with a pinned local Cua Driver, shared CLI/MCP lifecycle,
  machine-local consent and revocation. Accessibility actions and native capture
  are available; raw Hyprland input awaits a compatible plugin profile.
- Boot-image setup discovers and validates installed kernel presets, including
  ordinary single-kernel installations.
- The application, tests and lab are in a local private development checkpoint;
  strict checks passed from a separate clean clone of that source.

## Next: product reliability

1. Connect the reviewed local work to an authorized private development
   repository when ready. Nothing has been pushed by the foundation work.
2. Exercise the checks in that private CI repository and require them
   for integration. Add a disposable native desktop CI lane when compatible
   KVM/render infrastructure exists; retain explicit local native acceptance now.
3. Rehearse version-to-version upgrades with edited tracked preferences,
   shortcuts and themes. Define merge/recovery behavior before implementing a
   general updater. Existing helper receipts are component recovery, not a
   complete product rollback.
4. Add first-run guidance for keyboard layout, displays, discoverable controls
   and unavailable dependencies. Validate without this chat or the maintainer's
   machine configuration.
5. Generalize remaining monitor/thermal/battery assumptions by detected
   capabilities. Establish representative GPU, laptop/desktop and radio coverage;
   distinguish fixture, virtual and physical evidence.
6. Resolve Hyprshell preview-alpha distribution so installation does not require
   a lengthy local build. Record dependency provenance and compatibility.
7. Add an ownership-aware uninstall path and rehearse clean/repeat installation.

## Coordinated technical work

- Continue validating the Lua configuration upgrade with customized shortcuts,
  local themes and representative hardware as the product evolves.

- Improve page/module boundaries incrementally as features grow. Keep one
  implementation and shared commands across agent harnesses.
- Extend visual acceptance for launcher, login, boot and system actions beyond
  Settings checks. Keep real power-cycle tests separate from routine development.

## Glass windows, shell and Hyprland reuse

- A private native optical material is implemented: owned GTK windows and shell
  surfaces request rounded regions; a pinned Hyprland pass refracts, diffuses and
  lights the live background before native foreground. Settings and menus can
  opt in through a reusable GTK library. A separate private companion repository
  owns the core, with a pinned copy here. See the
  optical report and earlier
  diagnostic proof.
  Exact fidelity and broad hardware acceptance remain to be established.
- Aim for reference-level glass fidelity in Hyprland window materials and our custom
  shell, using the actual live scene behind each material region. Establish the
  visual result first, then optimize measured rendering cost, latency
  and idle activity. Performance remains an acceptance requirement. The
  native feasibility assessment
  records the initial primitives and rights assessment. The subsequent
  optical implementation
  develops the visual material first; measurements guide later refinement.
- Keep the initial scope to compositor window materials and surfaces we own.
  Integration inside third-party applications is future work. Distinguish a
  compositor window treatment from glass controls inside an application; the
  compositor cannot infer those controls from submitted surface pixels.
- Build deep Hyprland integration for glass in tiled windows and their borders,
  replacing the separate gradient outline with one coherent optical frame.
  Carry this integration into the reusable core for other Hyprland users.
- Develop the native Kanso glass shell (`kanso-shell`). Preserve
  workspace controls, window title, media, hardware/status controls, notification
  ownership and device-mode functions before guest replacement validation.
  The bar now has a supervised custom-session default, a native Bar page with
  Sea Glass/Solid/Minimal styles and personal actions, adjustable outlines, icon sizes and separate bar/shell transparency. Direct hardware panels replace
  Settings shortcuts; spring workspace morphs and real attention indicators keep
  occupied/current workspaces visible. Playing media takes the center, while an
  empty workspace leaves it free. Appearance owns blur strength, and concise
  Settings rows and themed battery segments reduce repetitive explanations.
  Configurable glyphs and all desktop palettes now
  apply to the bar. Sea Glass is the current material direction, with frosted grain and colored
  diffuse lighting across the shell; Liquid glass is archived from the pickers. Legacy panel
  adapters have been removed in favor of the native `kanso-shell` binary. Physical resume, wider
  hardware coverage and subjective visual acceptance remain explicit gates.
  The earlier opt-in bar exercises those real adapters; native handoff, notifications,
  idle control and repeated calendar lifecycle have evidence in the
  window/shell report.
  Settings shortcut launches now follow the explicitly enabled renderer, and
  all three groups now share a translucent outer capsule treatment, with one
  common pill around the right-side controls. Complete affected backdrop samples
  and native ordinary-frame rounding have further SUPER/contrast/cropped-capture
  evidence in the render stability report.
  The intermittent host disappearance still needs verification after integration.
  Stationary glass,
  dark/light changes and bright/dark bar captures are recorded in the
  session/readability report.
  The adaptive ink report records
  live foreground adaptation and removal of the static-shell configure loop.
  Transparent preparation and GTK layout synchronization remove the observed
  opaque popup startup flash, with native consecutive frames and bounded
  lifecycle evidence in the materialization report.
  Wider device coverage and the complete shell aesthetic remain open.
  Owned layer closing now uses live material with the foreground snapshot's
  native transform/fade; rapid early close, contrast fallback and cooperative
  renderer removal are validated in the closing report.
  Tiled/floating ordinary window frames now receive equivalent live treatment,
  with early/settled opaque, translucent and explicit-glass native checks in
  the window closing report.
  Whole owned shell layers now explicitly request native spring opening/resize
  and coherent pointer geometry; reduced motion and early-closing pose preservation
  are included, with native input and lifecycle evidence in the
  layer motion report.
  This foundation does not establish reference motion parity or
  complete reversal/popup/touch behavior.
- Treat reference-level motion as a core visual requirement: no glass/foreground
  separation during tiling, focus, resize, workspace and shell interactions;
  responsive optical lighting, fluid transitions and frame-by-frame native
  evidence against the official motion reference. Matching or surpassing that
  smoothness is an unverified acceptance target, not an existing result.
- Maintain a separate reusable repository for the material renderer and Hyprland
  integration, with desktop-specific theme, Settings and shell wiring here.
  Extend the proven renderer/client boundary deliberately. The intended audience
  is Hyprland users across compatible distributions; support depends on declared
  compositor, toolkit and GPU capabilities. Universal Linux/compositor support
  is not a goal. The open-source aim is useful reuse and a visible demonstration
  of the project's quality; naming and the distribution licence remain open.
- Make adoption opt-in, with compatibility checks, readable fallbacks, bounded
  rendering work and a tested disable/removal path. Validate install, upgrade
  and recovery in the VM before host activation; do not promise that an
  in-process compositor extension can never disrupt a session.
- The user subsequently authorized independent style reconstruction after a
  reasonable-confidence assessment, without reverse engineering or copying
  proprietary code. Implement conventional glass optics in our own UI; retain
  provenance and unresolved design/patent questions for distribution review.
  Existing third-party reconstructions are precedents, not legal clearance.
  Development stays private; repository publication and host activation require
  separate authorization.

## Later product work

- Extend the implemented Flex/compiler and portable theme-authoring skill with
  optional prompt-to-palette generation and wallpaper-provider adapters. Retain
  provenance/licensing, preview and the same contrast/render gates. Automatic
  wallpaper search and API-key onboarding are still future work.
- Refine the optional personal companion's motion and character against native
  user feedback. Its local helper, Ollama/command bridge, explicit notes/tone,
  native Speech destination and usage snapshot protocol are implemented. Add
  account-specific usage connectors only against documented provider interfaces;
  the current bridge does not imply connected accounts. TTS is separate work.
- Evolve local plugin API 1 deliberately after real community use. A marketplace,
  publisher verification, distribution/signing and automatic updates remain
  future work; no plugins are bundled by this foundation.
- Add optional per-theme GTK/Kvantum accent packages. The current contract
  already switches GTK/portal mode and Qt palettes while preserving cursor and
  WhiteSur icon shapes.
- Extend input features and add guided backup/restore.
- Evaluate systemd-aware sessions/UWSM with complete dependency/login handling.
- Prepare naming, license/asset provenance, public documentation/gallery and
  contribution workflow when approaching the first public release.
- Evaluate ISO build/install/recovery requirements after the desktop and upgrade
  contracts are reliable. An ISO should reuse the tested product source.

No milestone here promises universal hardware support or a release date.
Record accepted milestones and validation in CHANGELOG.md and docs/validation/.
