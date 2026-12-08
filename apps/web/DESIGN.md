# Policy desk: design notes

Screen mode: **product** (an employee operates it to get a sourced answer). Main task: ask a policy
question and check the exact passage that backs the answer before acting on it.

## Concept
An audit workpaper: every statement carries a cross-reference, and the reviewer can pull the
referenced document and see the line marked in highlighter. The world lends typography, palette,
density and one signature movement; layout and controls stay the familiar chat + sources pattern.

Candidates considered (from the world of compliance and records work):
1. **Audit workpaper** (chosen): tick marks and cross-references map one to one onto citations and
   confidence; reads as professional, not decorative.
2. Annotated statute book with marginal notes: strong for citations, but heavy serif pages slow a tool.
3. Library call slip at the reference desk: charming, drifts toward the literal and cartoonish.
4. Evidence binder with coloured tab dividers: tabs fight the conversation for attention.
5. Redline / track-changes document: implies editing, which the product does not do.
6. Court exhibit stickers ("Exhibit 1"): good for sources, too adversarial for an employee tool.
7. Newspaper fact-check column: verdict labels oversell certainty the model does not have.

## Direction
- Product: grounded answers over company policies and NIST SP 800-53 controls.
- Character: exact, accountable, unhurried.
- World: audit workpapers, highlighter, ledger binding.
- Moments: the cited passage in the source sheet; the confidence tick under each answer.
- Signature: the highlighter sweeps across the cited passage when its source opens (520 ms, once).

## Decisions (each with its reason)
- Type: Source Serif 4 for questions' answers, empty-state title and passages (long reading, the
  document voice); IBM Plex Sans for UI (sober, technical, not the default AI sans); Plex Mono only
  for document paths and prompt versions (data, not decoration).
- Palette (tokens in `src/index.css`): ledger-blue binding `--binding` for the header shell and
  primary action (the coloured casing of a product screen); paper `--paper` work surfaces on a cool
  tinted background (daylight office use, so light theme); highlighter `--highlight` only on cited
  text and selection; tick green `--tick` for grounded/high confidence; amber for medium; red pencil
  `--pencil` for not grounded and errors.
- Density: one column of conversation (max 60 rem) plus an 18 rem documents rail on desktop; the
  rail stacks under the conversation below 1024 px.
- Radius 6 px, no shadows on cards; the only elevation is the source sheet (it sits above the page).
- Sources: cited ones solid, retrieved-but-not-cited dashed and muted, so the eye goes to what backs
  the answer; relevance shown as a number, no bars or rings.
- Reasoning is visible, not hidden: "Searched as" with the rewritten query, expansion chips, then
  the confidence label and the governed prompt version.
- Source opens in a right-hand sheet (dialog, focus-trapped, Esc closes) so the answer stays in view;
  on phones it covers the screen.
- Motion: 150 ms colour/transform on hover and press (scale 0.99), 300 ms entry for a new turn,
  one easing (cubic-bezier(0.22, 1, 0.36, 1)); everything off under prefers-reduced-motion.

## Accessibility
Labelled question field, keyboard submit (Enter, Shift+Enter for a new line), visible focus rings,
`role="status"` while searching, `role="alert"` on errors, live region on the conversation and the
upload list, citation markers are buttons with "Open passage n" names, contrast checked by the
auditor (0 findings on the trusted probes; field border raised to 3:1).
