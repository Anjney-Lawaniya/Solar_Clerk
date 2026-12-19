"""The scripts suite 13 runs inside the page.

Three measurements that are easy to fake and hard to do properly, so each one is
written once here and proved against an injected failure in the suite's meta probes:
WCAG contrast for every element that carries text, Devanagari fit for every element
that carries Devanagari, and the keyboard's own path through the document.
"""

CONTRAST_JS = """
() => {
  const parse = (value) => {
    const match = String(value).match(/rgba?\\(([^)]+)\\)/);
    if (match === null) return null;
    const parts = match[1].split(",").map((part) => parseFloat(part.trim()));
    return {r: parts[0], g: parts[1], b: parts[2], a: parts.length > 3 ? parts[3] : 1};
  };
  const over = (top, bottom) => ({
    r: top.r * top.a + bottom.r * (1 - top.a),
    g: top.g * top.a + bottom.g * (1 - top.a),
    b: top.b * top.a + bottom.b * (1 - top.a),
    a: 1
  });
  const luminance = (colour) => {
    const channel = (value) => {
      const scaled = value / 255;
      return scaled <= 0.03928 ? scaled / 12.92 : Math.pow((scaled + 0.055) / 1.055, 2.4);
    };
    return 0.2126 * channel(colour.r) + 0.7152 * channel(colour.g) + 0.0722 * channel(colour.b);
  };
  const ratio = (a, b) => {
    const first = luminance(a), second = luminance(b);
    const light = Math.max(first, second), dark = Math.min(first, second);
    return (light + 0.05) / (dark + 0.05);
  };
  const background = (element) => {
    let node = element;
    let colour = {r: 255, g: 255, b: 255, a: 1};
    const layers = [];
    while (node !== null && node !== document.documentElement) {
      const style = getComputedStyle(node);
      if (style.backgroundImage !== "none") layers.push(node.tagName + "." + node.className);
      const parsed = parse(style.backgroundColor);
      if (parsed !== null && parsed.a > 0) {
        colour = over(parsed, colour);
        if (parsed.a >= 1) return {colour: colour, gradient: layers};
      }
      node = node.parentElement;
    }
    return {colour: colour, gradient: layers};
  };
  const hasText = (element) => [...element.childNodes].some(
    (node) => node.nodeType === 3 && node.nodeValue.trim() !== "");
  const describe = (element) => {
    const id = element.id ? "#" + element.id : "";
    const cls = typeof element.className === "string" && element.className
      ? "." + element.className.trim().split(/\\s+/).join(".") : "";
    return element.tagName.toLowerCase() + id + cls;
  };
  const out = [];
  for (const element of document.querySelectorAll("body *")) {
    if (!hasText(element)) continue;
    const style = getComputedStyle(element);
    if (style.visibility === "hidden" || style.display === "none") continue;
    const box = element.getBoundingClientRect();
    if (box.width === 0 || box.height === 0) continue;
    const ink = parse(style.color);
    if (ink === null) continue;
    const back = background(element);
    const composed = ink.a < 1 ? over(ink, back.colour) : ink;
    const size = parseFloat(style.fontSize);
    const weight = parseInt(style.fontWeight, 10) || 400;
    const large = size >= 24 || (size >= 18.66 && weight >= 700);
    const value = ratio(composed, back.colour);
    out.push({element: describe(element), text: (element.textContent || "").trim().slice(0, 60),
              colour: style.color, background: "rgb(" + Math.round(back.colour.r) + ", "
                + Math.round(back.colour.g) + ", " + Math.round(back.colour.b) + ")",
              ratio: Math.round(value * 100) / 100, size: size, weight: weight,
              large: large, required: large ? 3 : 4.5,
              gradient: back.gradient.slice(0, 2),
              ok: value >= (large ? 3 : 4.5)});
  }
  return out;
}
"""

DEVANAGARI_JS = """
() => {
  const devanagari = /[\\u0900-\\u097f]/;
  const describe = (element) => {
    const id = element.id ? "#" + element.id : "";
    const cls = typeof element.className === "string" && element.className
      ? "." + element.className.trim().split(/\\s+/).join(".") : "";
    return element.tagName.toLowerCase() + id + cls;
  };
  const rows = [];
  for (const element of document.querySelectorAll("body *")) {
    const own = [...element.childNodes]
      .filter((node) => node.nodeType === 3)
      .map((node) => node.nodeValue).join("");
    if (!devanagari.test(own)) continue;
    const style = getComputedStyle(element);
    const box = element.getBoundingClientRect();
    const clippedBy = [];
    let node = element.parentElement;
    while (node !== null && node !== document.body) {
      const parentStyle = getComputedStyle(node);
      const hidden = parentStyle.overflow !== "visible" || parentStyle.overflowX !== "visible";
      if (hidden && (node.scrollWidth > node.clientWidth + 1
                     || node.scrollHeight > node.clientHeight + 1)) {
        clippedBy.push(describe(node));
      }
      node = node.parentElement;
    }
    rows.push({
      element: describe(element),
      text: own.trim().slice(0, 80),
      width: Math.round(box.width), height: Math.round(box.height),
      scroll_width: element.scrollWidth, client_width: element.clientWidth,
      scroll_height: element.scrollHeight, client_height: element.clientHeight,
      overflow_x: element.scrollWidth > element.clientWidth + 1,
      overflow_y: element.scrollHeight > element.clientHeight + 1,
      clipped_by: clippedBy,
      font: style.fontFamily, size: style.fontSize, line_height: style.lineHeight,
      lang: element.getAttribute("lang") || (element.closest("[lang]") || {getAttribute: () => null}).getAttribute("lang"),
      direction: style.direction
    });
  }
  // A canvas width check for tofu: a glyph the font does not have is drawn as the
  // same width as any other missing glyph.
  const canvas = document.createElement("canvas");
  const context = canvas.getContext("2d");
  context.font = "32px sans-serif";
  const real = context.measureText("\\u0915").width;
  const missing = context.measureText("\\uffff").width;
  return {rows: rows, tofu_suspect: Math.abs(real - missing) < 0.5,
          sample_width: real, missing_width: missing};
}
"""

