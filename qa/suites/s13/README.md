# Suite 13: language and accessibility

The Hindi half and the keyboard, both measured in the browser.

- Hindi: a long Hindi brief through the headline, the brief and the printed sheet,
  the copy button read back from an instrumented clipboard, Devanagari fit for every
  element that carries it (on screen and in print media), a Devanagari font embedded
  in the printed PDF, an unbreakable compound word, and an empty brief.
- Keyboard: the focus order through the whole page, a visible focus ring at every
  stop, the skip link, and a run started with Enter alone.
- Labels: heading order, the chart's accessible name and description, and the
  accessible name of every visible control.
- Contrast: WCAG AA for every element that carries its own text, composited over its
  real background. Elements over a gradient are reported as not measurable.

`checks.py` holds the three in-page measurements; `meta/` probes prove each one
reports an injected failure.

Not covered: no screen reader, no 400% zoom or reflow, no colour-blind simulation,
no second browser engine.
