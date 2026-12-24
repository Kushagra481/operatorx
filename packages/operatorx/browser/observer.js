// Fixed, first-party extraction script. Reads the page; never mutates it.
(opts) => {
  const clean = (s) => (s || "").replace(/\s+/g, " ").trim();
  const clip = (s, n) => (s.length > n ? s.slice(0, n - 1) + "…" : s);
  const vw = innerWidth, vh = innerHeight;

  const roots = [document], all = [];
  for (let i = 0; i < roots.length; i++) {
    for (const el of roots[i].querySelectorAll("*")) {
      all.push(el);
      if (el.shadowRoot) roots.push(el.shadowRoot);
    }
  }
  const visible = (el) => {
    if (!el.checkVisibility({ visibilityProperty: true, contentVisibilityAuto: true })) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const text = (el, n) => clip(clean(el.innerText ?? el.textContent), n);
  const byIds = (el, ids) => clean(ids.split(/\s+/).map((id) => {
    const t = el.getRootNode().getElementById?.(id);
    return t ? t.textContent : "";
  }).join(" "));

  const INPUT_ROLES = { button: "button", submit: "button", reset: "button", image: "button",
    checkbox: "checkbox", radio: "radio", search: "searchbox", range: "slider",
    number: "spinbutton", file: "file" };
  const roleOf = (el) => {
    const explicit = clean(el.getAttribute("role")).split(" ")[0];
    if (explicit && explicit !== "presentation" && explicit !== "none") return explicit;
    const tag = el.localName;
    if (tag === "a") return el.hasAttribute("href") ? "link" : "generic";
    if (tag === "button" || tag === "summary") return "button";
    if (tag === "input") return INPUT_ROLES[el.type] || "textbox";
    if (tag === "textarea" || el.isContentEditable) return "textbox";
    if (tag === "select") return el.multiple || el.size > 1 ? "listbox" : "combobox";
    return "generic";
  };
  const nameOf = (el) => {
    const ref = el.getAttribute("aria-labelledby");
    if (ref) { const n = byIds(el, ref); if (n) return n; }
    const label = clean(el.getAttribute("aria-label"));
    if (label) return label;
    if (el.labels && el.labels.length) {
      const n = clean([...el.labels].map((l) => {
        const copy = l.cloneNode(true);
        copy.querySelectorAll("input,select,textarea,button").forEach((c) => c.remove());
        return copy.textContent;
      }).join(" "));
      if (n) return n;
    }
    if (el.localName === "input") {
      if (["submit", "button", "reset"].includes(el.type))
        return clean(el.value) || (el.type === "submit" ? "Submit" : el.type === "reset" ? "Reset" : "");
      return clean(el.alt || el.title || el.placeholder);
    }
    if (["select", "textarea"].includes(el.localName)) return clean(el.title || el.placeholder);
    const own = text(el, 160);
    if (own) return own;
    const img = el.querySelector("img[alt],svg title,[aria-label]");
    return clean(img?.getAttribute("alt") || img?.getAttribute("aria-label") || img?.textContent
      || el.title);
  };
  const up = (el) => el.parentElement || el.getRootNode().host || null;
  const closest = (el, sel) => { for (let n = el; n; n = up(n)) if (n.matches(sel)) return n; return null; };
  const contextOf = (el, name) => {
    for (let n = up(el), d = 0; n && n !== document.body && d < 8; n = up(n), d++) {
      if (n.localName === "fieldset") {
        const legend = n.querySelector("legend"); if (legend) return text(legend, 80);
      }
      if (n.matches("tr,li,article,[role=row],[role=listitem],[role=article],[data-item]")) {
        const h = n.querySelector("h1,h2,h3,h4,h5,h6,th");
        const t = clean(h && !h.contains(el) && !el.contains(h) ? h.textContent : n.innerText);
        if (t && t !== name) return clip(t, 80);
      }
    }
    return "";
  };
  const landmarkOf = (el) => {
    const n = closest(el, "nav,header,footer,aside,main,[role=navigation],[role=main]");
    return n ? (n.getAttribute("role") || n.localName) : "";
  };

  const DIALOG = "dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]";
  const dialogEls = all.filter((el) => el.matches(DIALOG) && visible(el));
  if (!dialogEls.length) {
    // Unlabelled overlays: a fixed layer covering most of the viewport centre.
    for (let n = document.elementFromPoint(vw / 2, vh / 2); n && n !== document.body; n = up(n)) {
      const r = n.getBoundingClientRect(), s = getComputedStyle(n);
      if (s.position === "fixed" && r.width * r.height > vw * vh * 0.5) { dialogEls.push(n); break; }
    }
  }

  const SENSITIVE = /pass\s?(word|code|phrase)|\bpin\b|security code|cvv|cvc|card number|credit card|debit card|social security|\bssn\b|one[- ]time|verification code|\botp\b|routing number|account number|secret|api key|access token/i;
  const PAYMENT = /card number|credit card|debit card|cvv|cvc|security code|expir(y|ation)|iban|routing number/i;
  const formEls = [...document.forms];
  const INTERACTIVE = "a[href],button,input:not([type=hidden]),select,textarea,summary,[contenteditable=''],"
    + "[contenteditable=true],[role=button],[role=link],[role=checkbox],[role=radio],[role=switch],"
    + "[role=tab],[role=menuitem],[role=option],[role=combobox],[role=textbox],[role=searchbox],"
    + "[role=slider],[role=spinbutton],[onclick],[tabindex]:not([tabindex='-1'])";

  const elements = [], handles = [];
  let omitted = 0;
  for (const el of all) {
    if (!el.matches(INTERACTIVE) || !visible(el)) continue;
    const r = el.getBoundingClientRect();
    const inViewport = r.bottom > 0 && r.right > 0 && r.top < vh && r.left < vw;
    const dialog = dialogEls.find((d) => d.contains(el));
    if (elements.length >= opts.maxElements && !dialog) { omitted++; continue; }
    const role = roleOf(el), name = clip(nameOf(el), 160), type = el.localName === "input" ? el.type : "";
    let obscured = false;
    if (inViewport) {
      const cx = Math.min(Math.max(r.x + r.width / 2, 0), vw - 1);
      const cy = Math.min(Math.max(r.y + r.height / 2, 0), vh - 1);
      let hit = el.getRootNode().elementFromPoint?.(cx, cy);
      const onLabel = hit && el.labels && [...el.labels].some((l) => l.contains(hit));
      obscured = !!hit && !el.contains(hit) && !hit.contains(el) && !onLabel;
      if (hit && hit.contains(el) && hit !== el && dialogEls.some((d) => d === hit)) obscured = false;
    }
    const hint = [name, el.name, el.id, el.autocomplete, el.placeholder].join(" ");
    const sensitive = type === "password" || (el.matches("input,textarea") && SENSITIVE.test(hint));
    const raw = "value" in el && !["checkbox", "radio"].includes(type) && el.localName !== "button" && el.localName !== "li"
      ? (el.localName === "select" ? clean(el.selectedOptions[0]?.textContent) : String(el.value ?? ""))
      : el.isContentEditable ? el.innerText : "";
    const form = el.form ?? el.closest?.("form");
    const tristate = (a) => (el.hasAttribute(a) ? el.getAttribute(a) === "true" : null);
    elements.push({
      role, name, type, sensitive, obscured,
      tag: el.localName,
      value: sensitive ? "" : clip(raw, 200),
      has_value: raw.length > 0,
      placeholder: clip(clean(el.placeholder), 80),
      context: contextOf(el, name),
      landmark: landmarkOf(el),
      href: el.localName === "a" ? clip(el.href, 300) : "",
      options: el.localName === "select" ? [...el.options].slice(0, 40).map((o) => clip(clean(o.textContent), 80)) : [],
      checked: ["checkbox", "radio"].includes(type) ? el.checked : tristate("aria-checked"),
      disabled: !!el.disabled || el.getAttribute("aria-disabled") === "true",
      expanded: tristate("aria-expanded"),
      current: (el.getAttribute("aria-current") || "false") !== "false" || el.getAttribute("aria-selected") === "true" || el.getAttribute("aria-pressed") === "true",
      required: !!el.required || el.getAttribute("aria-required") === "true",
      invalid: el.getAttribute("aria-invalid") === "true",
      submits: !!form && ((el.localName === "button" && el.type === "submit") || ["submit", "image"].includes(type)),
      in_dialog: !!dialog, in_viewport: inViewport,
      form: form ? formEls.indexOf(form) : null,
      box: { x: r.x, y: r.y, width: r.width, height: r.height },
      attr_id: el.id || "", attr_name: el.getAttribute("name") || "",
      attr_testid: el.getAttribute("data-testid") || "",
    });
    handles.push(el);
  }

  const forms = formEls.map((form, index) => {
    const controls = [...form.elements].filter((c) => c.type !== "hidden");
    const submits = controls.filter((c) => ["submit", "image"].includes(c.type));
    const labels = submits.map((c) => clip(nameOf(c), 80));
    const hints = controls.map((c) => [nameOf(c), c.name, c.autocomplete].join(" ")).join(" ");
    const method = (form.getAttribute("method") || "get").toLowerCase();
    return {
      index, method, name: clip(clean(form.getAttribute("aria-label") || form.getAttribute("name") || form.id), 80),
      action: clip(form.action && typeof form.action === "string" ? form.action : location.href, 300),
      submit_labels: labels,
      fields: controls.filter((c) => !submits.includes(c)).slice(0, 40).map((c) => clip(nameOf(c), 80)),
      has_password: controls.some((c) => c.type === "password"),
      has_payment: PAYMENT.test(hints),
      is_search: form.getAttribute("role") === "search" || !!form.closest("[role=search],search")
        || controls.some((c) => c.type === "search"),
    };
  });

  const texts = (sel, n, len) => all.filter((el) => el.matches(sel) && visible(el))
    .map((el) => text(el, len)).filter(Boolean).slice(0, n);
  const body = text(document.querySelector("main,[role=main]") || document.body || document.documentElement, opts.maxText);
  const frames = all.filter((el) => el.localName === "iframe" && visible(el)).map((el) => el.src);
  const captcha = frames.some((s) => /recaptcha|hcaptcha|turnstile|captcha/i.test(s))
    || !!document.querySelector("[data-sitekey],.g-recaptcha,.h-captcha")
    || /verify (that )?you are (a )?human|i'?m not a robot/i.test(body);
  const mfa = !!document.querySelector("input[autocomplete='one-time-code']");
  const active = document.activeElement;

  return {
    handles,
    data: {
      url: location.href, title: clip(document.title, 200), elements, omitted_elements: omitted, forms,
      headings: texts("h1,h2,h3,[role=heading]", 20, 120),
      text: body,
      dialogs: dialogEls.slice(0, 4).map((d) => ({
        name: clip(clean(d.getAttribute("aria-label") || (d.getAttribute("aria-labelledby") ? byIds(d, d.getAttribute("aria-labelledby")) : "")
          || d.querySelector("h1,h2,h3")?.textContent), 120),
        text: text(d, 400), modal: d.getAttribute("aria-modal") === "true" || d.localName === "dialog",
      })),
      errors: texts("[role=alert],[aria-live=assertive]", 8, 200),
      statuses: texts("[role=status],[aria-live=polite]", 5, 200),
      loading: document.readyState === "loading" || all.some((el) => el.getAttribute("aria-busy") === "true" && visible(el)),
      focused: active && active !== document.body ? clip(nameOf(active), 100) : "",
      challenge: captcha ? "captcha" : mfa ? "mfa" : "",
      scroll_y: Math.round(scrollY), page_height: document.documentElement.scrollHeight,
      viewport_width: vw, viewport_height: vh,
    },
  };
}