HEADINGS_JS = """
() => [...document.querySelectorAll("h1, h2, h3, h4, h5, h6")].map((node) => ({
  level: parseInt(node.tagName.slice(1), 10),
  text: (node.textContent || "").replace(/\\s+/g, " ").trim().slice(0, 80),
  id: node.id
}))
"""

TABBABLE_JS = """
() => {
  const selector = "a[href], button, input, select, textarea, summary, [tabindex]";
  const nodes = [...document.querySelectorAll(selector)];
  nodes.forEach((node, index) => node.setAttribute("data-qa-order", String(index)));
  const describe = (element) => {
    const id = element.id ? "#" + element.id : "";
    const cls = typeof element.className === "string" && element.className
      ? "." + element.className.trim().split(/\\s+/).join(".") : "";
    return element.tagName.toLowerCase() + id + cls;
  };
  return nodes.map((element, index) => {
    const style = getComputedStyle(element);
    const hidden = element.hidden || style.display === "none" || style.visibility === "hidden";
    const disabled = element.disabled === true
      || element.getAttribute("aria-disabled") === "true";
    const tabindex = element.getAttribute("tabindex");
    const rendered = element.getClientRects().length > 0;
    return {index: index, order: index, element: describe(element),
            hidden: hidden || !rendered,
            disabled: disabled,
            tabindex: tabindex === null ? null : parseInt(tabindex, 10),
            in_closed_details: element.closest("details:not([open])") !== null,
            type: element.getAttribute("type") || "",
            text: (element.textContent || "").replace(/\\s+/g, " ").trim().slice(0, 60),
            aria_label: element.getAttribute("aria-label"),
            has_label: element.labels !== undefined && element.labels !== null
                       && element.labels.length > 0};
  });
}
"""

FOCUS_JS = """
() => {
  const element = document.activeElement;
  if (element === null) return null;
  const style = getComputedStyle(element);
  const id = element.id ? "#" + element.id : "";
  const cls = typeof element.className === "string" && element.className
    ? "." + element.className.trim().split(/\\s+/).join(".") : "";
  return {
    order: element.getAttribute("data-qa-order"),
    element: element.tagName.toLowerCase() + id + cls,
    text: (element.textContent || "").replace(/\\s+/g, " ").trim().slice(0, 60),
    outline: style.outlineStyle + " " + style.outlineWidth + " " + style.outlineColor,
    shadow: style.boxShadow,
    visible: (style.outlineStyle !== "none" && style.outlineWidth !== "0px")
             || (style.boxShadow !== "none" && style.boxShadow !== ""),
    is_body: element === document.body
  };
}
"""

CHART_LABEL_JS = """
() => {
  const svg = document.getElementById("chart");
  const title = document.getElementById("chart-title");
  const desc = document.getElementById("chart-desc");
  return {
    role: svg === null ? null : svg.getAttribute("role"),
    labelledby: svg === null ? null : svg.getAttribute("aria-labelledby"),
    title: title === null ? null : title.textContent.trim(),
    desc: desc === null ? null : desc.textContent.trim(),
    series_children: document.querySelectorAll("#chart-series > *").length
  };
}
"""

UNNAMED_CONTROLS_JS = """
() => {
  const selector = "button, a[href], input, select, textarea, summary";
  const describe = (element) => {
    const id = element.id ? "#" + element.id : "";
    const cls = typeof element.className === "string" && element.className
      ? "." + element.className.trim().split(/\\s+/).join(".") : "";
    return element.tagName.toLowerCase() + id + cls;
  };
  const rows = [];
  for (const element of document.querySelectorAll(selector)) {
    const style = getComputedStyle(element);
    if (style.display === "none" || style.visibility === "hidden") continue;
    if (element.type === "hidden") continue;
    const text = (element.textContent || "").replace(/\\s+/g, " ").trim();
    const labelled = element.getAttribute("aria-label")
      || element.getAttribute("aria-labelledby")
      || element.getAttribute("title")
      || (element.labels && element.labels.length > 0)
      || text !== "";
    rows.push({element: describe(element), text: text.slice(0, 40),
               aria_label: element.getAttribute("aria-label"),
               labelled: Boolean(labelled)});
  }
  return rows;
}
"""
